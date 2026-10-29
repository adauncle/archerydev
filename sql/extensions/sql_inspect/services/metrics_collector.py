"""MySQL 资源水位采集器 (数据库视角)。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 2 @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md
## 关联: docs/plans/2026-10-29-raccoonx-capability-gap-v2.md §3.1 / §3.2
##
## ⚠️ 口径铁律 (别把这里的东西当 OS 层指标)
##   本模块**采不到** OS 的 CPU 使用率 / 内存总量 / 磁盘使用率。
##   实测 MySQL 8.0.22 的 `sys.host_summary` 字段是
##     (host, statements, statement_latency, statement_avg_latency, table_scans,
##      file_ios, file_io_latency, current_connections, total_connections,
##      unique_users, current_memory, total_memory_allocated)
##   —— 数据库视角的资源摘要, 不是 OS 主机健康。
##   UI 文案必须叫「MySQL 资源水位」, 不能叫「服务器健康」。
##
## ⚠️ 逐项降级 (决策 2)
##   每项独立 try, 失败只记进 errors, **绝不阻断巡检**。
##   理由: 采集是"锦上添花", 巡检结论才是主菜。
##   同一套纪律沿用自 services/index_advisor.py。
##
## 数据源与兼容性
##   - `SHOW GLOBAL STATUS` / `SHOW GLOBAL VARIABLES`: 5.7 / 8.0 通吃
##     (⚠️ `information_schema.GLOBAL_STATUS` **不存在**, 实测 1109)
##   - `sys.*` 视图: 版本差异大, 一律"不存在就跳过"
##     (实测 8.0.22 无 host_summary_by_disk_io / host_summary_by_memory / schema_table_io_waits)
##   - `information_schema.TABLES`: 空间维度
"""

import datetime
import decimal
import logging

logger = logging.getLogger("default")

# ===== 全局状态里要取的项 =====
_STATUS_KEYS = (
    "THREADS_CONNECTED",
    "THREADS_RUNNING",
    "MAX_USED_CONNECTIONS",
    "UPTIME",
    "QUESTIONS",
    "QUERIES",
    "SLOW_QUERIES",
    "TABLE_LOCKS_WAITED",
    "CREATED_TMP_DISK_TABLES",
)

# ===== 全局变量里要取的项 =====
_VARIABLE_KEYS = (
    "max_connections",
    "innodb_buffer_pool_size",
    "long_query_time",
    "slow_query_log",
)


def _to_int(value):
    """宽容转 int。取不到就 None, 不抛。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip()
    if not text or text.upper() in ("NULL", "NONE"):
        return None
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return None


def _to_float(value):
    """宽容转 float。取不到就 None, 不抛。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text or text.upper() in ("NULL", "NONE"):
        return None
    try:
        return float(text)
    except (TypeError, ValueError):
        return None


# ===== 单位解析 =====
# ⚠️ MySQL 8.0 的 `sys.host_summary` 把延迟/内存存成**带单位的格式化字符串**:
#     statement_avg_latency = '439.87 us'
#     file_io_latency      = '56.77 s'
#     current_memory       = '2.38 GiB'
# 直接 float() 会 ValueError → 指标永远是空的。
# 下面的换算表来自真跑实测 (134 dev, MySQL 8.0.22)。
_TIME_UNITS = {
    "ns": 1e-9, "us": 1e-6, "µs": 1e-6, "μs": 1e-6, "ms": 1e-3,
    "s": 1.0, "sec": 1.0, "secs": 1.0, "second": 1.0, "seconds": 1.0,
    "m": 60.0, "min": 60.0, "mins": 60.0, "minute": 60.0, "minutes": 60.0,
    "h": 3600.0, "hr": 3600.0, "hour": 3600.0, "hours": 3600.0,
    "d": 86400.0, "day": 86400.0, "days": 86400.0,
}
_BYTE_UNITS = {
    "b": 1, "kb": 1024, "kib": 1024, "k": 1024,
    "mb": 1024 ** 2, "mib": 1024 ** 2, "m": 1024 ** 2,
    "gb": 1024 ** 3, "gib": 1024 ** 3, "g": 1024 ** 3,
    "tb": 1024 ** 4, "tib": 1024 ** 4, "t": 1024 ** 4,
    "pb": 1024 ** 5, "pib": 1024 ** 5,
}


