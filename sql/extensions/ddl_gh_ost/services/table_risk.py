"""
DDL 风险分档：按「操作类型 × 表字节数」决定走原生还是走 gh-ost。

## CUSTOM-MODIFIED: DBA-bug-48 新增 @ 2026-10-21 @ mavis
关联设计: docs/changelogs/2026-10-21_dba-bug-48-risk-tiered-threshold.md

## 业务背景 (2026-10-21 19:14 阿达叔叔拍板)
老逻辑对**所有** ALTER 用同一组阈值 (10万行 / 100MB), 但不同操作的原生风险差3 个数量级:

| 操作                | 8.0.12~8.0.28 原生算法 | 锁写? | 耗时|
|---------------------|------------------------|-------|-----|
| ADD COLUMN          | INSTANT               | 否    | 秒级 (DBA-bug 47 已短路) |
| ADD COLUMN..AFTER   | INPLACE 重写          | 否    | ∝ 字节数 |
| ADD INDEX           | INPLACE rebuild       | 否    | ∝ 字节数 |
| MODIFY COLUMN       | COPY                  | **是** | ∝ 字节数, 阻塞业务 |
| CONVERT CHARSET     | COPY                  | **是** | ∝ 字节数, 最危险 |

MODIFY (锁写) 和 ADD COLUMN (秒级) 用同一个阈值是最大的结构性问题。

## 生产实测诊断 (2026-10-21 110 prod 只读)
1. **版本分布**: 15 个业务实例全部 8.0.22+, **零个 5.7** → 不为5.7 单独设阈值
2. **行数 vs 字节**: 每行字节数 122B~1612B **跨度 13 倍** → 阈值主判据改字节数
3. **TABLE_ROWS 精度**: 偏差仅 11.1% → **推翻"改精确COUNT"假设**, 不做
4. **当前命中**: 333 表命中 21 表 (6.3%)

## 四项拍板 (2026-10-21 19:14)
1. COPY 类   字节 >= 30MB → gh-ost
2. INPLACE 类 字节 >= 50MB → gh-ost
3. **查不到表信息/版本 → 一律 gh-ost** (保守, 与 DBA-bug 47 一致)
4. 先 134 dev 验证再上生产

## 修正的既有缺陷
老代码 `ddl_gh_ost/views.py` smart 分流里:
    except Exception: pass      # size_info 失败当小表 → 走原生 ALTER
失败原因是实例连不上/权限不足时, 生产大表上就是锁表事故。
本模块统一走保守方向。

## 三处调用点共用 (消除硬编码漂移)
- ddl_gh_ost/views.py       smart 模式分流
- sql/views.py             详情页大表红色alert
- ddl_gh_ost/services/column_diff.py  字段 diff 告警
"""

import logging
import re
from typing import Dict, Optional, Tuple

import pymysql
from django.conf import settings

logger = logging.getLogger("default")

# ===========================================================================
# 风险等级
# ===========================================================================
RISK_INSTANT = "instant"      # 秒级, 不看表大小
RISK_INPLACE = "inplace"      # INPLACE rebuild, 不锁 DML, 耗时 ∝ 字节数
RISK_COPY = "copy"            # COPY 锁写, 阻塞业务, 最危险
RISK_UNKNOWN = "unknown"      # 识别不了 → 按最保守处理

# 默认字节阈值 (MB) —— 2026-10-21 19:14 拍板
DEFAULT_COPY_THRESHOLD_MB = 30
DEFAULT_INPLACE_THRESHOLD_MB = 50
# 旧行为回退用
DEFAULT_ROW_THRESHOLD = 100000
DEFAULT_SIZE_THRESHOLD_MB = 100

INSTANT_MIN_VERSION = (8, 0, 12)


def _setting_int(name: str, default: int) -> int:
    try:
        v = getattr(settings, name, default)
        return int(v) if v is not None else default
    except (TypeError, ValueError):
        return default


def copy_threshold_mb() -> int:
    return _setting_int("CUSTOM_DDL_RISK_COPY_THRESHOLD_MB", DEFAULT_COPY_THRESHOLD_MB)


