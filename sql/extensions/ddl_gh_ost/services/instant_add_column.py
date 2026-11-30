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
import time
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
## CUSTOM-MODIFIED: 2026-11-30 after/first 去掉行尾锚定 @ mavis
## 关联: docs/changelogs/2026-11-30_ddl-instant-shape-gate-multicolumn.md
## 业务: "ADD b int AFTER x COMMENT 'y'" 这种 AFTER 不在行尾 (后面跟了 COMMENT),
##       原来的 `\s*$` 锚定匹配不到 -> AFTER 漏检 -> 静默降级 INPLACE 重写全表。
##       扫描前已剥掉字符串字面量 + 已剥掉列名, 不会误伤 COMMENT / 同名列名。
_NON_PURE_ADD_PATTERNS = [
    ("after", re.compile(r"\bafter\s+`?\w+`?", re.IGNORECASE)),
    ("first", re.compile(r"\bfirst\b", re.IGNORECASE)),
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

# ===========================================================================
# 顶层逗号切分 + 字符串字面量剥离
# ===========================================================================
## CUSTOM-MODIFIED: 2026-11-30 新增 @ mavis
## 关联: docs/changelogs/2026-11-30_ddl-instant-shape-gate-multicolumn.md
## 根因: 老代码用 `re.search(",")` 判断"这条 ALTER 含多个子句", 但逗号可能出现在
##       ① 类型定义内部 (decimal(15,2) / enum('a','b') / set(...) / point(x,y))
##       ② COMMENT 文本里
##       ③ 多个**合法**的 ADD COLUMN 之间 (8.0.12+ 支持一条语句加多个末尾列)
##       => 多列 ADD COLUMN / 单列 decimal 全被误判成"非纯", 降级 INPLACE,
##          大表 (>=50MB) 被推进 gh-ost 队列, 工单页「立即执行」按钮消失。
## 修法: 用顶层逗号切分 (括号内 / 引号内不算), 逐子句独立判定。
##       复用 column_diff.py 的 _split_top_level_commas (同 services 层, 无循环依赖)。
_STRING_LITERAL_RE = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"", re.DOTALL)


def _strip_string_literals(text: str) -> str:
    """把字符串字面量 (COMMENT / 默认值) 替换成等长空格。

    目的: 关键字扫描前先剥掉引号内容, 避免 COMMENT 里出现
    'after' / 'drop' / 'change' 等词被误判成 DDL 子句。
    等长替换 (而不是删除) 是为了不影响后续正则的位置信息。
    """
    if not text:
        return text

    def _rep(m):
        return " " * len(m.group(0))

    return _STRING_LITERAL_RE.sub(_rep, text)


def _split_top_level_commas(text: str) -> list:
    """顶层逗号切分 (忽略 () 和 '' 里的逗号)。

    与 column_diff.py:690 的同名函数同款 (DBA-bug-8 实战沉淀)。
    """
    parts = []
    depth = 0
    in_quote = False
    quote_char = ""
    current = []
    for ch in text:
        if in_quote:
            current.append(ch)
            if ch == quote_char:
                in_quote = False
        elif ch in ("'", '"'):
            in_quote = True
            quote_char = ch
            current.append(ch)
        elif ch == "(":
            depth += 1
            current.append(ch)
        elif ch == ")":
            depth -= 1
            current.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    if current:
        parts.append("".join(current))
    return parts


# ADD 后面的第一个 token 是这些时, 说明是**表级操作**而不是 ADD COLUMN
_ADD_OPERATION_KEYWORDS = frozenset([
    "index", "key", "constraint", "primary", "unique", "fulltext",
    "spatial", "check", "foreign", "partition", "period",
])

_ADD_HEAD_RE = re.compile(r"^add\s+(?P<rest>.*)$", re.IGNORECASE | re.DOTALL)
_COL_NAME_RE = re.compile(r"^`?([A-Za-z_][A-Za-z0-9_]*)`?\s*(?P<definition>.*)$",
                          re.DOTALL)