def _parse_with_unit(value, units):
    """解析 '439.87 us' / '2.38 GiB' 这类带单位的字符串。

    Args:
        value: 原始值
        units: 单位 → 换算系数表

    Returns:
        float | None
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, decimal.Decimal):
        return float(value)

    text = str(value).strip()
    if not text or text.upper() in ("NULL", "NONE"):
        return None

    # 拆成数字部分 + 单位部分
    parts = text.split()
    number = _to_float(parts[0]) if parts else None
    if number is None:
        return None
    unit = parts[1].strip().lower() if len(parts) > 1 else ""
    factor = units.get(unit)
    if factor is None:
        return number
    return number * factor


def _to_seconds(value):
    """转成秒。'439.87 us' → 0.00043987, '56.77 s' → 56.77。"""
    return _parse_with_unit(value, _TIME_UNITS)


def _to_bytes(value):
    """转成字节。'2.38 GiB' → 2550136832。"""
    return _parse_with_unit(value, _BYTE_UNITS)


def _rows_to_kv(rows):
    """`SHOW GLOBAL STATUS/VARIABLES` 的行 → dict。

    ⚠️ key 一律转小写 —— 真跑实测 (MySQL 8.0.22):
       `SHOW GLOBAL STATUS` 的变量名是**驼峰** (`Threads_connected` /
       `Max_used_connections` / `Uptime`), 不是全大写!
       按全大写去查 → 一条都取不到 (表现为"连接数恒为空")。
       而 `performance_schema.global_status` 才是全大写。
       → 统一小写, 两种源都能查。
    """
    out = {}
    for row in rows or []:
        if isinstance(row, dict):
            key = row.get("Variable_name") or row.get("VARIABLE_NAME")
            val = row.get("Value") if "Value" in row else row.get("VALUE")
        elif isinstance(row, (list, tuple)) and len(row) >= 2:
            key, val = row[0], row[1]
        else:
            continue
        if key:
            out[str(key).strip().lower()] = val
    return out


def _jsonable(value):
    """把任意值转成能进 JSONField 的原生类型。

    ## ⚠️ 这个坑是真跑踩出来的 (2026-10-29)
    `SELECT * FROM sys.host_summary` 里的 DECIMAL 列, pymysql 返回的是
    **Decimal 对象** —— 不是 float, 也不是 int。
    直接塞进 JSONField 会在落库时炸:
        TypeError: Object of type Decimal is not JSON serializable
    而且因为采集是"失败不阻断"的, 异常被 try 吞掉 →
    **表面上"巡检成功但一条指标都没落"**, 极难定位。

    → 所有进 extra / errors 的原始值都要过一遍这个函数。
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (bytes, bytearray)):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    return str(value)


class _Collector:
    """一次采集的上下文。"""

    def __init__(self, conn):
        self.conn = conn
        self.errors = []
        self.extra = {}

    def _run(self, label, sql, many=False):
        """执行一条查询。失败记 errors 并返回 None, **不抛**。"""
        try:
            with self.conn.cursor() as cur:
                cur.execute(sql)
                rows = cur.fetchall()
            if many:
                return rows
            return rows[0] if rows else None
        except Exception as exc:  # noqa: BLE001
            self.errors.append({"source": label, "error": str(exc)[:200]})
            logger.info("指标采集 [%s] 跳过: %s", label, str(exc)[:160])
            return None

    def _optional(self, label, sql, many=False):
        """可选数据源 —— 失败只记 errors, 不算错误 (视图可能不存在)。"""
        return self._run(label, sql, many=many)


