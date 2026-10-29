"""巡检项配置代理 (启停巡检 SQL)。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 2 @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md
##
## ⚠️ 为什么这个功能对 Archery 这条路是有效的 (实测, 不是猜):
##   RaccoonX 的 `modules/inspection/engine.py:758` 取巡检 SQL 的条件是
##       WHERE ch.template_id = ? AND q.enabled = 1
##   → 巡检执行的 SQL 来自 `inspection_query` 表, 且**只跑 enabled=1 的**。
##   API 模式 (`run.py::run_mysql()` → `MySQLInspector` → `collect_data()`)
##   走的是同一套基类逻辑 → 改 `enabled` 一样生效。
##
## 端点 (实测可用):
##   GET /api/inspection/templates                    → 模板列表 (带 chapter_count/query_count)
##   GET /api/inspection/templates/<tid>/chapters     → 章节列表
##   GET /api/inspection/chapters/<cid>/queries       → 该章节下的巡检项
##   PUT /api/inspection/queries/<qid>                → 改巡检项 (**需要管理员会话**)
##
## ⚠️ 写操作需要 RaccoonX admin 会话 (实测: 无 session → 403)。
##    没配管理员凭据时, 本模块的写操作会抛 RaccoonXAdminError,
##    由 view 捕获后转成"只读模式"提示, **不崩页**。
"""

import logging

logger = logging.getLogger("default")


def list_templates(db_type="mysql", client=None):
    """巡检模板列表。"""
    from .raccoonx_client import RaccoonXClient

    cli = client or RaccoonXClient()
    data = cli._request("GET", "/api/inspection/templates")  # noqa: SLF001
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []

    db_type = (db_type or "").strip().lower()
    if db_type:
        items = [
            it for it in items
            if isinstance(it, dict) and str(it.get("db_type") or "").lower() == db_type
        ]
    items.sort(key=lambda it: int(it.get("id") or 0))
    return items


def list_chapters(template_id, client=None):
    """模板下的章节列表。"""
    from .raccoonx_client import RaccoonXClient

    cli = client or RaccoonXClient()
    data = cli._request(  # noqa: SLF001
        "GET", "/api/inspection/templates/%s/chapters" % int(template_id)
    )
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    items.sort(key=lambda it: int(it.get("chapter_number") or 0))
    return items


def list_queries(chapter_id, client=None):
    """章节下的巡检项列表。"""
    from .raccoonx_client import RaccoonXClient

    cli = client or RaccoonXClient()
    data = cli._request(  # noqa: SLF001
        "GET", "/api/inspection/chapters/%s/queries" % int(chapter_id)
    )
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    items.sort(key=lambda it: (int(it.get("sort_order") or 0), str(it.get("query_key") or "")))
    return items


def set_query_enabled(query_id, enabled, client=None):
    """启停一个巡检项。

    Args:
        query_id: 巡检项 id
        enabled: True/False

    Returns:
        dict —— RaccoonX 的响应 {"success": bool, "message": str}

    Raises:
        RaccoonXAdminError —— 没有管理员凭据 / 被拒绝。
    """
    from .rx_admin import admin_request

    # PUT 走管理员会话 (实测: 普通 API Key 不行)
    return admin_request(
        "PUT",
        "/api/inspection/queries/%s" % int(query_id),
        json_body={"enabled": 1 if enabled else 0},
    )


def build_query_tree(db_type="mysql", client=None):
    """一次拿全: 模板 → 章节 → 巡检项 (树形)。

    Returns:
        list[dict] —— [{"id", "name", "chapters": [{"id", "name", "queries": [...]}]}]
    """
    templates = list_templates(db_type, client=client)
    tree = []
    for tpl in templates:
        chapters = list_chapters(tpl.get("id"), client=client)
        node = {
            "id": tpl.get("id"),
            "name": tpl.get("template_name") or tpl.get("template_name_zh"),
            "version": tpl.get("version"),
            "is_default": tpl.get("is_default"),
            "query_count": tpl.get("query_count"),
            "chapters": [],
        }
        for chap in chapters:
            queries = list_queries(chap.get("id"), client=client)
            node["chapters"].append({
                "id": chap.get("id"),
                "number": chap.get("chapter_number"),
                "name": chap.get("chapter_title_zh") or chap.get("chapter_title_en"),
                "enabled": chap.get("enabled"),
                "queries": [{
                    "id": q.get("id"),
                    "key": q.get("query_key"),
                    "desc": q.get("query_description_zh") or q.get("query_description_en"),
                    "sql": q.get("query_sql"),
                    "enabled": bool(q.get("enabled")),
                } for q in queries],
            })
        tree.append(node)
    return tree
