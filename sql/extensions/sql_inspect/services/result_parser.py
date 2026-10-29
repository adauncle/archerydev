"""RaccoonX 结果解析 —— 落库 finding + 统计 + 健康分。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.7
##           + §「Phase 1 路线修订（路 2）」§D
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md

⚠️ 路 2 的关键改动: **issue 从 /api/reports 的 auto_analyze 取, 不从 inspect 接口取**
(inspect 接口的 findings 恒空 —— 上游 key 错配)。
"""

import logging

from .issue_normalizer import count_by_level, normalize_issue, sanitize
from .health_score import compute_health_score

logger = logging.getLogger("default")


def parse_result(task, data, issues):
    """把 RaccoonX 返回解析成 finding + 统计, 落库。

    Args:
        task: InspectTask
        data:  RaccoonX inspect 接口的原始返回 (整存, 便于离线重解析)
        issues: 从 /api/reports 取到的 issue 列表 (auto_analyze 解析结果)

    幂等: 重解析时先清掉旧 finding, 避免重复。
    """
    from ..models import InspectFinding

    # 原始整存 (已脱敏) —— 契约升级时可离线重解析
    task.raw_result = sanitize(data if isinstance(data, dict) else {"data": data})

    normalized = []
    for item in issues or []:
        norm = normalize_issue(item)
        if not norm:
            continue
        normalized.append(norm)

    # 幂等: 重解析时先清掉旧 finding
    task.findings.all().delete()

    for norm in normalized:
        InspectFinding.objects.create(
            task=task,
            level=norm["level"],
            category=norm["category"],
            title=norm["title"],
            description=norm["description"],
            suggested_sql=norm["suggested_sql"],
            affected_object=norm["affected_object"],
            affected_rows=norm["affected_rows"],
            extra=norm["extra"],
        )

    counts = count_by_level(normalized)
    task.risk_high = counts["high"]
    task.risk_medium = counts["medium"]
    task.risk_low = counts["low"]
    task.risk_info = counts["info"]

    # 健康分: **自算**, 不用上游的 health_score / high / mid / low (实测不可信)
    task.health_score = compute_health_score(
        counts["high"], counts["medium"], counts["low"], counts["info"],
    )

    # ⚠️ 用 queryset.update 而不是 save(update_fields=...) ——
    #   行被并发删掉时 save 会抛 DatabaseError, 且 except 分支里的 save 会再抛一次
    #   → task 卡在 running 变僵尸。详见 tasks.py::_update_task 的说明。
    from ..models import InspectTask

    InspectTask.objects.filter(pk=task.pk).update(
        raw_result=task.raw_result,
        risk_high=task.risk_high,
        risk_medium=task.risk_medium,
        risk_low=task.risk_low,
        risk_info=task.risk_info,
        health_score=task.health_score,
    )
    return counts


def _metadata_db_name():
    """Archery 元库名 (用于跳过"给自己提建议"的噪声)。"""
    from django.conf import settings

    try:
        return (settings.DATABASES.get("default") or {}).get("NAME") or ""
    except Exception:  # noqa: BLE001
        return ""


def generate_index_advice(task):
    """Archery 侧自算索引建议 (路 2 核心), 落库。

    连目标实例查 performance_schema → 过滤假阳性 → 解析列 → 比对现有索引 → 生成 DDL。

    Returns:
        tuple[int, int] —— (建议条数, 跳过条数)
    """
    from ..models import InspectIndexAdvice
    from .credentials import connect_instance
    from .index_advisor import generate_index_advice as _generate

    conn = None
    try:
        conn = connect_instance(task.instance)
        advices, skips = _generate(conn)
    except Exception as exc:  # noqa: BLE001
        # 自算失败**不阻断**巡检结果落地 —— RaccoonX 的 issue 清单照常展示
        logger.warning("自算索引建议失败 task=%s: %s", task.id, exc)
        return 0, 0
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    # Archery 自己的元数据库 → 不提索引建议。
    # 理由: 巡检目标实例往往就是 Archery 元库所在实例, ORM 自己的查询
    #       (django_q_schedule / query_log ...) 会被算成"高扫描 SQL",
    #       给 DBA 提"给 Archery 元表建索引"的建议属于噪声, 会重演 8/19 的"不信"。
    meta_db = _metadata_db_name()
    if meta_db:
        kept = []
        for item in advices:
            if item.get("schema") == meta_db:
                skips.append({
                    "sql": (item.get("evidence_sql") or "")[:500],
                    "reason": "Archery 元数据库自身的表, 不提索引建议",
                    "schema": item.get("schema") or "",
                    "table": item.get("table") or "",
                })
            else:
                kept.append(item)
        advices = kept

    # 幂等: 重算时先清掉旧建议
    task.index_advices.all().delete()

    for item in advices:
        InspectIndexAdvice.objects.create(
            task=task,
            level=item.get("level") or "medium",
            affected_object=item.get("affected_object") or "",
            affected_table=item.get("table") or "",
            affected_column=item.get("affected_column") or "",
            affected_schema=item.get("schema") or "",
            suggested_sql=item.get("suggested_sql") or "",
            evidence_sql=item.get("evidence_sql") or "",
            rows_examined=item.get("rows_examined"),
            rows_sent=item.get("rows_sent"),
            filter_ratio=item.get("filter_ratio"),
            exec_count=item.get("exec_count"),
            existing_indexes=item.get("existing_indexes") or [],
            extra=item.get("extra") or {},
        )

    task.index_skips = skips
    from ..models import InspectTask

    InspectTask.objects.filter(pk=task.pk).update(index_skips=task.index_skips)

    return len(advices), len(skips)
