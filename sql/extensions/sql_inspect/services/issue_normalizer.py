"""RaccoonX issue 归一化 —— col1..col5 + fix_sql → Archery finding。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md
##           §「Phase 1 路线修订（路 2）」§C.2 / §D
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md §4

## ⚠️ 实测真值 (v2 原设计假设**全错**, 这里按实测重写)
| 字段 | 实测来源 | 说明 |
|---|---|---|
| title        | col1 | 项名 |
| level        | col2 | 等级, **中英文混用** |
| description  | col3 | 描述 (不是 col2! 上游 report_detail 把语义搞反了) |
| suggested_sql| fix_sql | 修复建议 |
| extra        | col4 (建议) + col5 (负责人) | 附加信息 |
| category     | **RaccoonX 不给** | Archery 侧自归类 |

## ⚠️ col2 的档位中英文混用
基线类用英文 (HIGH / LOW), 规则类用中文 (高风险 / 中风险) → **两套都要映射**。
"""

import re


# ===========================================================================
# 级别归一
# ===========================================================================

## 四档。key 全部小写, 匹配时统一 casefold。
LEVEL_MAP = {
    # 高
    "高风险": "high", "high": "high", "严重": "high", "critical": "high",
    "error": "high", "fatal": "high", "高": "high",
    # 中
    "中风险": "medium", "medium": "medium", "warn": "medium",
    "warning": "medium", "middle": "medium", "中": "medium",
    # 低
    "低风险": "low", "low": "low", "notice": "low", "低": "low",
    # 提示
    "建议": "info", "info": "info", "informational": "info", "提示": "info",
}

## 级别显示顺序 (详情页分组用)
LEVEL_ORDER = ("high", "medium", "low", "info")

LEVEL_LABELS = {
    "high": "高风险", "medium": "中风险", "low": "低风险", "info": "提示",
}


def normalize_level(raw):
    """col2 归一化成 high / medium / low / info。

    取不到时返回 "low" (保守: 不因为等级缺失就把它算成高风险)。
    """
    if raw is None:
        return "low"
    text = str(raw).strip()
    if not text:
        return "low"
    # 先精确匹配, 再做包含匹配 (上游可能带 "高风险 (High)" 这类前后缀)
    if text.casefold() in LEVEL_MAP:
        return LEVEL_MAP[text.casefold()]
    for key, value in LEVEL_MAP.items():
        if key in text.casefold():
            return value
    return "low"


# ===========================================================================
# 类别自归类 (RaccoonX 不给 category)
# ===========================================================================

## 关键词 → 类别。顺序即优先级 (先匹配到的赢)。
## ⚠️ 顺序有讲究:
##    redundant_index 必须排在 index 前面 ("冗余索引检查" 里也含"索引")
##    baseline 必须排在 config 前面   ("关键参数基线" 里也含"参数")
_CATEGORY_RULES = (
    ("redundant_index", ("冗余索引", "重复索引", "redundant")),
    ("index", ("索引", "index", "key 缺失", "缺少索引")),
    ("charset", ("字符集", "排序规则", "charset", "collation")),
    ("lock", ("锁等待", "锁", "lock")),
    ("transaction", ("长事务", "事务", "transaction")),
    ("slow_query", ("慢查询", "全表扫描", "slow", "scan")),
    ("table_space", ("表空间", "碎片", "table space", "tablespace")),
    ("baseline", ("基线", "baseline", "检查项")),
    ("config", ("参数", "配置", "config", "variable")),
    ("permission", ("权限", "permission", "privilege")),
)

CATEGORY_LABELS = {
    "index": "索引",
    "redundant_index": "冗余索引",
    "charset": "字符集",
    "lock": "锁等待",
    "transaction": "长事务",
    "slow_query": "慢查询",
    "table_space": "表空间",
    "config": "配置",
    "baseline": "基线检查",
    "permission": "权限",
    "other": "其他",
}


