"""
INSTANT ADD COLUMN 预判：判断一条 ALTER 能否走 MySQL 原生 INSTANT 秒级加列。

## CUSTOM-MODIFIED: DBA-bug-47 新增 @ 2026-10-21 @ mavis
关联设计: docs/changelogs/2026-10-21_dba-bug-47-instant-add-column-native.md

## 业务背景 (2026-10-21 18:51 阿达叔叔拍板)
业务方最常见的 DDL 是 ALTER TABLE ... ADD COLUMN。在 MySQL 8.0.12+ 上这是
INSTANT 算法 (只改数据字典, 不动表数据), 耗时与表大小无关。让一个 5000 万行的表
为了一次秒级加列去跑 gh-ost (建 ghost 表 + 全量拷贝 + binlog 追平 + 换表)
是纯粹的资源浪费。

阿达叔叔原话: "如果预判实例是 8.0.12+, 可以考虑直接走原生。前提是仅限
ALTER TABLE xx ADD COLUMN xx, ALTER TABLE xx ADD COLUMN xx AFTER xx 语句则不允许走原生。"

## 技术依据 (为什么 AFTER 不能走原生)
INSTANT ADD COLUMN 的存储实现决定了 **只能顺序加列**: instant column 只能追加到
数据行末尾, 没有位置概念。所以:
- MySQL 8.0.12  : 引入 INSTANT, 仅支持末尾加列
- MySQL 8.0.29 : 才支持任意位置加列 (AFTER / FIRST)
- 8.0.12-8.0.28: ADD COLUMN x AFTER y 会**静默降级为 INPLACE** (重写全表)

→ 所以 "AFTER 一律不走原生" 不是保守估计, 是实现层面的硬约束。

## 三重门 + 一道兜底
一条 ALTER 想走原生, 必须同时满足:
    门 1  版本门   MySQL >= 8.0.12
    门 2  形态门   SQL 是纯 ADD COLUMN, 无 AFTER/FIRST/ALGORITHM/LOCK/分区子句,
                   新列非 AUTO_INCREMENT/PRIMARY KEY/STORED generated, 默认值非函数
    门 3  表条件门 InnoDB + ROW_FORMAT != Compressed + 无全文/空间索引
                   + 非临时表 + 非分区表
    兜底          生成的 SQL 强制追加 ALGORITHM=INSTANT

## 保守原则 (2026-10-21 18:51 拍板)
**预判失败一律走 gh-ost**。查不到版本 / 查不到表信息 / 版本号解析异常
→ 全部视为"不确定能否秒级完成" → 走最安全的在线方案。

注意这与现有 _get_table_size_info 的 fallback 方向**相反** (现有代码在查不到表大小
时当小表处理)。生产 DDL 上"查不到就当小表"是危险方向, 本模块必须反过来。
"""

import logging
import re
from typing import Dict, Optional, Tuple

import pymysql
from django.conf import settings

from .db import _get_creds

logger = logging.getLogger("default")

# INSTANT ADD COLUMN 的最低 MySQL 版本
INSTANT_ADD_COLUMN_MIN_VERSION = (8, 0, 12)

# 最低版本以下 / 版本解析失败 → 一律 gh-ost
INSTANT_MIN_VERSION_STR = "%d.%d.%d" % INSTANT_ADD_COLUMN_MIN_VERSION


# ===========================================================================
# 门 1：版本门
# ===========================================================================
def parse_mysql_version(version_str: str) -> Optional[Tuple[int, int, int]]:
    """解析 MySQL 版本号字符串 → (major, minor, patch)。

    支持: "8.0.22" / "5.7.44-log" / "8.0.43-0ubuntu0.22.04.1" / "8.4.0"
    解析失败返回 None (调用方必须走 gh-ost)。
    """
    if not version_str:
        return None
    m = re.match(r"^\s*(\d+)\.(\d+)\.(\d+)", str(version_str))
    if not m:
        return None
    try:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except (TypeError, ValueError):
        return None