def inplace_threshold_mb() -> int:
    return _setting_int("CUSTOM_DDL_RISK_INPLACE_THRESHOLD_MB",
                        DEFAULT_INPLACE_THRESHOLD_MB)


def byte_based_enabled() -> bool:
    """CUSTOM_DDL_RISK_BYTE_BASED 关闭时退回旧的行数+字节双阈值。"""
    return bool(getattr(settings, "CUSTOM_DDL_RISK_BYTE_BASED", True))


# ===========================================================================
# 操作类型解析
# ===========================================================================
_ALTER_HEAD_RE = re.compile(
    r"^\s*alter\s+table\s+(?:(?P<schema>`?\w+`?)\s*\.\s*)?`?(?P<table>\w+)`?\s+"
    r"(?P<body>.*)$",
    re.IGNORECASE | re.DOTALL,
)

# COPY 类: 会锁写重写全表
_COPY_PATTERNS = [
    ("modify", re.compile(r"\bmodify\s+(column\s+)?`?\w+`?", re.IGNORECASE)),
    ("change", re.compile(r"\bchange\s+(column\s+)?`?\w+`?", re.IGNORECASE)),
    ("convert_charset", re.compile(r"\bconvert\s+to\s+", re.IGNORECASE)),
    ("default_charset", re.compile(r"\b(default\s+)?charset\s*=", re.IGNORECASE)),
    ("collate", re.compile(r"\bcollate\b", re.IGNORECASE)),
    ("engine", re.compile(r"\bengine\s*=", re.IGNORECASE)),
    ("row_format", re.compile(r"\brow_format\s*=", re.IGNORECASE)),
]

# INPLACE 类: 不锁 DML 但要 rebuild 一遍
_INPLACE_PATTERNS = [
    ("add_index", re.compile(
        r"\badd\s+(unique\s+|fulltext\s+|spatial\s+)?(index|key)\b", re.IGNORECASE)),
    ("drop_index", re.compile(r"\bdrop\s+(index|key)\b", re.IGNORECASE)),
    ("drop_column", re.compile(r"\bdrop\s+(column\s+)?`?\w+`?", re.IGNORECASE)),
    ("add_column_after", re.compile(r"\bafter\s+`?\w+`?\s*$", re.IGNORECASE)),
    ("add_column_first", re.compile(r"\bfirst\s*$", re.IGNORECASE)),
    ("add_constraint", re.compile(r"\badd\s+(constraint|foreign\s+key)\b",
                                  re.IGNORECASE)),
    ("rename_table", re.compile(r"\brename\s+(to\b|table\b|index|key)", re.IGNORECASE)),
]

## CUSTOM-MODIFIED: DBA-bug 52 独立索引语句识别 @ 2026-10-28 @ mavis
## 关联: docs/changelogs/2026-10-28_dba-bug-52-create-index-false-big-table-alert.md
## 业务: 10/28 生产 hly_mid_monitor.t_party_api (0 行 / 0.1MB) 建索引, 提交页弹红色
##       "大表 DDL" 告警 + 自动勾 gh-ost —— 阈值 10w 行 / 100MB, 差了三个数量级还报。
## 根因: 下面 classify_alter_operation 只认 ALTER TABLE, CREATE INDEX 落到
##       "未知类型 -> 保守走 gh-ost" -> 误判大表 (而且执行层也被带偏, 小表建索引
##       本可以一条原生 SQL 秒级完成, 却被强制拉进 gh-ost 6 道预检)。
## 修法: 独立索引语句判 INPLACE —— 跟 ALTER TABLE ADD/DROP INDEX 同风险等级。
##       DBA-bug-10 早就把 CREATE INDEX 当作"等价 ALTER ADD INDEX"处理 (sync_trigger
##       的 _CREATE_INDEX_PATTERN), 这里把两处实现对齐, 不再漂移。
## 安全性: MySQL 5.7/8.0 的 CREATE INDEX 默认 ALGORITHM=INPLACE, LOCK=NONE,
##       只 rebuild 索引不锁 DML; 走 INPLACE 阈值 50MB (DBA-bug-48 拍板) ——
##       小表走原生, 真大表仍命中阈值走 gh-ost, 大表防呆不失效。
_CREATE_INDEX_HEAD_RE = re.compile(
    r"^\s*create\s+(?:unique\s+|fulltext\s+|spatial\s+)?index\b",
    re.IGNORECASE,
)
_DROP_INDEX_HEAD_RE = re.compile(
    r"^\s*drop\s+index\b",
    re.IGNORECASE,
)