def collect_metrics(instance):
    """采集一个实例的资源水位。

    Args:
        instance: sql.models.Instance

    Returns:
        dict —— 字段名与 InspectMetric 模型字段一一对应;
               额外带 errors (list) 与 extra (dict)。
               **采集失败不抛异常**, 失败项记在 errors 里。
    """
    from .credentials import connect_instance

    data = {
        "threads_connected": None,
        "threads_running": None,
        "max_used_connections": None,
        "max_connections": None,
        "connection_usage_pct": None,
        "uptime_seconds": None,
        "questions": None,
        "queries": None,
        "slow_queries": None,
        "table_locks_waited": None,
        "statements": None,
        "statement_avg_latency": None,
        "table_scans": None,
        "file_ios": None,
        "file_io_latency": None,
        "memory_current_bytes": None,
        "memory_total_allocated": None,
        "buffer_pool_size": None,
        "buffer_pool_used_pct": None,
        "db_size_mb": None,
        "table_count": None,
        "lock_waits": None,
        "innodb_lock_waits": None,
    }

    conn = None
    buf_used = None
    try:
        conn = connect_instance(instance)
    except Exception as exc:  # noqa: BLE001
        return dict(data, errors=[{"source": "connect", "error": str(exc)[:200]}], extra={})

    col = _Collector(conn)
    try:
        # ---------- 1) 全局状态 ----------
        rows = col._run("SHOW GLOBAL STATUS", "SHOW GLOBAL STATUS", many=True)
        status = _rows_to_kv(rows)
        if status:
            data["threads_connected"] = _to_int(status.get("threads_connected"))
            data["threads_running"] = _to_int(status.get("threads_running"))
            data["max_used_connections"] = _to_int(status.get("max_used_connections"))
            data["uptime_seconds"] = _to_int(status.get("uptime"))
            data["questions"] = _to_int(status.get("questions"))
            data["queries"] = _to_int(status.get("queries"))
            data["slow_queries"] = _to_int(status.get("slow_queries"))
            data["table_locks_waited"] = _to_int(status.get("table_locks_waited"))
            # 缓冲池已用字节 (算占用率用)
            buf_used = _to_int(status.get("innodb_buffer_pool_bytes_data"))
        else:
            col.errors.append({"source": "SHOW GLOBAL STATUS", "error": "无数据"})

        # ---------- 2) 全局变量 ----------
        rows = col._run("SHOW GLOBAL VARIABLES", "SHOW GLOBAL VARIABLES", many=True)
        variables = _rows_to_kv(rows)
        if variables:
            data["max_connections"] = _to_int(variables.get("max_connections"))
            data["buffer_pool_size"] = _to_int(variables.get("innodb_buffer_pool_size"))
        else:
            col.errors.append({"source": "SHOW GLOBAL VARIABLES", "error": "无数据"})

        # ---------- 3) 连接使用率 ----------
        if data["max_connections"] and data["max_used_connections"] is not None:
            data["connection_usage_pct"] = round(
                data["max_used_connections"] * 100.0 / data["max_connections"], 2
            )

        # ---------- 4) sys.host_summary (可选) ----------
        # ⚠️ 这张表里的延迟/内存列是**带单位的字符串** ('439.87 us' / '2.38 GiB'),
        #    不是数字 —— 必须走 _to_seconds / _to_bytes 解析。
        row = col._optional("sys.host_summary", "SELECT * FROM sys.host_summary LIMIT 1")
        if isinstance(row, dict):
            data["statements"] = _to_int(row.get("statements"))
            data["statement_avg_latency"] = _to_seconds(row.get("statement_avg_latency"))
            data["table_scans"] = _to_int(row.get("table_scans"))
            data["file_ios"] = _to_int(row.get("file_ios"))
            data["file_io_latency"] = _to_seconds(row.get("file_io_latency"))
            data["memory_current_bytes"] = _to_bytes(row.get("current_memory"))
            data["memory_total_allocated"] = _to_bytes(row.get("total_memory_allocated"))
            col.extra["host_summary"] = _jsonable({
                k: row.get(k) for k in (
                    "host", "statements", "statement_latency", "statement_avg_latency",
                    "table_scans", "file_ios", "file_io_latency", "current_connections",
                    "total_connections", "unique_users", "current_memory",
                    "total_memory_allocated",
                ) if k in row
            })

        # ---------- 5) 缓冲池占用率 ----------
        # ⚠️ 用 `Innodb_buffer_pool_bytes_data / innodb_buffer_pool_size` ——
        #    **不能**用 total_memory_allocated (那是整个 MySQL 进程的内存, 不是缓冲池)。
        if data["buffer_pool_size"] and buf_used is not None:
            data["buffer_pool_used_pct"] = round(
                min(buf_used * 100.0 / data["buffer_pool_size"], 100.0), 2
            )

        # ---------- 6) 锁等待 (可选视图) ----------
        row = col._optional(
            "sys.schema_table_lock_waits",
            "SELECT COUNT(*) AS c FROM sys.schema_table_lock_waits",
        )
        if row is not None:
            data["lock_waits"] = _to_int(
                row.get("c") if isinstance(row, dict) else (row[0] if row else None)
            )
        row = col._optional(
            "sys.innodb_lock_waits",
            "SELECT COUNT(*) AS c FROM sys.innodb_lock_waits",
        )
        if row is not None:
            data["innodb_lock_waits"] = _to_int(
                row.get("c") if isinstance(row, dict) else (row[0] if row else None)
            )

        # ---------- 7) 库表空间 ----------
        row = col._optional(
            "information_schema.TABLES 空间",
            """
            SELECT COUNT(*) AS table_count,
                   ROUND(SUM(data_length + index_length) / 1024 / 1024, 2) AS size_mb
            FROM information_schema.TABLES
            WHERE table_schema NOT IN
                  ('information_schema', 'performance_schema', 'mysql', 'sys')
            """,
        )
        if row is not None:
            data["table_count"] = _to_int(
                row.get("table_count") if isinstance(row, dict) else (row[0] if row else None)
            )
            data["db_size_mb"] = _to_float(
                row.get("size_mb") if isinstance(row, dict) else (row[1] if len(row) > 1 else None)
            )
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass

    return dict(data, errors=col.errors, extra=col.extra)