def check_version(instance) -> Tuple[bool, str, dict]:
    """门 1: 查实例 MySQL 版本, 判断是否 >= 8.0.12。

    Returns:
        (passed, message, evidence)
        查不到 / 解析失败 → passed=False (保守走 gh-ost)
    """
    evidence = {"min_version": INSTANT_MIN_VERSION_STR}
    try:
        user, password, (host, port) = _get_creds(instance)
    except Exception as exc:  # noqa: BLE001
        return False, "取实例凭据失败，走 gh-ost（保守）：%s" % exc, evidence

    try:
        conn = pymysql.connect(
            host=host, port=port, user=user, password=password,
            connect_timeout=3, autocommit=True,
        )
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT VERSION()")
                row = cur.fetchone()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("DBA-bug-47: 查版本失败 instance=%s: %s",
                       getattr(instance, "instance_name", "?"), exc)
        return False, "查 MySQL 版本失败，走 gh-ost（保守）：%s" % exc, evidence

    if not row or not row[0]:
        return False, "MySQL 版本为空，走 gh-ost（保守）", evidence

    raw = str(row[0])
    evidence["raw_version"] = raw
    parsed = parse_mysql_version(raw)
    if parsed is None:
        return False, "版本号无法解析 (%s)，走 gh-ost（保守）" % raw, evidence
    evidence["parsed_version"] = ".".join(str(x) for x in parsed)

    if parsed < INSTANT_ADD_COLUMN_MIN_VERSION:
        return False, "MySQL %s < %s，不支持 INSTANT ADD COLUMN，走 gh-ost" % (
            evidence["parsed_version"], INSTANT_MIN_VERSION_STR,
        ), evidence

    return True, "MySQL %s >= %s，支持 INSTANT ADD COLUMN" % (
        evidence["parsed_version"], INSTANT_MIN_VERSION_STR,
    ), evidence


# ===========================================================================
# 门 2：形态门（纯 SQL 文本判断，不连库）
# ===========================================================================
# ALTER TABLE [db.]tbl ADD [COLUMN] col_name column_definition
_ADD_COLUMN_RE = re.compile(
    r"^\s*alter\s+table\s+(?:(?P<schema>`?\w+`?)\s*\.\s*)?`?(?P<table>\w+)`?\s+"
    r"(?P<body>.*)$",
    re.IGNORECASE | re.DOTALL,
)

# ALTER 子句里可能出现的"其他操作"，出现任何一个就不是纯 ADD COLUMN
_NON_PURE_ADD_PATTERNS = [
    ("after", re.compile(r"\bafter\s+`?\w+`?\s*$", re.IGNORECASE)),
    ("first", re.compile(r"\bfirst\s*$", re.IGNORECASE)),
    ("modify", re.compile(r"\bmodify\b", re.IGNORECASE)),
    ("change", re.compile(r"\bchange\b", re.IGNORECASE)),
    ("drop", re.compile(r"\bdrop\b", re.IGNORECASE)),
    ("rename", re.compile(r"\brename\b", re.IGNORECASE)),
    ("add index", re.compile(r"\badd\s+(unique\s+|fulltext\s+|spatial\s+)?index\b",
                             re.IGNORECASE)),
    ("add key", re.compile(r"\badd\s+(unique\s+|fulltext\s+|spatial\s+)?key\b",
                           re.IGNORECASE)),
    ("add constraint", re.compile(r"\badd\s+constraint\b", re.IGNORECASE)),
    ("add primary key", re.compile(r"\badd\s+primary\s+key\b", re.IGNORECASE)),
    ("add unique", re.compile(r"\badd\s+unique\b", re.IGNORECASE)),
    ("add fulltext", re.compile(r"\badd\s+fulltext\b", re.IGNORECASE)),
    ("add spatial", re.compile(r"\badd\s+spatial\b", re.IGNORECASE)),
    ("algorithm", re.compile(r"\balgorithm\s*=", re.IGNORECASE)),
    ("lock", re.compile(r"\block\s*=", re.IGNORECASE)),
    ("force", re.compile(r"\bforce\b", re.IGNORECASE)),
    ("partition", re.compile(r"\bpartition\b", re.IGNORECASE)),
    ("order by", re.compile(r"\border\s+by\b", re.IGNORECASE)),
    ("row_format", re.compile(r"\brow_format\s*=", re.IGNORECASE)),
    ("engine", re.compile(r"\bengine\s*=", re.IGNORECASE)),
    ("charset", re.compile(r"\b(default\s+)?charset\s*=", re.IGNORECASE)),
    ("collate", re.compile(r"\bcollate\b", re.IGNORECASE)),
    ## 注意: **不能拦 COMMENT**。
    ## 列级 COMMENT (`ADD COLUMN c INT NULL COMMENT 'xxx'`) 是**列定义的一部分**,
    ## 不影响 ALTER 走哪种算法, 加了照样能 INSTANT。
    ## 业务方写新字段时几乎必带 COMMENT, 拦掉它等于让整个特性形同虚设
    ## (2026-10-21 18:5x E2E 首轮实测踩到: S1 带 COMMENT 的 ADD COLUMN 被误拦, 走了 gh-ost)。
    ("auto_increment", re.compile(r"\bauto_increment\b", re.IGNORECASE)),
    ("primary key", re.compile(r"\bprimary\s+key\b", re.IGNORECASE)),
    ("unique key", re.compile(r"\bunique\b", re.IGNORECASE)),
    ("stored generated", re.compile(r"\bgenerated\s+always\s+as\s*\(.*\)\s+stored",
                                    re.IGNORECASE | re.DOTALL)),
    ("sr_/visible", re.compile(r"\b(invisible|visible)\b", re.IGNORECASE)),
]

