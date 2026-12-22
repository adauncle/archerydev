# -*- coding: utf-8 -*-
"""慢查分析 —— 取数（collector）。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §5.2
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md

## 与列表页口径一致（**这是硬要求**）

``sql/slowlog.py::slowquery_review`` 里看到的每一行，其指标都是这样算出来的：

* 过滤：``slowqueryhistory__hostname_max = Instance.host + ":" + str(Instance.port)``
  且 ``slowqueryhistory__ts_min__range=(start_time, end_time)``；
* 聚合粒度 = **每条 fingerprint 一行**（history 表里同一条指纹的多行被 SUM/MAX 汇总）。

本模块**复刻同一套口径**，保证"列表里看到的行"与"分析的对象"一一对应 ——
否则会出现"列表显示扫描 67 万行、报告里写扫描 6 万行"这种对不上的事故。

## 指标快照在触发时冻结

慢日志在持续增长，事后重算会导致同一条 SQL 前后指标不一致 ⇒ 取数一次即冻结，
后续所有分析都基于这份快照。

## 聚合口径的一条硬约束（Phase 0.5 实测）

指标必须**按 checksum 汇总全部命中的 history 行**。不要按
``(checksum, hostname_max, db_max)`` 分组后用 checksum 做 dict key ——
那会"后写覆盖先写"，把其余分组的指标丢掉
（prod 实测 439 条指纹跨多个 hostname，分组数 7,622 > distinct checksum 6,670）。
"""

import datetime

from django.db import connection

from sql.models import Instance, SlowQuery, SlowQueryHistory

#: 需要冻结进快照的指标列（**数据库原始列名**，快照键与之一致）。
#: **只包含 history 表里"有值"的列** —— Phase 0.5 实测 94 个数值列里 62 个恒为 NULL
#: （native MySQL 慢日志经 pt-query-digest 后不产出 full_scan / tmp_disk_tables / InnoDB_*）。
#: 依赖那些列的规则（M01 / M03 / M04 / M05 / M11）已从设计稿删除。
#:
#: 踩坑（2026-12-22 端到端真跑才发现）:
#:   Django ORM 的 ``aggregate()`` 认的是**模型字段名**，不是数据库列名。
#:   慢日志表的列名是大写开头的 ``Query_time_sum`` / ``Rows_sent_sum``，
#:   而模型里是 ``query_time_sum`` / ``rows_sent_sum``（靠 db_column 映射过去），
#:   直接拿列名去 aggregate 会抛 FieldError。
#:   更麻烦的是 ``Bytes_sum`` 这一列**模型里压根没有**
#:   （模型只有 bytes_max / bytes_median / bytes_min，还是 CharField，
#:   而表里这三个都是 float）⇒ ORM 这条路走不通。
#:   所以这里统一走**原始 SQL 聚合**：列名即表里的真实列名，绕开模型与表不同步的问题。
SUM_METRIC_COLUMNS = (
    "ts_cnt",
    "Query_time_sum",
    "Lock_time_sum",
    "Rows_sent_sum",
    "Rows_examined_sum",
    "Bytes_sum",
)
MAX_METRIC_COLUMNS = (
    "Query_time_max",
    "Query_time_pct_95",
    "Query_time_median",
    "Lock_time_max",
    "Lock_time_pct_95",
    "Lock_time_median",
    "Rows_sent_max",
    "Rows_sent_median",
    "Rows_examined_max",
    "Rows_examined_median",
    "Bytes_max",
    "Bytes_median",
)


class CollectError(Exception):
    """取数失败"""


def _host_port(instance):
    return instance.host + ":" + str(instance.port)


def _parse_time(value, default=None):
    """把前端传来的时间串转成 datetime（空则用默认值）"""
    if not value:
        return default
    if isinstance(value, datetime.datetime):
        return value
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(value, fmt)
        except ValueError:
            continue
    raise CollectError("时间格式无法解析：%s" % value)