def save_metrics(instance, task=None):
    """采集并落库。

    Returns:
        InspectMetric | None —— 连接失败 / 采集全空 / 落库失败都返回 None (**不抛**)。

    ## ⚠️ 落库失败也要留痕
    采集是"锦上添花", 失败不阻断巡检 —— 但**不能静默**:
    曾经因为 Decimal 不可 JSON 序列化, 落库炸了却被上层 try 吞掉,
    表面现象是"巡检成功但一条指标都没落", 极难定位。
    → 这里记完整 traceback, 调用方再记一条 warning, 双层留痕。
    """
    from ..models import InspectMetric

    payload = collect_metrics(instance)
    errors = payload.pop("errors", []) or []
    extra = payload.pop("extra", {}) or {}

    if not any(v is not None for v in payload.values()):
        logger.warning(
            "指标采集全空, 不落库: instance=%s errors=%s",
            instance.instance_name, errors[:3],
        )
        return None

    try:
        return InspectMetric.objects.create(
            instance=instance,
            task=task,
            errors=_jsonable(errors),
            extra=_jsonable(extra),
            **{k: v for k, v in payload.items() if v is None or isinstance(v, (int, float))},
        )
    except Exception:  # noqa: BLE001
        logger.exception("指标落库失败 instance=%s", instance.instance_name)
        return None