# 逗号分隔的子句：一条 ALTER 里除了 ADD COLUMN 还有别的东西 → 不纯
_MULTI_CLAUSE_RE = re.compile(r",")

# ADD COLUMN 允许的"纯类型"关键字（用于确认 ADD COLUMN 后面跟的是列定义）
_ADD_COLUMN_HEAD_RE = re.compile(r"^add\s+(column\s+)?`?\w+`?\s+", re.IGNORECASE)


def check_alter_shape(alter_sql: str) -> Tuple[bool, str, dict]:
    """门 2: 判断 SQL 是否为"纯 ADD COLUMN 且无位置子句"。

    Returns:
        (passed, message, evidence)
    """
    evidence: dict = {}
    if not alter_sql:
        return False, "SQL 为空，走 gh-ost（保守）", evidence

    cleaned = alter_sql.strip().rstrip(";").strip()
    evidence["sql"] = cleaned[:200]

    m = _ADD_COLUMN_RE.match(cleaned)
    if not m:
        return False, "不是 ALTER TABLE 语句（CREATE INDEX 等），走 gh-ost", evidence
    body = (m.group("body") or "").strip()
    evidence["body"] = body[:200]

    if not body:
        return False, "ALTER 无子句，走 gh-ost（保守）", evidence

    # 必须以 ADD [COLUMN] col 开头
    if not _ADD_COLUMN_HEAD_RE.match(body):
        return False, "子句不是 ADD COLUMN 开头（实际: %s），走 gh-ost" % body[:60], evidence

    # 多子句（逗号分隔）→ 不纯
    if _MULTI_CLAUSE_RE.search(body):
        return False, "一条 ALTER 含多个子句（非纯 ADD COLUMN），走 gh-ost", evidence

    # 逐个检查禁止模式
    for label, pat in _NON_PURE_ADD_PATTERNS:
        if pat.search(body):
            return False, "含 %s 子句，INSTANT 不适用，走 gh-ost" % label, evidence

    # 默认值函数表达式（NOW() / UUID() 等）→ 不纯
    default_fn = re.search(
        r"\bdefault\s+(\(?\s*)?(now|current_timestamp|uuid|rand|curdate|sysdate)\s*\(",
        body, re.IGNORECASE,
    )
    if default_fn:
        return False, "默认值是函数表达式（%s），INSTANT 不支持，走 gh-ost" % \
            default_fn.group(2), evidence

    # virtual generated column 是允许的（INSTANT 支持），stored 不支持（上面已拦）
    return True, "纯 ADD COLUMN，无位置/算法/锁子句，符合 INSTANT 形态", evidence


# ===========================================================================
# 门 3：表条件门
# ===========================================================================
def check_table_conditions(instance, db_name: str, table_name: str) -> Tuple[bool, str, dict]:
    """门 3: 查表的 ENGINE / ROW_FORMAT / 索引情况。

    Returns:
        (passed, message, evidence)
        查不到 → passed=False (保守走 gh-ost)
    """
    evidence: dict = {"db": db_name, "table": table_name}
    try:
        user, password, (host, port) = _get_creds(instance)
    except Exception as exc:  # noqa: BLE001
        return False, "取实例凭据失败，走 gh-ost（保守）：%s" % exc, evidence

    conn = None
    try:
        conn = pymysql.connect(
            host=host, port=port, user=user, password=password,
            database=db_name, connect_timeout=5, autocommit=True,
            charset="utf8mb4",
        )
        cur = conn.cursor()
        cur.execute(
            "SELECT ENGINE, ROW_FORMAT, TABLE_TYPE FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
            (db_name, table_name),
        )
        row = cur.fetchone()
        if not row:
            return False, "查不到表 %s.%s，走 gh-ost（保守）" % (db_name, table_name), evidence

        engine, row_format, table_type = row[0], row[1], row[2]
        evidence.update({"engine": engine, "row_format": row_format, "table_type": table_type})

        if (engine or "").upper() != "INNODB":
            return False, "ENGINE=%s 非 InnoDB，INSTANT 不支持，走 gh-ost" % engine, evidence
        if (row_format or "").lower() == "compressed":
            return False, "ROW_FORMAT=Compressed，INSTANT 不支持，走 gh-ost", evidence
        if (table_type or "").upper() != "BASE TABLE":
            return False, "TABLE_TYPE=%s 非基础表（视图/临时表），走 gh-ost" % table_type, evidence

        # 全文索引 / 空间索引 → 不支持 INSTANT
        cur.execute(
            "SELECT INDEX_TYPE FROM information_schema.STATISTICS "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s "
            "AND INDEX_TYPE IN ('FULLTEXT','SPATIAL') LIMIT 1",
            (db_name, table_name),
        )
        fts = cur.fetchone()
        if fts:
            return False, "表上有 %s 索引，INSTANT 不支持，走 gh-ost" % fts[0], evidence

        # 分区表 → 不支持 INSTANT
        cur.execute(
            "SELECT COUNT(*) FROM information_schema.PARTITIONS "
            "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND PARTITION_NAME IS NOT NULL",
            (db_name, table_name),
        )
        parts = cur.fetchone()
        if parts and int(parts[0] or 0) > 0:
            return False, "分区表有 %s 个分区，INSTANT 不支持，走 gh-ost" % parts[0], evidence

        # 8.0.29+ 有行版本上限（64），接近上限时加列会报 4092
        try:
            cur.execute(
                "SELECT TOTAL_ROW_VERSIONS FROM information_schema.INNODB_TABLES WHERE NAME=%s",
                ("%s/%s" % (db_name, table_name),)
            )
            rv = cur.fetchone()
            if rv and rv[0] is not None:
                evidence["total_row_versions"] = int(rv[0])
                if int(rv[0]) >= 60:
                    return False, "行版本数 %s 已接近上限 64，加列会被拒，走 gh-ost" % rv[0], evidence
        except pymysql.MySQLError:
            # 8.0.12-8.0.28 没有 TOTAL_ROW_VERSIONS 列，忽略
            evidence["total_row_versions"] = "N/A (<8.0.29)"

        cur.close()
    except pymysql.MySQLError as exc:
        logger.warning("DBA-bug-47: 表条件检查失败 %s.%s: %s", db_name, table_name, exc)
        return False, "表条件检查失败，走 gh-ost（保守）：%s" % exc, evidence
    except Exception as exc:  # noqa: BLE001
        logger.warning("DBA-bug-47: 表条件检查异常 %s.%s: %s", db_name, table_name, exc)
        return False, "表条件检查异常，走 gh-ost（保守）：%s" % exc, evidence
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    return True, "InnoDB / %s / 无全文空间索引 / 非分区表，符合 INSTANT 表条件" % row_format, evidence