def time_window(start_time=None, end_time=None):
    """把前端的时间串转成 (start, end)，end 取到当天结束（与列表页一致）。"""
    start = _parse_time(start_time, datetime.datetime.now() - datetime.timedelta(days=1))
    end = _parse_time(end_time, datetime.datetime.now())
    if end and end.hour == 0 and end.minute == 0 and end.second == 0:
        end = end + datetime.timedelta(days=1)
    return start, end


def get_instance(instance_name):
    """取实例，不存在就抛 CollectError"""
    try:
        return Instance.objects.get(instance_name=instance_name)
    except Instance.DoesNotExist:
        raise CollectError("实例不存在：%s" % instance_name)


def build_aggregate_sql(host_port, checksum, start, end, db_name=None, table=None):
    """构造聚合用的原始 SQL（**纯函数**，便于单测断言）。

    :return: (sql, params)
    """
    table = table or SlowQueryHistory._meta.db_table
    where = [
        "hostname_max = %s",
        "checksum = %s",
        "ts_min BETWEEN %s AND %s",
    ]
    params = [host_port, checksum, start, end]
    if db_name:
        where.append("db_max = %s")
        params.append(db_name)

    selects = ["COUNT(*) AS row_cnt", "MAX(db_max) AS db_max"]
    for col in SUM_METRIC_COLUMNS:
        selects.append("SUM(`%s`) AS `%s`" % (col, col))
    for col in MAX_METRIC_COLUMNS:
        selects.append("MAX(`%s`) AS `%s`" % (col, col))

    sql = "SELECT %s FROM `%s` WHERE %s" % (
        ", ".join(selects),
        table,
        " AND ".join(where),
    )
    return sql, params


def aggregate_metrics(instance, checksum, start, end, db_name=None):
    """按慢日志表的原始列名做一次聚合，返回冻结用的指标快照。

    **必须用原始 SQL**（原因见 :data:`SUM_METRIC_COLUMNS` 的注释）：
    Django ORM 认模型字段名，且模型里根本没有 ``Bytes_sum`` 这一列。

    过滤口径与 ``sql/slowlog.py::slowquery_review`` 完全一致：
    ``hostname_max = host:port`` + ``ts_min BETWEEN start AND end``（含端点）
    + 可选 ``db_max``；再额外加上 ``checksum`` 定位到单条指纹。

    :return: dict，键为数据库原始列名；另含 ``row_cnt`` / ``db_max``
    """
    sql, params = build_aggregate_sql(
        _host_port(instance), checksum, start, end, db_name=db_name
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        row = cursor.fetchone()
        names = [d[0] for d in cursor.description]
    raw = dict(zip(names, row))

    metrics = {}
    for col in SUM_METRIC_COLUMNS + MAX_METRIC_COLUMNS:
        value = raw.get(col)
        metrics[col] = float(value) if value is not None else 0.0
    return {
        "metrics": metrics,
        "db_max": raw.get("db_max") or "",
        "row_cnt": int(raw.get("row_cnt") or 0),
    }


def collect_single(instance, checksum, start_time=None, end_time=None, db_name=None):
    """取一条指纹的样本 + 指标快照（单条分析入口）。

    :param instance: Instance 对象
    :param checksum: 慢日志指纹 checksum
    :param start_time / end_time: 慢日志统计时间窗（可空）
    :param db_name: 数据库筛选（可空）
    :return: dict::

        {
            "checksum": ..., "fingerprint": ..., "sample": ...,
            "db_name": ..., "start_time": ..., "end_time": ...,
            "metrics": {...},          # 冻结的指标快照
            "history_rows": n,         # 汇总了几行 history
        }
    """
    try:
        slow = SlowQuery.objects.get(checksum=checksum)
    except SlowQuery.DoesNotExist:
        raise CollectError("慢日志指纹不存在：%s" % checksum)

    start, end = time_window(start_time, end_time)
    agg = aggregate_metrics(instance, checksum, start, end, db_name=db_name)

    return {
        "checksum": checksum,
        "fingerprint": slow.fingerprint or "",
        "sample": slow.sample or "",
        "db_name": agg.get("db_max") or (db_name or ""),
        "start_time": start,
        "end_time": end,
        "metrics": agg["metrics"],
        "history_rows": agg["row_cnt"],
    }