def classify_category(title="", description=""):
    """按标题/描述关键词自归类。

    Returns:
        str —— 类别 key (见 CATEGORY_LABELS); 匹配不到返回 "other"。
    """
    text = ("%s %s" % (title or "", description or "")).casefold()
    if not text.strip():
        return "other"
    for key, keywords in _CATEGORY_RULES:
        for kw in keywords:
            if kw.casefold() in text:
                return key
    return "other"


# ===========================================================================
# 受影响对象提取
# ===========================================================================

## 形如 db.table.column / db.table / table.column
_RE_OBJECT = re.compile(
    r"\b([A-Za-z_][\w$]*)\.([A-Za-z_][\w$]*)(?:\.([A-Za-z_][\w$]*))?\b"
)


def extract_affected_object(*texts):
    """从文本里提取受影响对象 (db.table.column 优先)。

    Returns:
        str —— 提取不到返回 ""。
    """
    for text in texts:
        if not text:
            continue
        for m in _RE_OBJECT.finditer(str(text)):
            parts = [p for p in m.groups() if p]
            if len(parts) >= 3:
                return ".".join(parts)
            if len(parts) == 2:
                # 两段式有歧义 (db.table 还是 table.column 都可能), 统一按 db.table
                return ".".join(parts)
    return ""


# ===========================================================================
# 敏感字段脱敏
# ===========================================================================

## 绝不能进 extra 的敏感 key (防止上游把凭据回吐)
SENSITIVE_KEYS = {
    "password", "passwd", "pwd", "secret", "token", "api_key", "apikey",
    "authorization", "pass",
}


def sanitize(obj):
    """递归剔除敏感 key。"""
    if isinstance(obj, dict):
        return {
            k: sanitize(v) for k, v in obj.items()
            if str(k).lower() not in SENSITIVE_KEYS
        }
    if isinstance(obj, list):
        return [sanitize(v) for v in obj]
    return obj


# ===========================================================================
# 主转换
# ===========================================================================

def normalize_issue(raw_item):
    """把一条 RaccoonX issue 转成 finding 字典。

    Args:
        raw_item: dict —— 含 col1..col5 + fix_sql (实测形态)。

    Returns:
        dict:
          level         str
          category      str
          title         str
          description   str
          suggested_sql str
          affected_object str
          affected_rows int | None
          extra         dict
    """
    if not isinstance(raw_item, dict):
        return {}

    col1 = str(raw_item.get("col1") or "").strip()
    col2 = str(raw_item.get("col2") or "").strip()
    col3 = str(raw_item.get("col3") or "").strip()
    col4 = str(raw_item.get("col4") or "").strip()
    col5 = str(raw_item.get("col5") or "").strip()
    fix_sql = str(raw_item.get("fix_sql") or "").strip()

    level = normalize_level(col2)
    title = col1[:256]
    description = col3
    category = classify_category(title, description)

    affected_object = extract_affected_object(description, title)

    extra = {"col4": col4, "col5": col5}
    # 保留原始字段 (脱敏), 便于排障与离线重解析
    extra["raw"] = sanitize(raw_item)

    affected_rows = _extract_rows(description)

    return {
        "level": level,
        "category": category,
        "title": title,
        "description": description,
        "suggested_sql": fix_sql,
        "affected_object": affected_object[:256],
        "affected_rows": affected_rows,
        "extra": extra,
    }


_RE_ROWS = re.compile(r"(\d[\d,]*)\s*(?:行|rows?)", re.I)


def _extract_rows(text):
    """从描述里抠一个"影响行数"出来。抠不到返回 None。"""
    if not text:
        return None
    m = _RE_ROWS.search(str(text))
    if not m:
        return None
    try:
        return int(m.group(1).replace(",", ""))
    except (TypeError, ValueError):
        return None


def count_by_level(findings):
    """按级别统计。返回 dict {"high":n, "medium":n, "low":n, "info":n}。"""
    counts = {k: 0 for k in LEVEL_ORDER}
    for item in findings or []:
        level = item.get("level") or "low"
        if level in counts:
            counts[level] += 1
    return counts