# ===========================================================================
# 编排：三重门
# ===========================================================================
def can_use_instant_add_column(instance, db_name: str, table_name: str,
                               alter_sql: str) -> Tuple[bool, str, dict]:
    """判断一条 ALTER 能否走原生 INSTANT 秒级加列。

    总开关 CUSTOM_GH_OST_SMART_INSTANT_ADD_COLUMN 关闭时直接返回 False。

    Returns:
        (can_native, reason, report)  report 含每道门的明细, 用于工单页展示
    """
    report: dict = {"enabled": False, "gates": {}}

    if not getattr(settings, "CUSTOM_GH_OST_SMART_INSTANT_ADD_COLUMN", True):
        report["reason"] = "CUSTOM_GH_OST_SMART_INSTANT_ADD_COLUMN=False，已关闭"
        return False, report["reason"], report
    report["enabled"] = True

    # 门 1
    ok1, msg1, ev1 = check_version(instance)
    report["gates"]["version"] = {"passed": ok1, "message": msg1, "evidence": ev1}

    # 门 2（纯文本，先做，省一次 DB 往返）
    ok2, msg2, ev2 = check_alter_shape(alter_sql)
    report["gates"]["shape"] = {"passed": ok2, "message": msg2, "evidence": ev2}

    if not ok2:
        report["reason"] = msg2
        return False, msg2, report

    # 门 3
    ok3, msg3, ev3 = check_table_conditions(instance, db_name, table_name)
    report["gates"]["table"] = {"passed": ok3, "message": msg3, "evidence": ev3}

    if not (ok1 and ok2 and ok3):
        failed = [n for n, g in report["gates"].items() if not g["passed"]]
        report["reason"] = "未通过门: %s" % ", ".join(failed)
        return False, report["reason"], report

    report["reason"] = "8.0.12+ 纯 ADD COLUMN 且表条件满足，可走 INSTANT 原生秒级加列"
    return True, report["reason"], report


def build_instant_alter_sql(alter_sql: str) -> str:
    """给 ALTER 追加 ALGORITHM=INSTANT（兜底）。

    ## 为什么必须加 (2026-10-21 18:51 拍板)
    MySQL 默认会"尽量"选 INSTANT, 但不满足条件时会**静默降级**为 INPLACE / COPY
    并继续执行 —— 你看到的是"成功", 实际却锁表几小时。
    显式追加后, 不满足条件会**立刻报错 1845/1846**, 把风险暴露在执行当场。
    """
    s = alter_sql.strip().rstrip(";").strip()
    if not s:
        return s
    # 已显式带 ALGORITHM 的原样返回 (但形态门会先拦掉, 这里只是防御)
    if re.search(r"\balgorithm\s*=", s, re.IGNORECASE):
        return s
    return "%s, ALGORITHM=INSTANT" % s