def classify_alter_operation(alter_sql: str) -> Tuple[str, str]:
    """判断一条 ALTER 的原生风险等级 (不看表大小)。

    Returns:
        (risk_level, matched_label)
        risk_level ∈ {instant, inplace, copy, unknown}
    """
    if not alter_sql:
        return RISK_UNKNOWN, "SQL 为空"

    cleaned = alter_sql.strip().rstrip(";").strip()
    m = _ALTER_HEAD_RE.match(cleaned)
    if not m:
        ## CUSTOM-MODIFIED: DBA-bug 52 独立索引语句判 INPLACE @ 2026-10-28 @ mavis
        ## 关联: docs/changelogs/2026-10-28_dba-bug-52-create-index-false-big-table-alert.md
        ## 根因: 原来这里直接 return RISK_UNKNOWN, 而 evaluate_ddl_risk 对 unknown 是
        ##       "保守走 gh-ost" -> 空表建索引也被报成"大表 DDL"。
        if _CREATE_INDEX_HEAD_RE.match(cleaned):
            return RISK_INPLACE, "create_index"
        if _DROP_INDEX_HEAD_RE.match(cleaned):
            return RISK_INPLACE, "drop_index"
        return RISK_UNKNOWN, "不是 ALTER TABLE 语句"
    body = (m.group("body") or "").strip()
    if not body:
        return RISK_UNKNOWN, "ALTER 无子句"

    # 先看 INSTANT (8.0.12+ 纯 ADD COLUMN)
    from .instant_add_column import check_alter_shape, parse_mysql_version  # noqa: F401
    # 这里只做形态判断, 版本判断交给调用方 (check_alter_shape 不看版本)
    ok_shape, shape_msg, _ = check_alter_shape(cleaned)
    if ok_shape:
        # 纯 ADD COLUMN: 8.0.12+ 走 INSTANT (调用方按版本决定)
        return RISK_INSTANT, "纯 ADD COLUMN (8.0.12+ 走 INSTANT 秒级)"

    # COPY 类优先于INPLACE (COPY 更危险)
    for label, pat in _COPY_PATTERNS:
        if pat.search(body):
            return RISK_COPY, label

    for label, pat in _INPLACE_PATTERNS:
        if pat.search(body):
            return RISK_INPLACE, label

    # 纯 ADD COLUMN 但带 AFTER/FIRST → 上面 inplace 已覆盖; 带 ALGORITHM/LOCK 等
    if re.match(r"^add\s+(column\s+)?`?\w+`?\s", body, re.IGNORECASE):
        return RISK_INPLACE, "ADD COLUMN 但不满足 INSTANT 条件"

    return RISK_UNKNOWN, "无法识别的 ALTER 类型: %s" % body[:60]


