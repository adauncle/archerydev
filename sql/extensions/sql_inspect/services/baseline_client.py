"""巡检基线配置代理。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 2 @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md
##
## 纯代理, Archery 侧**不建表** (决策 4):
##   数据真相在 RaccoonX 的 `inspection.db` → `inspection_baseline` 表。
##   读: GET  /api/inspection/baselines
##   写: PUT  /api/inspection/baselines/<id>
##
## ⚠️ 实测: 基线的写操作**不需要管理员会话** (`api_update_baseline` 没有 session 校验),
##    所以这里走普通 API 客户端即可, 不依赖 rx_admin。
##
## ⚠️ 只代理「改期望值」, 不代理增删:
##   `inspection_baseline` 有 `UNIQUE(db_type, param_name)`,
##   且预置了 267 条基线 —— 删了会让上游默认巡检缺项。
"""

import logging

logger = logging.getLogger("default")

# 允许改的字段 —— 白名单, 其余字段一律忽略 (防止前端乱传把 query_sql 改了)
MUTABLE_FIELDS = (
    "expected_value",
    "expected_value_min",
    "expected_value_max",
    "risk_level",
    "description_zh",
)


def list_baselines(db_type="mysql", client=None):
    """取某个数据库类型的基线清单。

    Args:
        db_type: mysql / pg / oracle ...
        client: 可选, 复用已有的 RaccoonXClient

    Returns:
        list[dict] —— 每条含 id / param_name / operator / expected_value /
                      expected_value_min / expected_value_max / risk_level /
                      description_zh / description_en / enabled / query_sql
    """
    from .raccoonx_client import RaccoonXClient

    cli = client or RaccoonXClient()
    data = cli._request("GET", "/api/inspection/baselines")  # noqa: SLF001
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        logger.warning("基线清单返回结构异常: %r", str(data)[:200])
        return []

    db_type = (db_type or "").strip().lower()
    if db_type:
        items = [
            it for it in items
            if isinstance(it, dict) and str(it.get("db_type") or "").lower() == db_type
        ]

    items.sort(key=lambda it: (
        str(it.get("risk_level") or ""),
        str(it.get("param_name") or ""),
    ))
    return items


def get_baseline(bid, client=None):
    """取单条基线。"""
    from .raccoonx_client import RaccoonXClient

    cli = client or RaccoonXClient()
    data = cli._request("GET", "/api/inspection/baselines/%s" % int(bid))  # noqa: SLF001
    if isinstance(data, dict):
        return data.get("data")
    return None


def update_baseline(bid, changes, client=None):
    """改基线的期望值。

    Args:
        bid: 基线 id
        changes: {"expected_value": "7", "risk_level": "MEDIUM", ...}
                只有 MUTABLE_FIELDS 里的字段会被采纳。

    Returns:
        dict —— RaccoonX 的原始响应 {"success": bool, "message": str}
    """
    from .raccoonx_client import RaccoonXClient

    payload = {}
    for key in MUTABLE_FIELDS:
        if key in changes:
            value = changes[key]
            if value is None:
                payload[key] = None
            elif isinstance(value, str):
                text = value.strip()
                payload[key] = text if text else None
            elif isinstance(value, (int, float)):
                payload[key] = value
            else:
                payload[key] = str(value)

    if not payload:
        return {"success": False, "message": "没有可修改的字段"}

    cli = client or RaccoonXClient()
    return cli._request(  # noqa: SLF001
        "PUT", "/api/inspection/baselines/%s" % int(bid), json_body=payload,
    )