def _check_add_column_clause(clause: str, idx: int) -> Tuple[bool, str, str]:
    """判定单个子句是不是"纯 ADD COLUMN"。

    Returns:
        (ok, message, column_name)
    """
    prefix = "第 %d 个子句" % (idx + 1)
    m = _ADD_HEAD_RE.match(clause.strip())
    if not m:
        return False, "%s 不是 ADD COLUMN 子句（实际: %s），走 gh-ost" % (
            prefix, clause[:60]), ""
    rest = m.group("rest").strip()

    # 显式 "ADD COLUMN xxx" -> 列名后面即使跟保留字也是列名 (如 `ADD COLUMN \`index\` int`)
    explicit_column = False
    cm = re.match(r"^column\s+(?P<rest>.*)$", rest, re.IGNORECASE | re.DOTALL)
    if cm:
        explicit_column = True
        rest = cm.group("rest").strip()

    nm = _COL_NAME_RE.match(rest)
    if not nm:
        return False, "%s ADD COLUMN 语法不完整: %s" % (prefix, clause[:60]), ""
    col_name = nm.group(1)
    definition = (nm.group("definition") or "").strip()

    # 没写 COLUMN 关键字时, 第一个 token 是表级操作关键字 -> 不是 ADD COLUMN
    if not explicit_column and col_name.lower() in _ADD_OPERATION_KEYWORDS:
        return False, "%s 是表级操作 (ADD %s)，不是 ADD COLUMN，走 gh-ost" % (
            prefix, col_name.upper()), ""

    if not definition:
        return False, "%s ADD COLUMN %s 缺列定义，走 gh-ost" % (prefix, col_name), ""

    # 关键字扫描: 剥字符串字面量 (COMMENT 里的词不算) + 只扫列定义 (不含列名)
    scan = _strip_string_literals(definition)
    for label, pat in _NON_PURE_ADD_PATTERNS:
        if pat.search(scan):
            return False, "%s 含 %s 子句，INSTANT 不适用，走 gh-ost" % (
                prefix, label), ""

    # 默认值函数表达式 (NOW() / UUID() 等) -> 不纯
    default_fn = re.search(
        r"\bdefault\s+(\(?\s*)?(now|current_timestamp|uuid|rand|curdate|sysdate)\s*\(",
        scan, re.IGNORECASE,
    )
    if default_fn:
        return False, "%s 默认值是函数表达式（%s），INSTANT 不支持，走 gh-ost" % (
            prefix, default_fn.group(2)), ""

    return True, "", col_name


def check_alter_shape(alter_sql: str) -> Tuple[bool, str, dict]:
    """门 2: 判断 SQL 是否为"纯 ADD COLUMN 且无位置子句"。

    ## CUSTOM-MODIFIED: 2026-11-30 逐子句判定 @ mavis
    ## 关联: docs/changelogs/2026-11-30_ddl-instant-shape-gate-multicolumn.md
    ## 业务: 8.0.12+ 支持一条 ALTER 加**多个末尾列** (受 innodb_instant_add_cols
    ##       默认 64 约束), 业务方最常见的写法就是一条加几列。
    ##       老代码用裸逗号判"多子句" -> 多列 / 单列 decimal 全部被误拦 -> 降级
    ##       INPLACE -> 大表被推进 gh-ost 队列。
    ## 修法: 顶层逗号切分, 逐子句独立判定。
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

    # 顶层逗号切分 (忽略 () 和 '' 里的逗号)
    clauses = [c.strip() for c in _split_top_level_commas(body) if c.strip()]
    evidence["clause_count"] = len(clauses)
    if not clauses:
        return False, "ALTER 无子句，走 gh-ost（保守）", evidence

    column_names = []
    for idx, clause in enumerate(clauses):
        ok, msg, name = _check_add_column_clause(clause, idx)
        if not ok:
            evidence["failed_clause"] = clause[:120]
            return False, msg, evidence
        column_names.append(name)

    evidence["column_count"] = len(column_names)
    evidence["column_names"] = column_names
    return True, (
        "纯 ADD COLUMN ×%d，无位置/算法/锁子句，符合 INSTANT 形态"
        % len(column_names)
    ), evidence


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
# 表条件门缓存 (2026-11-30 新增)
# ===========================================================================
## 背景: evaluate_ddl_risk 的 INSTANT 短路现在会调门 3 (check_table_conditions),
##       而门 3 要跑 4 条 information_schema 查询。一条工单 N 条 ALTER 就要
##       4N 次查询 —— 提交页 SQL 检测 / 工单详情页每次打开都重来一遍。
## 做法: 按 (实例, 库, 表) 缓存 60 秒。同一次请求里同一张表的多次判定只查一次。
## 风险: 表结构在 60 秒内改成分区表 / 加全文索引的概率极低; 且这是"预判",
##       真正执行时 MySQL 自己的 ALGORITHM=INSTANT 会当场报 1845/1846 兜底。
_TABLE_COND_CACHE = {}
_TABLE_COND_CACHE_TTL = 60


def check_table_conditions_cached(instance, db_name: str, table_name: str):
    """带 TTL 缓存的门 3 (见上方缓存说明)。"""
    key = (getattr(instance, "id", None), db_name, table_name)
    now = time.time()
    hit = _TABLE_COND_CACHE.get(key)
    if hit and (now - hit[0]) < _TABLE_COND_CACHE_TTL:
        return hit[1], hit[2], hit[3]
    ok, msg, ev = check_table_conditions(instance, db_name, table_name)
    _TABLE_COND_CACHE[key] = (now, ok, msg, ev)
    return ok, msg, ev


def clear_table_conditions_cache():
    """清空门 3 缓存 (测试用 / 长驻进程手动刷新用)。"""
    _TABLE_COND_CACHE.clear()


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