# ===========================================================================
# 版本 / 表信息探测
# ===========================================================================
def fetch_mysql_version(instance) -> Optional[Tuple[int, int, int]]:
    """查实例 MySQL 版本。失败返回 None (调用方必须走 gh-ost)。"""
    try:
        from .db import _get_creds
        user, password, (host, port) = _get_creds(instance)
    except Exception as exc:  # noqa: BLE001
        logger.warning("DBA-bug-48: 取凭据失败: %s", exc)
        return None
    conn = None
    try:
        conn = pymysql.connect(host=host, port=port, user=user, password=password,
                               connect_timeout=3, autocommit=True)
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            row = cur.fetchone()
        if not row or not row[0]:
            return None
        from .instant_add_column import parse_mysql_version
        return parse_mysql_version(str(row[0]))
    except Exception as exc:  # noqa: BLE001
        logger.warning("DBA-bug-48: 查版本失败: %s", exc)
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def fetch_table_size(instance, db_name: str, table_name: str) -> Optional[dict]:
    """查表字节数 + 行数。失败返回 None (调用方必须走 gh-ost)。

    字节数 = DATA_LENGTH + INDEX_LENGTH (**精确值**, 非估算), 这是锁表耗时的
    决定因素; TABLE_ROWS 是估算 (实测偏差 11%), 仅作展示。
    """
    if not (instance and db_name and table_name):
        return None
    try:
        from .db import _get_creds
        user, password, (host, port) = _get_creds(instance)
    except Exception as exc:  # noqa: BLE001
        logger.warning("DBA-bug-48: 取凭据失败 %s.%s: %s", db_name, table_name, exc)
        return None
    conn = None
    try:
        conn = pymysql.connect(host=host, port=port, user=user, password=password,
                               database=db_name, connect_timeout=5, autocommit=True)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT TABLE_ROWS, DATA_LENGTH, INDEX_LENGTH "
                "FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
                (db_name, table_name),
            )
            row = cur.fetchone()
        if not row:
            return None
        rows = int(row[0] or 0)
        size_bytes = int((row[1] or 0) + (row[2] or 0))
        return {
            "rows": rows,
            "size_bytes": size_bytes,
            "size_mb": round(size_bytes / 1024 / 1024, 1),
            "table_name": table_name,
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("DBA-bug-48: 查表大小失败 %s.%s: %s", db_name, table_name, exc)
        return None
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


# ===========================================================================
# 核心决策
# ===========================================================================
def evaluate_ddl_risk(instance, db_name: str, table_name: str,
                      alter_sql: str) -> Dict:
    """评估一条 ALTER 的 DDL 风险, 决定走原生还是 gh-ost。

    Returns:
        {
          "use_ghost": bool,        # True=走 gh-ost, False=走原生
          "risk_level": str,        # instant/inplace/copy/unknown
          "reason": str,            # 人类可读原因 (给工单页展示)
          "table": str,
          "threshold_mb": int,      # 实际用的字节阈值
          "threshold_source": str,  # copy/inplace/legacy/byte_based
          "size_mb": float|None,
          "rows": int|None,
          "version": str|None,
          "degraded": bool,         # True=预判失败, 保守降级到 gh-ost
        }
    """
    result = {
        "use_ghost": True,          # 默认保守: 走 gh-ost
        "risk_level": RISK_UNKNOWN,
        "reason": "",
        "table": table_name,
        "threshold_mb": 0,
        "threshold_source": "",
        "size_mb": None,
        "rows": None,
        "version": None,
        "degraded": False,
    }

    # ---- 1. 查版本 ----
    version = fetch_mysql_version(instance)
    if version is None:
        result["degraded"] = True
        result["reason"] = "查不到 MySQL 版本，走 gh-ost（保守）"
        return result
    result["version"] = ".".join(str(x) for x in version)

    # ---- 2. 解析操作类型 ----
    risk, matched = classify_alter_operation(alter_sql)
    result["risk_level"] = risk

    # ---- 3. 查表大小 (INSTANT 短路**之前**) ----
    ## CUSTOM-MODIFIED: DBA-bug-48 E2E 修正 @ 2026-10-21
    ## E2E 抓到的 bug: INSTANT 短路原本放在查表之前, 导致**表不存在时也直接放行原生**
    ## (use_ghost=False)。表都不存在, 无论 INSTANT 与否都不该放行 —— precheck / gh-ost
    ## 会报明确的"表不存在", 而走原生会拿到一个含糊的 SQL 错误。
    ## 拍板 (2026-10-21 19:14): 查不到表信息 → 一律 gh-ost (保守)。
    size_info = fetch_table_size(instance, db_name, table_name)
    if size_info is None:
        result["degraded"] = True
        result["reason"] = "查不到表 %s.%s，走 gh-ost（保守）" % (db_name, table_name)
        return result
    result["size_mb"] = size_info["size_mb"]
    result["rows"] = size_info["rows"]

    # ---- 4. INSTANT 短路 (8.0.12+ 纯 ADD COLUMN) ----
    if risk == RISK_INSTANT:
        if version >= INSTANT_MIN_VERSION:
            result["use_ghost"] = False
            result["threshold_source"] = "instant"
            result["reason"] = (
                "MySQL %s + %s → INSTANT 秒级原生（表 %.1fMB，无视大小）"
                % (result["version"], matched, size_info["size_mb"])
            )
            return result
        # 版本不够 (5.7 等): ADD COLUMN 走 COPY, 按 COPY 阈值处理
        risk = RISK_COPY
        matched = "ADD COLUMN (版本 %s 无 INSTANT, 走 COPY)" % result["version"]
        result["risk_level"] = risk

    # ---- 5. 未知类型 → 保守 ----
    if risk in (RISK_UNKNOWN,):
        result["degraded"] = True
        result["reason"] = "无法识别 ALTER 类型(%s)，走 gh-ost（保守）" % matched
        return result

    # ---- 6. 字节阈值判定 ----
    if not byte_based_enabled():
        # 回退旧行为: 行数 + 字节双阈值
        row_thr = _setting_int("CUSTOM_BIG_TABLE_ROW_THRESHOLD", DEFAULT_ROW_THRESHOLD)
        size_thr = _setting_int("CUSTOM_BIG_TABLE_SIZE_THRESHOLD_MB",
                                DEFAULT_SIZE_THRESHOLD_MB)
        result["threshold_source"] = "legacy"
        result["threshold_mb"] = size_thr
        if size_info["rows"] >= row_thr or size_info["size_mb"] >= size_thr:
            result["use_ghost"] = True
            result["reason"] = (
                "旧阈值命中: %d 行(≥%d) 或 %.1fMB(≥%dMB)"
                % (size_info["rows"], row_thr, size_info["size_mb"], size_thr)
            )
        else:
            result["use_ghost"] = False
            result["reason"] = "旧阈值未命中: %d 行, %.1fMB" % (
                size_info["rows"], size_info["size_mb"])
        return result

    thr = copy_threshold_mb() if risk == RISK_COPY else inplace_threshold_mb()
    result["threshold_mb"] = thr
    result["threshold_source"] = risk

    if size_info["size_mb"] >= thr:
        result["use_ghost"] = True
        result["reason"] = (
            "%s 类操作，%.1fMB ≥ %dMB → 走 gh-ost"
            % (risk.upper(), size_info["size_mb"], thr)
        )
    else:
        result["use_ghost"] = False
        result["reason"] = (
            "%s 类操作，%.1fMB < %dMB → 走原生"
            % (risk.upper(), size_info["size_mb"], thr)
        )
    return result


def build_big_table_alert(instance, db_name: str, table_name: str,
                         alter_sql: str) -> Optional[Dict]:
    """给详情页 / 提交页的大表红色 alert 用。

    与 evaluate_ddl_risk 同源, 保证 alert 与实际分流一致。
    返回 alert dict, 或者"不该 alert"时返回 None。
    """
    decision = evaluate_ddl_risk(instance, db_name, table_name, alter_sql)
    if not decision["use_ghost"]:
        return None

    return {
        # 向后兼容字段 (老模板/detail.html 依赖)
        "table_name": table_name,
        "rows": decision.get("rows") or 0,
        "size_mb": decision.get("size_mb") or 0.0,
        "row_threshold": _setting_int("CUSTOM_BIG_TABLE_ROW_THRESHOLD",
                                      DEFAULT_ROW_THRESHOLD),
        "size_threshold_mb": _setting_int("CUSTOM_BIG_TABLE_SIZE_THRESHOLD_MB",
                                          DEFAULT_SIZE_THRESHOLD_MB),
        # 新字段
        "risk_level": decision["risk_level"],
        "threshold_mb": decision["threshold_mb"],
        "threshold_source": decision["threshold_source"],
        "reason": decision["reason"],
        "degraded": decision["degraded"],
        "version": decision["version"],
    }