"""gh-ost 二次开发 — Django 视图。

## CUSTOM-MODIFIED: v0.4.5-alpha 加 rebuild 端点 @ 2026-08-06 @ mavis
关联设计: docs/designs/2026-08-05_gh-ost-product-design.html v0.4.5 §5

alpha 阶段暴露：
    - ``/gh_ost/precheck/<workflow_id>/`` POST  跑预检（仅 admin/staff 可见）
    - ``/gh_ost/enable/<workflow_id>/``  POST  启用 gh-ost + 写 task
    - ``/gh_ost/start/<workflow_id>/``   POST  启动（alpha: 标 running，不真起进程）
    - ``/gh_ost/cancel/<workflow_id>/``  POST  取消
    - ``/gh_ost/status/<workflow_id>/``  GET   进度查询（前端 polling）
    - ``/gh_ost/progress/<workflow_id>/`` GET  渲染进度面板（Django template + JS polling）

v0.4.5-alpha 新增（碎片回收）：
    - ``/gh_ost/rebuild/list/?instance_id=N`` GET   列 instance 下可重建表（DBA 选表用）
    - ``/gh_ost/rebuild/start/``             POST  触发 rebuild task（写 task + 启 gh-ost + poller）

## CUSTOM-MODIFIED: gh-ost 任务管理列表页 @ 2026-08-12 @ mavis
## 关联: docs/designs/2026-08-05_gh-ost-product-design.html v0.3.0 完整版 §"DBA admin 列表页"
## 业务: Django admin 后台有 ext_ddl_ghost_task, 但 DBA 不知道去 admin 后台翻。
##       这个独立页面挂在 Archery 主菜单"DBA 工具"下, 列表 + 状态统计 + 取消/重试/回滚 一站式。
## CUSTOM-MODIFIED: 任务列表页 perm 守卫 (view_ddlghosttask) @ 2026-08-12 @ mavis
## 关联: docs/changelogs/2026-08-12_gh-ost-task-list-permission.md
## 业务: 跟其他 SQL 页面一样可分给不同权限组, 由 DBA 在 admin 后台点"权限组"分配。
##       Django admin 自动给 DdlGhostTask 注册 4 个标准 perm (view/add/change/delete),
##       无需 migration, DBA 勾选即生效。
    - ``/gh_ost/admin_list/``  GET   任务管理列表 (需 ``ddl_gh_ost.view_ddlghosttask`` 权限)

设计参考：docs/designs/2026-08-05_gh-ost-product-design.html §6/§10
"""

import json
import logging
import re
from datetime import timedelta
from typing import List, Optional

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.clickjacking import xframe_options_exempt
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from sql.models import Instance, SqlWorkflow, SqlWorkflowContent

from .models import DdlGhostTask
from .services.db import _get_creds
from .services.poller import start_poller
from .services.precheck import run_all_prechecks
from .services.rebuild import start_rebuild_process
from .services.runner import start_ghost_process, stop_ghost_process

logger = logging.getLogger("default")


# ===========================================================================
# 工具：取工单 SQL 文本（走 OneToOne）
# ===========================================================================
def _workflow_sql_text(workflow: SqlWorkflow) -> str:
    """取工单的 SQL 文本。SqlWorkflowContent 走 OneToOne 反向默认名 ``sqlworkflowcontent``。

    ## CUSTOM-MODIFIED: v0 智能模式优先用 workflow.sql_content 属性 @ 2026-09-17 @ mavis
    ## 业务: 演练脚本 (MagicMock) 走真实 ORM 会报错; 业务方/外部调用方可能直接传 SQL
    ##      优先读属性 → fallback ORM 查询 → fallback 空串
    ## 拍板: 9/16 21:42 阿达叔叔 同意 5A
    """
    sql = getattr(workflow, "sql_content", None)
    if sql:
        return sql
    try:
        return SqlWorkflowContent.objects.get(workflow=workflow).sql_content or ""
    except SqlWorkflowContent.DoesNotExist:
        return ""


# ===========================================================================
# 工具：解析 SQL 提取首条 ALTER + 表名
# ===========================================================================
_FIRST_ALTER_RE = re.compile(
    r"^\s*ALTER\s+TABLE\s+`?(?P<schema>[^`\s.()]+(?:\.`?[^`\s.()]+`?)?`?\.)?`?"
    r"(?P<table>[^`\s(]+)`?",
    re.IGNORECASE | re.DOTALL,
)
# DBA-bug-10: CREATE INDEX 走单独 regex (跳过 idx_name + USING, 抓 ON 后面 table)
_FIRST_CREATE_INDEX_RE = re.compile(
    r"^\s*CREATE\s+(?:UNIQUE\s+|FULLTEXT\s+|SPATIAL\s+)?INDEX\s+`?[^`\s]+`?\s+"
    r"(?:USING\s+\w+\s+)?ON\s+"
    r"`?(?P<schema>[^`\s.()]+(?:\.`?[^`\s.()]+`?)?`?\.)?`?"
    r"(?P<table>[^`\s(]+)`?",
    re.IGNORECASE | re.DOTALL,
)


def _parse_first_alter(sql_content: str) -> Optional[dict]:
    """提取 SQL 文本里的第一条 ALTER TABLE / CREATE INDEX（MySQL 等价 ALTER ADD INDEX）, 兼容 ``db.table`` 写法。

    返回 {"db": "db1", "table": "t1", "full": "ALTER TABLE ..."}，解析失败返回 None。

    ## CUSTOM-MODIFIED: DBA-bug-9 deprecated, 保留兼容老代码 @ 2026-09-16 @ mavis
    ## 新逻辑用 _parse_all_statements 扫所有 statement
    ## 关联: docs/changelogs/2026-09-16_dba-bug-9-ghost-multi-statement.md
    ## CUSTOM-MODIFIED: 9/17 DBA-bug-10 加 CREATE INDEX 识别 @ 2026-09-17 @ mavis
    ## 关联: docs/changelogs/2026-09-17_dba-bug-10-create-index-bypass-alter-check.md
    """
    all_stmts = _parse_all_statements(sql_content)
    for s in all_stmts:
        if s["stmt_type"] == "ALTER":
            return {"db": s["db"], "table": s["table"], "full": s["full"]}
    return None


## CUSTOM-MODIFIED: DBA-bug-9 加 _parse_all_statements @ 2026-09-16 @ mavis
## 关联: docs/changelogs/2026-09-16_dba-bug-9-ghost-multi-statement.md
## 根因 (9/16 wf#4841): 旧 _parse_first_alter 只解第一条 ALTER, 后续语句丢失
## 改法: 扫所有 statement, 返回 list[dict], 每条带 stmt_type + db + table + full
## CUSTOM-MODIFIED: 9/17 DBA-bug-10 CREATE INDEX 归 ALTER 类 (db/table 也解) @ 2026-09-17 @ mavis
## 关联: docs/changelogs/2026-09-17_dba-bug-10-create-index-bypass-alter-check.md
def _parse_all_statements(sql_content: str) -> List[dict]:
    """提取 SQL 文本里的所有 statement。

    Returns:
        list of dict:
            {
                "stmt_type": "ALTER"|"CREATE"|"INSERT"|"UPDATE"|"DELETE"|"USE"|"OTHER",
                "db": str|None,
                "table": str|None,
                "full": str,
            }
        空 SQL 返回 []

    CREATE INDEX 走 _FIRST_ALTER_RE (兼容 CREATE UNIQUE/FULLTEXT/SPATIAL INDEX),
    归 stmt_type=ALTER, db/table 都解出来.
    """
    if not sql_content:
        return []

    statements: List[dict] = []
    # 按分号切, 取非空
    raw_stmts = [s.strip() for s in sql_content.split(";") if s.strip()]
    for raw in raw_stmts:
        # 去掉前导注释 + 空行
        lines = []
        for line in raw.splitlines():
            stripped = line.strip()
            ## CUSTOM-MODIFIED: DBA-bug-11 加 ## 注释跳过 (业务方习惯) @ 2026-09-21 @ mavis
            ## 关联: docs/changelogs/2026-09-21_dba-bug-11-precheck-hash-comment.md
            ## 根因 (9/21 wf#4871): 业务方用 Python 风格 ## 注释, 老代码只识别 MySQL -- 注释,
            ##       cleaned 开头是 ## 不匹配 ALTER regex → precheck 返 400 "未找到 ALTER TABLE 语句"
            ## 修法: startswith("--") OR startswith("##") 都跳过
            if stripped.startswith("--") or stripped.startswith("##") or not stripped:
                continue
            lines.append(line)
        cleaned = "\n".join(lines).strip()
        if not cleaned:
            continue

        # 先试 ALTER / CREATE INDEX (复用现有 regex, 9/17 DBA-bug-10 加 CREATE INDEX)
        m = _FIRST_ALTER_RE.match(cleaned)
        if m:
            schema = (m.group("schema") or "").rstrip(".").strip("`")
            table = (m.group("table") or "").strip("`")
            statements.append({
                "stmt_type": "ALTER",
                "db": schema or None,
                "table": table,
                "full": cleaned,
            })
            continue

        # DBA-bug-10: CREATE INDEX 走单独 regex, 归 ALTER 类 (等价 ALTER TABLE ADD INDEX)
        m = _FIRST_CREATE_INDEX_RE.match(cleaned)
        if m:
            schema = (m.group("schema") or "").rstrip(".").strip("`")
            table = (m.group("table") or "").strip("`")
            statements.append({
                "stmt_type": "ALTER",
                "db": schema or None,
                "table": table,
                "full": cleaned,
            })
            continue

        # 取首 token 识别 DDL 类型
        first_word = cleaned.split()[0].upper().rstrip(";") if cleaned.split() else ""
        stmt_type = first_word if first_word in (
            "CREATE", "INSERT", "UPDATE", "DELETE", "USE",
        ) else "OTHER"
        statements.append({
            "stmt_type": stmt_type,
            "db": None,
            "table": None,
            "full": cleaned,
        })
    return statements


# ===========================================================================
# 视图：预检
# ===========================================================================
## CUSTOM-MODIFIED: DBA-bug-9.5 加 check_non_alter 端点 @ 2026-09-16 @ mavis
## 关联: docs/changelogs/2026-09-16_dba-bug-9-ghost-multi-statement.md
## 业务: 业务方在 SQL 提交页点 "SQL 检测" 时调用, 扫描 SQL 含非 ALTER 时,
##       前端显示"gh-ost 模式不支持, 请拆分独立工单" 警告
## 取数: POST sql_content (工单 SQL 文本)
@login_required
@require_POST
def check_non_alter(request: HttpRequest) -> JsonResponse:
    """扫 SQL 内容, 返回是否含非 ALTER (CREATE/INSERT/UPDATE/DELETE) + 数量 + 前 3 条示例。
    """
    sql_content = (request.POST.get("sql_content") or "").strip()
    if not sql_content:
        return JsonResponse({
            "ok": False,
            "error": "sql_content 为空",
            "has_non_alter": False,
            "non_alter_count": 0,
        }, status=400)

    parsed = _parse_all_statements(sql_content)
    non_alter_stmts = [s for s in parsed if s["stmt_type"] not in ("ALTER", "USE", "OTHER")]
    has_non_alter = len(non_alter_stmts) > 0

    # 类型统计 (CREATE 几条 / INSERT 几条 / UPDATE 几条 / DELETE 几条)
    from collections import Counter
    type_counts = Counter(s["stmt_type"] for s in non_alter_stmts)

    # ALTER 数量
    alter_count = sum(1 for s in parsed if s["stmt_type"] == "ALTER")
    use_count = sum(1 for s in parsed if s["stmt_type"] == "USE")

    ## CUSTOM-MODIFIED: 加 pure_non_alter / is_pure_alter / disable_gh_ost 字段 @ 2026-10-08 @ mavis
    ## 关联: docs/changelogs/2026-10-08-dba-bug-pure-non-alter-block-gh-ost.md
    ## 业务: 10/8 马克群截图 110 prod CREATE TABLE 工单, "启用 gh-ost" checkbox 仍可点
    ##       后端 _enable_ghost_for_workflow 会拒 (9/16 DBA-bug-9 已写), 但前端没说不能点
    ##       业务方点了, 后端才报错, UX 误导
    ## 修法: 加 3 字段让前端直接 disable checkbox + 警告
    ##   - is_pure_alter: alter_count>0 + non_alter_count==0 (gh-ost 可启用)
    ##   - pure_non_alter: alter_count==0 + non_alter_count>0 (gh-ost 必拒, 整个工单不能 gh-ost)
    ##   - mixed: alter_count>0 + non_alter_count>0 (v1 已禁, 防御也禁)
    ##   - disable_gh_ost: pure_non_alter || mixed (前端用它 disable checkbox)
    is_pure_alter = alter_count > 0 and len(non_alter_stmts) == 0
    pure_non_alter = alter_count == 0 and len(non_alter_stmts) > 0
    is_mixed = alter_count > 0 and len(non_alter_stmts) > 0
    disable_gh_ost = pure_non_alter or is_mixed
    if pure_non_alter:
        block_reason = "pure_non_alter"
    elif is_mixed:
        block_reason = "mixed"
    else:
        block_reason = ""

    return JsonResponse({
        "ok": True,
        "has_non_alter": has_non_alter,
        "non_alter_count": len(non_alter_stmts),
        "alter_count": alter_count,
        "use_count": use_count,
        "type_counts": dict(type_counts),
        "is_pure_alter": is_pure_alter,
        "pure_non_alter": pure_non_alter,
        "is_mixed": is_mixed,
        "disable_gh_ost": disable_gh_ost,
        "block_reason": block_reason,
        # 前 3 条非 ALTER 示例 (用于前端展示)
        "examples": [
            {"stmt_type": s["stmt_type"], "full": s["full"][:200]}
            for s in non_alter_stmts[:3]
        ],
        # 建议文案
        "advice": (
            "本工单不含 ALTER TABLE 语句 (只有 CREATE/INSERT/UPDATE/DELETE), gh-ost 模式不支持, "
            "请把工单改成 ALTER TABLE (或拆分成 ALTER + CREATE 独立工单)"
        ) if pure_non_alter else (
            "本工单含混合 DDL (ALTER + CREATE/INSERT/UPDATE/DELETE), gh-ost 模式不支持, "
            "请拆分: CREATE / INSERT / UPDATE / DELETE 单独提交工单"
        ) if is_mixed else (
            "全部是 ALTER + USE, gh-ost 模式可以启用"
        ),
    })


@login_required
@require_POST
def precheck(request: HttpRequest, workflow_id: int) -> JsonResponse:
    """跑预检 5 道关，返回 JSON 报告。**不写 task**（仅展示）。"""
    workflow = get_object_or_404(SqlWorkflow, pk=workflow_id)
    parsed = _parse_first_alter(_workflow_sql_text(workflow))
    if not parsed:
        return JsonResponse({
            "ok": False,
            "passed": False,
            "summary": "未找到 ALTER TABLE 语句",
            "checks": [],
        }, status=400)

    db_name = parsed["db"] or workflow.db_name
    table_name = parsed["table"]
    if not db_name or not table_name:
        return JsonResponse({
            "ok": False,
            "passed": False,
            "summary": "无法解析 db/table",
            "checks": [],
        }, status=400)

    instance = workflow.instance
    report = run_all_prechecks(
        workflow=workflow,
        instance=instance,
        db_name=db_name,
        table_name=table_name,
        alter_sql=parsed["full"],
    )
    return JsonResponse({
        "ok": True,
        "passed": report["passed"],
        "summary": report["summary"],
        "checks": report["checks"],
        "db": db_name,
        "table": table_name,
        "alter_sql": parsed["full"][:500],
        "table_size_bytes": report["table_size_bytes"],
    })


# ===========================================================================
# 视图：进度查询（前端 polling，3s 一次）
# ===========================================================================


# ===========================================================================
# 视图：启用 gh-ost + 写 task
# ===========================================================================
@login_required
@require_POST
def enable(request: HttpRequest, workflow_id: int) -> JsonResponse:
    """启用 gh-ost：预检通过后写 DdlGhostTask（alpha 不启进程）。"""
    workflow = get_object_or_404(SqlWorkflow, pk=workflow_id)
    result = _enable_ghost_for_workflow(workflow, created_by=request.user.username)
    status_code = 200 if result["ok"] else (
        400 if "error" in result else 422
    )
    return JsonResponse(result, status=status_code)


## CUSTOM-MODIFIED: v0.3.0-beta 提交页集成 —— 抽 helper 函数让 WorkflowSubmit.post 复用
## 核心逻辑：parse + precheck + 写 DdlGhostTask。返回 dict 给上层自行序列化。
## @ 2026-08-10 @ mavis
## CUSTOM-MODIFIED: DBA-bug-9 改成扫所有 statement, 每个 ALTER 一个 task @ 2026-09-16 @ mavis
## 关联: docs/changelogs/2026-09-16_dba-bug-9-ghost-multi-statement.md
## 根因 (9/16 wf#4841): 旧版只解第一条 ALTER, 后续语句全部丢失 (CREATE TABLE 等)
## 改法:
##   1. _parse_all_statements 扫所有 statement
##   2. 含非 ALTER (CREATE/INSERT/UPDATE/DELETE) → 拒绝启用, 让业务方拆单
##   3. 多个 ALTER → 每个 ALTER 一个 task (statement_index=0..N-1)
##   4. 返回 tasks 列表 (旧 task_id 字段保留兼容, 取第一个 task)
def _enable_ghost_for_workflow(workflow: SqlWorkflow, created_by: str) -> dict:
    """对工单启用 gh-ost：parse + precheck + 写 DdlGhostTask。

    Returns:
        {"ok": True,  "passed": True,  "summary": ..., "tasks": [...], "task_id": ..., "status": "queued"}
        {"ok": False, "passed": False, "summary": ..., "tasks": [...], "task_id": ...} (precheck 未过)
        {"ok": False, "error": "工单 SQL 为空"}
        {"ok": False, "error": "gh-ost 模式仅支持 ALTER TABLE, 工单含非 ALTER 语句 (CREATE/INSERT/UPDATE/DELETE); 请拆分工单"}
        {"ok": False, "error": "未找到 ALTER TABLE 语句"}
        {"ok": False, "error": "task 已在执行中（status=...），不能重复启用"}
    """
    parsed_all = _parse_all_statements(_workflow_sql_text(workflow))
    if not parsed_all:
        return {"ok": False, "error": "工单 SQL 为空"}

    # DBA-bug-9: 非 ALTER 检查 (CREATE/INSERT/UPDATE/DELETE/OTHER 触发 reject)
    ## USE db 是切换 schema, 不算非 ALTER (跟 precheck.check_alter_sql 一致)
    non_alter = [s for s in parsed_all if s["stmt_type"] not in ("ALTER", "USE")]
    if non_alter:
        names = ", ".join(
            f"{i+1}:{s['stmt_type']}" for i, s in enumerate(non_alter[:3])
        )
        more = "..." if len(non_alter) > 3 else ""
        return {
            "ok": False,
            "error": (
                f"gh-ost 模式仅支持 ALTER TABLE, 工单含 {len(non_alter)} 条非 ALTER 语句 "
                f"({names}{more});请拆分: CREATE / INSERT / UPDATE / DELETE 单独提交工单"
            ),
        }

    # 至少要有一条 ALTER (理论上 non_alter=[] + parsed_all=[] 已经被上面覆盖)
    if not parsed_all:
        return {"ok": False, "error": "未找到 ALTER TABLE 语句"}

    # 已经存在 active task?
    existing_qs = DdlGhostTask.objects.filter(
        workflow=workflow, task_type="ghost",
    )
    active_existing = [
        t for t in existing_qs
        if t.status in ("running", "cut_over", "queued")
    ]
    if active_existing:
        return {
            "ok": False,
            "error": (
                f"工单已有 {len(active_existing)} 个 task 在执行中 (status="
                f"{active_existing[0].status}), 不能重复启用"
            ),
        }

    # 循环创建 task (每个 ALTER 一个)
    instance = workflow.instance
    created_tasks: List[DdlGhostTask] = []
    small_alters: List[Dict] = []  # CUSTOM v0: smart 模式下小表原生 ALTER 列表
    all_passed = True
    failed_summaries: List[str] = []

    ## CUSTOM-MODIFIED: v0 gh-ost 智能模式按 gh_ost_mode 分流 @ 2026-09-17 @ mavis
    ## 关联: docs/changelogs/2026-09-16_v0-gh-ost-smart-mode.md
    ## 拍板: 9/16 21:42 阿达叔叔 同意 5A
    ## 业务: smart 模式按表大小自动分流; all_ghost 强制全 gh-ost; all_native 强制全原生
    gh_ost_mode = getattr(workflow, "gh_ost_mode", "smart") or "smart"

    ## CUSTOM-MODIFIED: DBA-bug-48 分流改走统一风险评估服务 @ 2026-10-21 @ mavis
    ## 关联: docs/changelogs/2026-10-21_dba-bug-48-risk-tiered-threshold.md
    ## 业务: 老逻辑对**所有** ALTER 用同一组阈值 (10万行/100MB), 但不同操作的原生风险
    ##       差 3 个数量级 —— MODIFY (COPY 锁写) 和 ADD COLUMN (INSTANT 秒级) 用同一阈值。
    ## 拍板 (2026-10-21 19:14 阿达叔叔):
    ##   1. COPY 类   字节 >= 30MB -> gh-ost
    ##   2. INPLACE 类 字节 >= 50MB -> gh-ost
    ##   3. 查不到表信息/版本 -> **一律 gh-ost** (保守)
    ## 拍板 (2026-10-21 18:51 DBA-bug-47): 8.0.12+ 纯 ADD COLUMN -> INSTANT 秒级原生,
    ##       无视表大小; AFTER/FIRST 一律不走原生 (8.0.12-8.0.28 会静默降级 INPLACE 重写全表)。
    ## CUSTOM-MODIFIED: 2026-11-30 修正注释漂移 @ mavis
    ## 关联: docs/changelogs/2026-11-30_ddl-instant-shape-gate-multicolumn.md
    ## 业务: 原注释说 "table_risk.evaluate_ddl_risk 已完整包含 DBA-bug-47 的三重门",
    ##       实际当时**门 3 (表条件门) 根本没接上** —— 只有版本门 + 形态门,
    ##       can_use_instant_add_column 全项目零调用 (注释 != 实现)。
    ##       分区表 / 压缩表 / 带全文索引的表因此被判 INSTANT 走原生, MySQL 实际
    ##       不支持 -> 静默降级 INPLACE 重写全表。
    ## 现状: 门 3 已在 table_risk.evaluate_ddl_risk 的 INSTANT 分支接上
    ##       (check_table_conditions_cached), 门 3 不过 -> 降级 INPLACE 继续按
    ##       50MB 阈值判定, 该走 gh-ost 的仍然走。这里**不单独跑**
    ##       can_use_instant_add_column, 避免两套逻辑漂移。
    from sql.extensions.ddl_gh_ost.services.table_risk import (
        copy_threshold_mb,
        inplace_threshold_mb,
    )

    for idx, stmt in enumerate(parsed_all):
        db_name = stmt["db"] or workflow.db_name
        table_name = stmt["table"]
        if not db_name or not table_name:
            return {
                "ok": False,
                "error": f"第 {idx + 1} 条 ALTER 无法解析 db/table: {stmt['full'][:100]}",
            }

        risk_decision = None
        if gh_ost_mode == "smart":
            try:
                from sql.extensions.ddl_gh_ost.services.table_risk import (
                    evaluate_ddl_risk,
                )
                risk_decision = evaluate_ddl_risk(
                    instance=instance, db_name=db_name, table_name=table_name,
                    alter_sql=stmt["full"],
                )
                logger.info(
                    "DBA-bug-48 risk eval: %s.%s stmt#%s risk=%s use_ghost=%s reason=%s",
                    db_name, table_name, idx,
                    risk_decision["risk_level"], risk_decision["use_ghost"],
                    risk_decision["reason"],
                )
            except Exception:  # noqa: BLE001
                logger.warning(
                    "DBA-bug-48 risk eval 异常 %s.%s, 按保守走 gh-ost",
                    db_name, table_name, exc_info=True,
                )
                risk_decision = {
                    "use_ghost": True, "risk_level": "unknown",
                    "reason": "预判异常，走 gh-ost（保守）",
                    "degraded": True, "table": table_name,
                    "threshold_mb": 0, "threshold_source": "",
                    "size_mb": None, "rows": None, "version": None,
                }

        ## CUSTOM-MODIFIED: DBA-bug-48 @ 2026-10-21 分流决策改走风险分档
        route_native = (
            gh_ost_mode == "all_native"
            or (gh_ost_mode == "smart" and not risk_decision["use_ghost"])
        )
        if route_native:
            # 全原生 / 风险评估判定可原生 -> 加入 small_alters, 不创建 gh-ost task
            item = {
                "statement_index": idx,
                "db": db_name,
                "table": table_name,
                "alter": stmt["full"],
                "status": "pending",  # status: pending -> running -> success/failed
            }
            ## CUSTOM-MODIFIED: DBA-bug-48 记录分流依据, 供工单页展示 + 审计
            if gh_ost_mode == "all_native":
                item["route_reason"] = "all_native"
                item["route_detail"] = "用户指定全原生模式"
            else:
                item["route_reason"] = risk_decision["risk_level"]
                item["route_detail"] = risk_decision["reason"]
                item["risk_report"] = risk_decision
            small_alters.append(item)
            continue

        # 风险评估判定走 gh-ost (大表 / INPLACE-COPY 超阈值 / all_ghost) → 创建 gh-ost task
        report = run_all_prechecks(
            workflow=workflow,
            instance=instance,
            db_name=db_name,
            table_name=table_name,
            alter_sql=stmt["full"],
        )
        task = _upsert_task(
            workflow, stmt, db_name, table_name,
            passed=report["passed"], report=report, created_by=created_by,
            statement_index=idx, statement_type="ALTER",
        )
        created_tasks.append(task)
        if not report["passed"]:
            all_passed = False
            failed_summaries.append(
                f"#{idx + 1} {db_name}.{table_name}: {report['summary']}"
            )

    ## CUSTOM v0: 串行依赖链设置 (depends_on)
    ## 大表 task 按 statement_index 链式依赖, 前一个 success 才能启下一个
    if created_tasks:
        # 按 statement_index 排序后链式依赖
        created_tasks_sorted = sorted(created_tasks, key=lambda t: t.statement_index)
        prev_task = None
        for task in created_tasks_sorted:
            if prev_task is not None:
                task.depends_on = prev_task
                task.save(update_fields=["depends_on"])
            prev_task = task

    ## CUSTOM v0: 把 small_alters 存到 wf.native_alter_results (启动时再跑)
    ## CUSTOM-MODIFIED: 2026-11-30 没有 ghost task 时不写 @ mavis
    ## 关联: docs/changelogs/2026-11-30_ddl-ghost-precheck-failed-deadlock.md
    ## 业务: native_alter_results 只被 gh-ost 的 start 端点消费
    ##       (_trigger_native_alters 在 start 里调用)。没有 ghost task 就没有 start,
    ##       写进去的记录**永远 pending** —— 页面却照常渲染「小表原生 ALTER 执行结果
    ##       N 条待执行」+「已加入小表原生 ALTER 队列 · 提交后会自动跑」绿条,
    ##       承诺了不会发生的事 (真实执行路径是工单页「立即执行」按钮)。
    ## 修法: 只有确实建了 ghost task 才写 native 队列。
    if small_alters and created_tasks:
        workflow.native_alter_results = small_alters
        workflow.save(update_fields=["native_alter_results"])

    # 汇总
    big_count = len(created_tasks)
    small_count = len(small_alters)
    total_count = big_count + small_count
    if all_passed:
        if gh_ost_mode == "all_native":
            summary = (
                f"全部 {total_count} 条 ALTER 走原生 (含 {big_count} 大表也走原生)"
            )
        elif gh_ost_mode == "all_ghost":
            summary = (
                f"全部 {total_count} 条 ALTER 走 gh-ost (含 {small_count} 条小表也走 gh-ost)"
            )
        else:  # smart
            ## CUSTOM-MODIFIED: DBA-bug-48 汇总按风险等级分档 @ 2026-10-21 @ mavis
            ## 关联: docs/changelogs/2026-10-21_dba-bug-48-risk-tiered-threshold.md
            _by_reason = {}
            for _i in small_alters:
                _k = _i.get("route_reason", "small_table")
                _by_reason[_k] = _by_reason.get(_k, 0) + 1
            _parts = []
            if _by_reason.get("instant"):
                _parts.append(f"{_by_reason['instant']} 条 INSTANT 快速加列 (8.0.12+ 秒级原生)")
            if _by_reason.get("inplace"):
                _parts.append(f"{_by_reason['inplace']} 条 INPLACE 小表原生 (<{inplace_threshold_mb()}MB)")
            if _by_reason.get("copy"):
                _parts.append(f"{_by_reason['copy']} 条 COPY 小表原生 (<{copy_threshold_mb()}MB)")
            _other = sum(v for k, v in _by_reason.items()
                         if k not in ("instant", "inplace", "copy"))
            if _other:
                _parts.append(f"{_other} 条其它原生")
            if not _parts:
                _parts.append(f"{small_count} 条原生")
            summary = (
                f"smart 风险分档: {big_count} 条走 gh-ost + "
                f"{' + '.join(_parts)} (共 {total_count} 条 ALTER)"
            )
    else:
        summary = (
            f"{len(created_tasks) - len(failed_summaries)}/{len(created_tasks)} 预检通过; "
            f"失败: {'; '.join(failed_summaries)}"
        )

    return {
        "ok": all_passed,
        "passed": all_passed,
        "summary": summary,
        "gh_ost_mode": gh_ost_mode,  # 拍板
        "tasks": [
            {
                "id": t.id,
                "index": t.statement_index,
                "table": f"{t.db_name}.{t.table_name}",
                "passed": t.precheck_passed,
                "status": t.status,
                "depends_on": t.depends_on_id,
            }
            for t in created_tasks
        ],
        # CUSTOM v0: small_alters 列表 (smart / all_native 模式)
        "small_alters": small_alters,
        # 兼容旧字段 (取第一个 task)
        "task_id": created_tasks[0].id if created_tasks else None,
        "status": created_tasks[0].status if created_tasks else None,
    }


## CUSTOM-MODIFIED: v0 gh-ost 智能模式小表原生 ALTER 触发器 @ 2026-09-17 @ mavis
## 关联: docs/changelogs/2026-09-16_v0-gh-ost-smart-mode.md
## 拍板: 9/16 21:42 阿达叔叔 同意 5A 拍板 #2 (小表走原生 mysql.execute())
## 业务: 业务方点 "启动 gh-ost" 后, 同步触发 wf.native_alter_results 里的小表 ALTER
##       串行执行 (不并发, 因为每条 ALTER 会 lock 几秒), 用直连数据库 ALTER
##       每条完成后更新对应 item 的 status / started_at / finished_at / errormessage
def _trigger_native_alters(workflow):
    """smart / all_native 模式下, 串行执行 wf.native_alter_results 里的小表 ALTER

    注意:
    - 串行, 一次只跑一条 (避免并发 lock 风险)
    - 直连数据库 ALTER (走 mysql.execute, 不走 GoInception)
    - 失败立即停止后续 (fail-fast)
    - 完成后保存 wf.native_alter_results
    """
    ## CUSTOM-MODIFIED: DBA-bug-12 删除死 import MySQLEngine @ 2026-09-22 @ mavis
    ## 关联: docs/changelogs/2026-09-22_dba-bug-12-start-dead-import.md
    ## 根因 (9/21 wf#4872): views.py:538 引用 `from sql.engines.mysql import MySQLEngine`
    ##       但 sql/engines/mysql.py 实际 class 是 `MysqlEngine` (小写 ysql) → ImportError
    ##       而且 MySQLEngine 在函数体内根本没用 (函数用 get_engine(instance=instance))
    ## 业务: 9/21 19:12 wf#4872 启动 gh-ost 报 500 Internal Server Error
    ##       POST /gh_ost/start/4872/ → ImportError
    ## 修法: 删除死 import (9/22 08:56 阿达叔叔拍板方案 A)
    from sql.engines import get_engine

    native_results = workflow.native_alter_results or []
    if not native_results:
        return

    # 已经在跑的不重复
    pending = [item for item in native_results if item.get("status") == "pending"]
    if not pending:
        logger.info("v0 gh-ost: no pending native alters for wf=%s", workflow.id)
        return

    logger.info(
        "v0 gh-ost: triggering %s native alters for wf=%s",
        len(pending), workflow.id,
    )

    instance = workflow.instance
    engine = get_engine(instance=instance)

    for item in native_results:
        if item.get("status") != "pending":
            continue  # 跳过已跑过的

        item["status"] = "running"
        item["started_at"] = timezone.now().isoformat()

        try:
            # 用 mysql 原生 execute 直连 ALTER (不走 GoInception)
            # engine.execute() 返回 ResultSet; ALTER 成功时 result.error 为空
            ## CUSTOM-MODIFIED: DBA-bug-47 INSTANT 路线追加 ALGORITHM=INSTANT @ 2026-10-21
            ## 关联: docs/changelogs/2026-10-21_dba-bug-47-instant-add-column-native.md
            ## 业务: MySQL 默认"尽量"选 INSTANT, 但不满足条件时会**静默降级**为 INPLACE/COPY
            ##       并继续执行 —— 看到的是"成功", 实际锁表几小时。
            ##       显式追加后不满足条件会**立刻报错 1845/1846**, 把风险暴露在执行当场,
            ##       而不是等业务报警。这是对预判的兜底, 不是替代。
            _alter_sql = item["alter"]
            if item.get("route_reason") == "instant":
                from sql.extensions.ddl_gh_ost.services.instant_add_column import (
                    build_instant_alter_sql,
                )
                _alter_sql = build_instant_alter_sql(_alter_sql)
                logger.info(
                    "DBA-bug-47 强制 INSTANT: wf=%s table=%s sql=%s",
                    workflow.id, item.get("table"), _alter_sql,
                )
            result = engine.execute(
                db_name=item["db"],
                sql=_alter_sql,
                close_conn=True,
            )
            if getattr(result, "error", None):
                item["status"] = "failed"
                item["errormessage"] = str(result.error)[:500]
            else:
                item["status"] = "success"
                item["errormessage"] = ""
        except Exception as exc:  # noqa: BLE001
            logger.exception("v0 gh-ost native alter failed: wf=%s table=%s",
                             workflow.id, item.get("table"))
            item["status"] = "failed"
            item["errormessage"] = str(exc)[:500]
            # fail-fast: 标记后续未跑的为 skipped
            for skip_item in native_results:
                if skip_item.get("status") == "pending":
                    skip_item["status"] = "skipped"
                    skip_item["errormessage"] = f"前一条 ALTER ({item.get('table')}) 失败, 中断"
        finally:
            item["finished_at"] = timezone.now().isoformat()

    workflow.native_alter_results = native_results
    workflow.save(update_fields=["native_alter_results"])
    logger.info(
        "v0 gh-ost: native alters done for wf=%s, results=%s",
        workflow.id,
        [(i.get("status"), i.get("table")) for i in native_results],
    )


## CUSTOM-MODIFIED: v0 gh-ost 智能模式自动启动下一个 task @ 2026-09-17 @ mavis
## 关联: docs/changelogs/2026-09-16_v0-gh-ost-smart-mode.md
## 拍板: 9/16 21:42 阿达叔叔 同意 5A 拍板 #3 (task 串行依赖链)
## 业务: 当前 task success 后, 自动起 depends_on 链上下一个 task
##       poller._sync_workflow_status 调此函数, 不阻塞 wf.status 控制
def _start_next_ghost_task(workflow):
    """找一个 queued 的 task (它的 depends_on 已经是 success), 自动启动 gh-ost

    业务: 多 task 串行依赖链, 当前 task success 后, 自动起下一个
    """
    next_task = (
        DdlGhostTask.objects.filter(
            workflow=workflow,
            task_type="ghost",
            status="queued",
        )
        .select_related("depends_on")
        .order_by("statement_index", "id")
        .first()
    )
    if not next_task:
        return None
    # 检查依赖链
    if next_task.depends_on_id and next_task.depends_on.status != "success":
        return None  # 依赖还没成功, 等下次

    # 启动 gh-ost 子进程
    instance = workflow.instance
    try:
        pid = start_ghost_process(next_task, instance=instance)
    except Exception as exc:  # noqa: BLE001
        logger.exception("_start_next_ghost_task failed: task=%s", next_task.id)
        next_task.status = "failed"
        next_task.error_message = f"自动启动下一个 gh-ost 失败: {exc}"
        next_task.finished_at = timezone.now()
        next_task.save()
        return next_task

    next_task.ghost_pid = pid
    next_task.status = "running"
    next_task.started_at = timezone.now()
    next_task.current_stage = "connecting"
    next_task.progress_pct = 0
    next_task.progress_message = "gh-ost 已启动 (依赖链自动触发)，等待连接"
    next_task.last_heartbeat_at = timezone.now()
    next_task.save()

    try:
        start_poller(next_task.id)
    except Exception:  # noqa: BLE001
        logger.exception("start_poller failed on auto-next: task=%s", next_task.id)

    logger.info(
        "v0 gh-ost auto-started: task_id=%s pid=%s workflow=%s depends_on=#%s",
        next_task.id, pid, workflow.id, next_task.depends_on_id,
    )
    return next_task


## CUSTOM-MODIFIED: DBA-bug-9 加 statement_index + statement_type 入参 @ 2026-09-16 @ mavis
## 关联: docs/changelogs/2026-09-16_dba-bug-9-ghost-multi-statement.md
def _upsert_task(workflow, parsed, db_name, table_name,
                 passed: bool, report: dict, created_by: str,
                 statement_index: int = 0, statement_type: str = "ALTER") -> DdlGhostTask:
    """创建或更新 task（alpha 阶段如果 precheck 失败 → 写 failed record）。

    ## CUSTOM-MODIFIED: DBA-bug-9 加 statement_index @ 2026-09-16 @ mavis
    ## unique_together 改为 (task_type, workflow, statement_index),
    ## update_or_create 需要按 statement_index 区分, 否则同工单第 2 条 ALTER 会覆盖第 1 条
    """
    defaults = {
        "enabled": True,
        "precheck_passed": passed,
        "precheck_report": report,
        "precheck_at": timezone.now(),
        "alter_statement": parsed["full"][:5000],
        "db_name": db_name or "",
        "table_name": table_name or "",
        "ghost_table_name": f"_{table_name}_gho" if table_name else "",
        "original_table_size_bytes": report.get("table_size_bytes") or None,
        "status": "queued" if passed else "precheck_failed",
        "created_by": created_by or "",
        "statement_index": statement_index,
        "statement_type": statement_type,
    }
    if passed:
        # 拿到 audit（如果工单已提交）
        audit = workflow.get_audit() if hasattr(workflow, "get_audit") else None
        if audit:
            defaults["audit"] = audit

    task, _created = DdlGhostTask.objects.update_or_create(
        workflow=workflow, statement_index=statement_index,
        task_type="ghost", defaults=defaults,
    )
    return task


# ===========================================================================
# 视图：启动（alpha 标 running + 假进度，不真启 gh-ost）
# ===========================================================================
@login_required
@require_POST
def start(request: HttpRequest, workflow_id: int) -> JsonResponse:
    """beta 阶段：真启 gh-ost 子进程 + 启动后台 poller。

    流程：
        1. 拿 task，状态校验 (v0: 多 task 时取 statement_index 最小的 queued task)
        2. v0 串行依赖链: 检查 depends_on 必须是 success
        3. ``runner.start_ghost_process`` Popen gh-ost
        4. 写 PID + started_at
        5. 启动 ``poller.start_poller`` daemon thread（3s 轮询）
        6. v0 触发小表原生 ALTER (串行, 通过 poller 检测后 next)
        7. 返回 ok

    ## CUSTOM-MODIFIED: 端点加 perm 守卫 (change_ddlghosttask) @ 2026-08-13 @ mavis
    ## 关联: docs/changelogs/2026-08-13_gh-ost-action-endpoint-perm.md
    ## 业务: A 方案, 跟 cancel/retry/rollback 同样套路, RD 没 perm 时返 403 JSON。
    ##      进度面板"启动 gh-ost"按钮 AJAX 调用, 防止 RD 绕过前端守卫直接 fetch。

    ## CUSTOM-MODIFIED: v0 串行依赖链 (depends_on) 检查 @ 2026-09-17 @ mavis
    ## 关联: docs/changelogs/2026-09-16_v0-gh-ost-smart-mode.md
    ## 拍板: 9/16 21:42 阿达叔叔 同意 5A 拍板 #3 (task 串行依赖链)
    ## 业务: 多 ghost task 时按 statement_index 串行, 前一个 task success 才能起下一个
    ##       业务方只点 "启动 gh-ost" 按钮一次, 后续 task 由 poller 终态时自动启 (start_next_ghost_task)
    """
    perm_resp = _require_change_perm(request, "start")
    if perm_resp is not None:
        return perm_resp
    ## CUSTOM-MODIFIED: DBA-bug-47 需要 workflow 对象读 native_alter_results @ 2026-10-21
    workflow = get_object_or_404(SqlWorkflow, pk=workflow_id)
    # v0: 取该工单所有 ghost task, 按 statement_index 排序, 找第一个 queued 的启动
    all_tasks = list(
        DdlGhostTask.objects.filter(
            workflow_id=workflow_id, task_type="ghost",
        ).order_by("statement_index", "id")
    )
    ## CUSTOM-MODIFIED: DBA-bug-47 允许"无 ghost task, 只有原生 ALTER"的工单启动 @ 2026-10-21
    ## 关联: docs/changelogs/2026-10-21_dba-bug-47-instant-add-column-native.md
    ## 根因: 8.0.12+ 大表 ADD COLUMN 走 INSTANT 原生后, 一个工单里可能**一条 ghost task 都没有**
    ##       (全是 native)。老代码 line 852 `if not all_tasks: return 404` 会把这类工单全挡住,
    ##       _trigger_native_alters 永远调不到 → 特性形同虚设。
    ##       大表加字段恰恰是最常见业务场景, 不是边缘 case。
    ## 修法: 没有 ghost task 但有 pending 原生 ALTER 时, 跳过 ghost 启动流程, 直接跑原生。
    _pending_native = [
        i for i in (workflow.native_alter_results or []) if i.get("status") == "pending"
    ]
    if not all_tasks:
        if not _pending_native:
            return JsonResponse({
                "ok": False,
                "error": "工单没有关联 ghost task，也没有待执行的原生 ALTER，请先启用 gh-ost",
            }, status=404)
        logger.info(
            "DBA-bug-47: wf=%s 无 ghost task, 直接触发 %d 条原生 ALTER",
            workflow_id, len(_pending_native),
        )
        _trigger_native_alters(workflow)
        workflow.refresh_from_db()
        _done = [
            i for i in (workflow.native_alter_results or [])
            if i.get("status") in ("success", "failed", "skipped")
        ]
        _ok = [i for i in _done if i.get("status") == "success"]
        _fail = [i for i in _done if i.get("status") in ("failed", "skipped")]
        return JsonResponse({
            "ok": len(_fail) == 0,
            "status": "success" if len(_fail) == 0 else "failed",
            "native_only": True,
            "native_total": len(_done),
            "native_success": len(_ok),
            "native_failed": len(_fail),
            "message": (
                "全部 %d 条 ALTER 走原生 INSTANT，已完成" % len(_ok) if not _fail
                else "%d 条原生 ALTER 失败: %s" % (
                    len(_fail),
                    "; ".join("%s: %s" % (i.get("table"), (i.get("errormessage") or "")[:120])
                              for i in _fail),
                )
            ),
        })
    task = next((t for t in all_tasks if t.status == "queued"), None)
    if task is None:
        return JsonResponse({
            "ok": False,
            "error": "没有可启动的 ghost task (全部已启/已结束)",
        }, status=409)

    if not task.precheck_passed:
        return JsonResponse({
            "ok": False,
            "error": "预检未通过，不能启动",
        }, status=409)

    # v0: 串行依赖链检查 - depends_on 必须是 success 状态
    if task.depends_on_id:
        dep_task = task.depends_on
        if dep_task.status != "success":
            return JsonResponse({
                "ok": False,
                "error": (
                    f"依赖 task #{dep_task.id} 未成功 (status={dep_task.status}), "
                    f"task #{task.id} 必须等前一个 task 成功后才能启动"
                ),
            }, status=409)

    instance = task.workflow.instance if task.workflow_id else None
    if instance is None:
        return JsonResponse({
            "ok": False,
            "error": "工单没有关联实例，无法启动 gh-ost",
        }, status=400)

    # 真启 gh-ost
    try:
        pid = start_ghost_process(task, instance=instance)
    except Exception as exc:  # noqa: BLE001
        logger.exception("start_ghost_process failed: task=%s", task.id)
        task.status = "failed"
        task.error_message = f"启动 gh-ost 失败：{exc}"
        task.finished_at = timezone.now()
        task.save()
        return JsonResponse({
            "ok": False,
            "error": f"启动 gh-ost 失败：{exc}",
        }, status=500)

    task.ghost_pid = pid
    task.status = "running"
    task.started_at = timezone.now()
    task.current_stage = "connecting"
    task.progress_pct = 0
    task.progress_message = "gh-ost 已启动，等待连接"
    task.last_heartbeat_at = timezone.now()
    task.save()

    # 启动后台 poller
    try:
        start_poller(task.id)
    except Exception:  # noqa: BLE001
        logger.exception("start_poller failed: task=%s", task.id)
        # poller 启失败不回滚 gh-ost 进程，让它继续；poller 死了 task 永远 running
        # 给 task 加 error_message 提示 DBA 手动处理
        task.error_message = "poller 启失败 — gh-ost 在跑但没人在轮询，请 DBA 介入"
        task.save()

    # v0: 同步触发小表原生 ALTER (smart / all_native 模式, wf.native_alter_results)
    ## 业务: 业务方点 "启动 gh-ost" 后, 大表 task 启动的同时, 同步跑小表原生 ALTER
    ##       (smart 模式: 小表优先; all_native 模式: 大表也走原生)
    ##       大表 gh-ost 任务可能跑 5-30 分钟, 小表原生 ALTER 应该已经在跑了
    ##       poller 检测到 task 终态时, 调 _start_next_ghost_task 触发下一个 ghost task
    ##       小表 ALTER 完成后, poller._sync_workflow_status 检查 wf.native_alter_results
    _trigger_native_alters(task.workflow)

    logger.info(
        "gh-ost started: task_id=%s pid=%s workflow=%s user=%s depends_on=%s",
        task.id, pid, workflow_id, request.user.username, task.depends_on_id,
    )
    return JsonResponse({
        "ok": True, "status": task.status, "task_id": task.id, "pid": pid,
    })


# ===========================================================================
# 视图：重试
# ===========================================================================
@login_required
@require_POST
def retry(request: HttpRequest, workflow_id: int) -> JsonResponse:
    """重试 task：status in (failed, cancelled, precheck_failed) 才能 retry。重新走 start 路径。

    ## CUSTOM-MODIFIED: 端点加 perm 守卫 (change_ddlghosttask) @ 2026-08-13 @ mavis
    ## 关联: docs/changelogs/2026-08-13_gh-ost-action-endpoint-perm.md
    ## 业务: A 方案, 跟 view_ddlghosttask 同样套路, DBA 在 admin 后台分配,
    ##      0 DB 改动, 端点是硬墙 (RD 怎么点都 403)。
    ## CUSTOM-MODIFIED: 2026-11-30 放开 precheck_failed @ mavis
    ## 关联: docs/changelogs/2026-11-30_ddl-ghost-precheck-failed-deadlock.md
    ## 业务: precheck_failed 的正解就是「修好问题后重跑预检」, 而下面本来就有
    ##       DBA-bug-54 的重跑预检逻辑 —— 但老代码有两道拦截把它挡在外面:
    ##       ① status 白名单只有 (failed, cancelled)
    ##       ② `not task.precheck_passed` 直接拒 (precheck_failed 天然是 False)
    ##       => 预检失败的工单既不能重试也不能取消 (前端还没按钮) = 死锁。
    ## 修法: 白名单加 precheck_failed; ②对 precheck_failed 放行, 交给重跑预检处理
    ##       (预检仍不过 -> 转回 precheck_failed + 明确原因, 见下面逻辑)。
    """
    perm_resp = _require_change_perm(request, "retry")
    if perm_resp is not None:
        return perm_resp
    task = DdlGhostTask.objects.filter(workflow_id=workflow_id).first()
    if not task:
        return JsonResponse({"ok": False, "error": "task 不存在"}, status=404)
    if task.status not in ("failed", "cancelled", "precheck_failed"):
        return JsonResponse({
            "ok": False,
            "error": f"当前状态 {task.status}，只能重试 failed/cancelled/precheck_failed",
        }, status=409)
    if not task.precheck_passed and task.status != "precheck_failed":
        return JsonResponse({
            "ok": False,
            "error": "预检未通过，不能重试（请重新 enable）",
        }, status=409)

    instance = task.workflow.instance if task.workflow_id else None
    if instance is None:
        return JsonResponse({"ok": False, "error": "工单无关联实例"}, status=400)

    ## CUSTOM-MODIFIED: DBA-bug 54 retry 时重跑预检 @ 2026-11-10 @ mavis
    ## 关联: docs/changelogs/2026-11-10_dba-bug-54-ghost-proxy-port-to-replica.md
    ## 业务: 11/10 生产故障 task #62 —— 它的 precheck_passed 是**旧代码**下查**只读副本**
    ##       得来的 (5 项全 PASS)。retry 原来直接复用旧结果, 等于绕过预检:
    ##       ① 新的「落点只读副本拦截」对存量 task 完全失效;
    ##       ② 预检报告展示的仍是查错库的旧结果, 排障会被误导。
    ## 修法: retry 先用**当前**代码重跑预检, 不通过则转 precheck_failed + 明确原因。
    ##       (预检在 task 创建之前跑, 这里重跑同样能拦住 —— 同一个 run_all_prechecks)
    try:
        report = run_all_prechecks(
            workflow=task.workflow,
            instance=instance,
            db_name=task.db_name,
            table_name=task.table_name,
            alter_sql=task.alter_statement or "",
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("retry re-precheck failed: task=%s", task.id)
        return JsonResponse({
            "ok": False,
            "error": f"重跑预检异常：{exc}",
        }, status=500)

    task.precheck_passed = report["passed"]
    task.precheck_report = report
    task.precheck_at = timezone.now()
    task.save(update_fields=["precheck_passed", "precheck_report", "precheck_at"])
    if not report["passed"]:
        task.status = "precheck_failed"
        task.error_message = f"重跑预检未通过：{report['summary']}"
        task.save(update_fields=["status", "error_message"])
        return JsonResponse({
            "ok": False,
            "error": f"重跑预检未通过：{report['summary']}",
            "report": report,
        }, status=409)

    # 重置 task
    task.status = "queued"
    task.started_at = None
    task.finished_at = None
    task.ghost_pid = None
    task.current_stage = ""
    task.progress_pct = 0
    task.progress_rows_copied = None
    task.progress_rows_total = None
    task.progress_eta_seconds = None
    task.progress_speed_rows_per_sec = None
    task.progress_message = "重试中"
    task.stderr_tail = ""
    task.error_message = ""
    task.last_heartbeat_at = None
    task.save()

    ## CUSTOM-MODIFIED: DBA-bug 55 retry 时把工单拉回「执行中」 @ 2026-11-10 @ mavis
    ## 关联: docs/changelogs/2026-11-10_dba-bug-55-retry-workflow-status-not-synced.md
    ## 业务: 11/10 wf#5059 / task #62 —— 上次失败后 wf.status 停在 workflow_exception,
    ##       而 retry 只重置了 task, 没动工单状态。于是 poller 终态同步时撞上
    ##       poller._sync_workflow_status 的状态守卫 (只认 workflow_review_pass /
    ##       workflow_executing / workflow_timingtask), 直接 return ——
    ##       DDL 其实真跑成功了, 工单却永远停在「执行异常」。
    ## 修法: 与首次执行路径对齐 (execute_sql.execute() 会把工单置 workflow_executing),
    ##       retry 时同样置成 workflow_executing, 并清掉上次失败留下的 finish_time。
    wf = task.workflow
    if wf is not None and wf.status == "workflow_exception":
        wf.status = "workflow_executing"
        wf.finish_time = None
        wf.save(update_fields=["status", "finish_time"])
        logger.info(
            "retry 重置工单状态: wf=%s workflow_exception -> workflow_executing", wf.id,
        )

    try:
        pid = start_ghost_process(task, instance=instance)
    except Exception as exc:  # noqa: BLE001
        task.status = "failed"
        task.error_message = f"重试启动失败：{exc}"
        task.finished_at = timezone.now()
        task.save()
        # 启动失败: 工单拉回异常, 否则停在 workflow_executing 永远不动
        if wf is not None and wf.status == "workflow_executing":
            wf.status = "workflow_exception"
            wf.finish_time = timezone.now()
            wf.save(update_fields=["status", "finish_time"])
        return JsonResponse({"ok": False, "error": str(exc)}, status=500)

    task.ghost_pid = pid
    task.status = "running"
    task.started_at = timezone.now()
    task.last_heartbeat_at = timezone.now()
    task.save()

    try:
        start_poller(task.id)
    except Exception:  # noqa: BLE001
        logger.exception("start_poller failed on retry: task=%s", task.id)

    return JsonResponse({"ok": True, "status": task.status, "task_id": task.id, "pid": pid})


# ===========================================================================
# 视图：回滚（drop 影子表 + 标 rolled_back）
# ===========================================================================
@login_required
@require_POST
def rollback(request: HttpRequest, workflow_id: int) -> JsonResponse:
    """DBA 手动回滚：drop 残留表 + 标 rolled_back。

    ## CUSTOM-MODIFIED: 端点加 perm 守卫 (change_ddlghosttask) @ 2026-08-13 @ mavis
    ## 关联: docs/changelogs/2026-08-13_gh-ost-action-endpoint-perm.md

    ## CUSTOM-MODIFIED: 文档警告 — 此端点**不是**撤销 DDL @ 2026-08-27 @ mavis
    ## 关联: docs/changelogs/2026-08-27_rollback-semantic-clarification.md
    ## 业务 (重要 — DBA 上手前必读):
    ##   **此回滚端点不能撤销已经发生的 ALTER。** gh-ost cut-over 是原子的
    ##   (--cut-over=atomic), 表结构变更 + 数据迁移在 cut-over 那一刻已经完成,
    ##   新表已经 rename 上去替旧表. 这个端点严格说不是"回滚 DDL", 只是:
    ##     1. DROP 残留表 (IF EXISTS 兜底):
    ##        - 正常 cut-over 成功场景: gh-ost 1.1.10 跑完会自动 drop _gho/_del/_ghc/_ghk 4 张表
    ##          (8/27 17:23 查 110 prod hly_doc_model 库确认 _test_gho/_test_del/_test_ghc/_test_ghk
    ##           全不存在, ghost-6.log 14:50:19 也记录 gh-ost drop 它们的过程).
    ##          此端点 IF EXISTS 走 no-op, 不报错. **正常跑成功的 task 点 rollback, DROP 是空操作.**
    ##        - 异常残留场景: gh-ost 异常退出 / 手动 cancel / 跑一半失败, 可能残留 _gho / _del.
    ##          此端点 IF EXISTS drop 真起作用清理.
    ##     2. task.status 切到 'rolled_back' (标记 DBA 主动放弃这次 DDL)
    ##     3. workflow 联动切到 workflow_exception (跟 failed 一样语义)
    ##     4. task.finished_at 写当前时间, error_message 拼 dropped=... errors=...
    ##   **端点的核心作用其实是"标作废"** (DBA 主动放弃这次 DDL), DROP TABLE 是兜底.
    ##   **不能做的事**:
    ##     - 撤销 ALTER 把表结构改回原状 (做不到, cut-over 已生效)
    ##     - 恢复原数据 (做不到, 数据已迁移)
    ##   真要"撤销 DDL"必须靠**前置备份** (走 mysqldump 或者 110 prod 的
    ##   backup 机制), 不是靠这个端点.

    注意：cut-over 成功（status=success）后影子表是 _<table>_gho，
    实际表已经 rename 过了，回滚意味着 drop 影子表 + 改 status=rolled_back。
    但 cut-over 成功后影子表其实已经不在了，需要 drop 旧表（如果存在）。
    """
    perm_resp = _require_change_perm(request, "rollback")
    if perm_resp is not None:
        return perm_resp
    task = DdlGhostTask.objects.filter(workflow_id=workflow_id).first()
    if not task:
        return JsonResponse({"ok": False, "error": "task 不存在"}, status=404)
    if task.status not in ("success", "failed", "cancelled"):
        return JsonResponse({
            "ok": False,
            "error": f"当前状态 {task.status}，只能在终态后回滚",
        }, status=409)

    # drop 影子表（如果存在）
    instance = task.workflow.instance if task.workflow_id else None
    dropped = []
    errors = []
    if instance:
        try:
            # CUSTOM-MODIFIED: import 路径修 services.db @ 2026-08-27 @ mavis
            # 关联: docs/changelogs/2026-08-27_rollback-import-path-fix.md
            # 业务: views.py 在 ddl_gh_ost/ 目录, "from .db" 指 ddl_gh_ost/db.py 不存在,
            #       实际 db.py 在 services/ 子目录, 旧代码 rollback 端点报 "No module named 'sql.extensions.ddl_gh_ost.db'"
            from .services.db import _get_creds
            import pymysql
            user, password, (host, port) = _get_creds(instance)
            conn = pymysql.connect(
                host=host, port=port, user=user, password=password,
                database=task.db_name, connect_timeout=5, autocommit=True,
            )
            try:
                with conn.cursor() as cur:
                    for tbl in [task.ghost_table_name, f"_{task.table_name}_del"]:
                        if not tbl:
                            continue
                        try:
                            cur.execute(f"DROP TABLE IF EXISTS `{task.db_name}`.`{tbl}`")
                            dropped.append(tbl)
                        except Exception as exc:  # noqa: BLE001
                            errors.append(f"{tbl}: {exc}")
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001
            errors.append(f"connect: {exc}")

    task.status = "rolled_back"
    task.finished_at = timezone.now()
    task.error_message = (task.error_message or "") + f"\n[rollback] dropped={dropped} errors={errors}"
    task.save()

    logger.info("gh-ost rolled back: task=%s dropped=%s", task.id, dropped)
    return JsonResponse({
        "ok": True,
        "status": task.status,
        "dropped": dropped,
        "errors": errors,
    })


# ===========================================================================
# 视图：取消
# ===========================================================================
@login_required
@require_POST
def cancel(request: HttpRequest, workflow_id: int) -> JsonResponse:
    """取消 task：SIGTERM gh-ost 进程 + 标 cancelled。

    ## CUSTOM-MODIFIED: 端点加 perm 守卫 (change_ddlghosttask) @ 2026-08-13 @ mavis
    ## 关联: docs/changelogs/2026-08-13_gh-ost-action-endpoint-perm.md
    """
    perm_resp = _require_change_perm(request, "cancel")
    if perm_resp is not None:
        return perm_resp
    task = DdlGhostTask.objects.filter(workflow_id=workflow_id).first()
    if not task:
        return JsonResponse({"ok": False, "error": "task 不存在"}, status=404)
    if task.is_terminal:
        return JsonResponse({
            "ok": False,
            "error": f"已终态（{task.status}），不能取消",
        }, status=409)

    # 停 gh-ost 进程
    if task.ghost_pid:
        stop_ghost_process(task.ghost_pid, timeout=5)

    task.status = "cancelled"
    task.finished_at = timezone.now()
    task.error_message = "用户手动取消"
    task.save()

    # 钉钉通知
    try:
        from .services.notify import notify_terminal
        notify_terminal(task)
    except Exception:  # noqa: BLE001
        logger.exception("notify_terminal failed in cancel")

    logger.info("gh-ost cancelled task_id=%s user=%s", task.id, request.user.username)
    return JsonResponse({"ok": True, "status": task.status})


# ===========================================================================
# 视图：进度查询（前端 polling，3s 一次）
# ===========================================================================
@login_required
@require_GET
def status(request: HttpRequest, workflow_id: int) -> JsonResponse:
    task = DdlGhostTask.objects.filter(workflow_id=workflow_id).first()
    if not task:
        return JsonResponse({"ok": False, "error": "task 不存在"}, status=404)
    return JsonResponse({
        "ok": True,
        "task_id": task.id,
        "status": task.status,
        "current_stage": task.current_stage,
        "progress": {
            "pct": task.progress_pct,
            "rows_copied": task.progress_rows_copied,
            "rows_total": task.progress_rows_total,
            "speed": task.progress_speed_rows_per_sec,
            "eta_seconds": task.progress_eta_seconds,
            "threads_running": task.progress_threads_running,
            "message": task.progress_message,
        },
        "last_heartbeat_at": (
            task.last_heartbeat_at.isoformat() if task.last_heartbeat_at else None
        ),
        "started_at": task.started_at.isoformat() if task.started_at else None,
        "finished_at": task.finished_at.isoformat() if task.finished_at else None,
        "duration_seconds": task.duration_seconds,
        "stderr_tail": task.stderr_tail[-2000:],
        "error_message": task.error_message,
    })


# ===========================================================================
# 视图：进度面板页面（Django template + JS polling）
# ===========================================================================
@login_required
@require_GET
## CUSTOM-MODIFIED: v0.3.0-beta 前端 UI 集成 —— 允许 progress 页被 detail.html iframe 嵌入
## Django 默认 XFrameOptionsMiddleware 设 X-Frame-Options: DENY，拒绝所有 iframe
## @ 2026-08-10 @ mavis
@xframe_options_exempt
def progress_page(request: HttpRequest, workflow_id: int) -> HttpResponse:
    """渲染 gh-ost 进度面板（admin 内部可访问，前端集成留给 beta）。

    模板路径：``sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress.html``
    """
    workflow = get_object_or_404(SqlWorkflow, pk=workflow_id)
    task = DdlGhostTask.objects.filter(workflow=workflow).first()
    ## CUSTOM-MODIFIED: v0.3.0-beta 视图 —— is_admin_user 给模板判断"查看 admin 详情"按钮显隐
    ## 仅 is_superuser 才显示（避免普通用户点跳 admin 登录页 UX 差）
    ## @ 2026-08-10 @ mavis
    is_admin_user = bool(request.user.is_authenticated and request.user.is_superuser)
    ## CUSTOM-MODIFIED: progress.html 加 is_admin_or_dba 控制"启动 gh-ost" / "取消迁移" 按钮显隐 @ 2026-08-13 @ mavis
    ## 关联: docs/changelogs/2026-08-13_gh-ost-progress-page-button-perm.md
    ## 业务: 跟 task_list.html 列表行守卫保持一致, RD 视角 (oa_tester_1) 看进度面板不应该看到运维操作按钮。
    ##      _is_admin_or_dba helper 跟 admin_list 视图共用 (DBA 跟 DBA 组长), 跟 _require_change_perm (perm 硬墙) 解耦。
    is_admin_or_dba = _is_admin_or_dba(request.user)
    return render(request, "ddl_gh_ost/progress.html", {
        "workflow": workflow,
        "task": task,
        "is_admin_user": is_admin_user,
        "is_admin_or_dba": is_admin_or_dba,
    })


# ===========================================================================
# CUSTOM-MODIFIED: 12/17 表空间来源表运行时探测 @ mavis
# 关联: docs/changelogs/2026-12-17_gh-ost-rebuild-list-tablespace-compat.md
# ===========================================================================
def _detect_tablespace_table(cur) -> Optional[str]:
    """探测目标 MySQL 暴露的 I_S 表空间表名, 返回第一个能用的。

    不同 MySQL 实现暴露的表**不一样**, 写死表名会让另一端直接报
    1109 "Unknown table 'innodb_tablespaces' in information_schema":

      - 134 dev (MySQL 8.0.22)          -> INFORMATION_SCHEMA.INNODB_TABLESPACES
      - 110 prod (MySQL 5.7.44 聚合实现) -> INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES

    两张表都有 NAME (= '库/表') 与 FILE_SIZE (= ibd 实际大小) 两列, 语义一致。

    Args:
        cur: 已打开的 pymysql cursor

    Returns:
        表名 (字符串); 两张都没有时返回 None (调用方降级: 碎片率恒 0)
    """
    for candidate in ("INNODB_TABLESPACES", "INNODB_SYS_TABLESPACES"):
        try:
            cur.execute(
                "SELECT FILE_SIZE FROM INFORMATION_SCHEMA.%s LIMIT 1" % candidate
            )
            cur.fetchall()
            return candidate
        except Exception:  # noqa: BLE001  (表不存在 -> 换下一张)
            continue
    return None


# ===========================================================================
# CUSTOM-MODIFIED: v0.4.5-alpha 视图 —— 碎片回收 @ 2026-08-06 @ mavis
# 关联设计: docs/designs/2026-08-05_gh-ost-product-design.html v0.4.5 §5
# ===========================================================================

@login_required
@require_GET
def rebuild_list(request: HttpRequest) -> JsonResponse:
    """返回 instance 下可重建的表列表（DBA 选表用）。

    查 INFORMATION_SCHEMA.TABLES，列 InnoDB 表 + DATA_FREE > 0 的表，按碎片率倒序。

    入参:
        GET ?instance_id=N  必填，archery Instance.id
        GET ?sort_by=...    可选，排序列（默认 data_free）:
                              data_free=可清理空间 | size=总大小 | pct=碎片率 | table=库.表
        GET ?sort_dir=...   可选，asc | desc（默认 desc）

    返回:
        {
            "ok": true,
            "instance_id": N,
            "instance_name": "...",
            "tables": [
                {"db": "archery_dev", "table": "accesscard_black_detail",
                 "data_free_mb": 1024, "size_mb": 4096, "data_free_pct": 25.0},
                ...
            ]
        }

    错误:
        404: instance 不存在
        500: 连 MySQL 失败（dev 134 instance 历史密文需 .env 兜底）

    权限 (8/25 16:09 改 perm 守卫, 跟 rebuild_select_page 一致):
        需 ``ddl_gh_ost.view_ddlghosttask_rebuild`` perm, 没 perm 返 403 JSON
        (不能 raise PermissionDenied, 否则前端 AJAX 拿到整页 HTML 源码, 8/13 教训)
    """
    # 8/25 改 perm 守卫
    if not request.user.has_perm("ddl_gh_ost.view_ddlghosttask_rebuild"):
        return JsonResponse(
            {
                "ok": False,
                "error": (
                    "您没有查看碎片回收表列表的权限, 请联系 DBA 在 admin 后台 "
                    "/admin/auth/group/ 权限组中分配 'Can view gh-ost 碎片回收'。"
                ),
            },
            status=403,
        )
    instance_id = request.GET.get("instance_id")
    if not instance_id:
        return JsonResponse({"ok": False, "error": "instance_id 必填"}, status=400)
    try:
        instance = Instance.objects.get(pk=int(instance_id))
    except (Instance.DoesNotExist, ValueError):
        return JsonResponse({"ok": False, "error": f"instance #{instance_id} 不存在"}, status=404)

    # 走 precheck 那套凭据（db.py 内部有 .env 兜底逻辑）
    try:
        user, password, (host, port) = _get_creds(instance)
    except Exception as exc:  # noqa: BLE001
        return JsonResponse({
            "ok": False,
            "error": f"取凭据失败：{exc}",
            "hint": "dev 134 instance 是历史 mirage 密文，配置 CUSTOM_GH_OST_PRECHECK_* 兜底",
        }, status=500)

    # ====== 排序参数 (白名单, 绝不把用户输入拼进 SQL) ======
    ## CUSTOM-MODIFIED: 2026-12-17 @ mavis
    ## 关联: docs/changelogs/2026-12-17_gh-ost-rebuild-select-pagination-sort.md
    ## 关联: docs/changelogs/2026-12-17_gh-ost-rebuild-list-tablespace-compat.md
    ##
    ## 排序键必须与**展示列**同口径:
    ##   展示列 "DATA_FREE" 是 8/25 改过的**真实 free**
    ##   (ibd_size - DATA_LENGTH - INDEX_LENGTH), 而原 SQL 排的是 `t.DATA_FREE`
    ##   —— 8.0.22 那个字段是 tablespace 预分配痕迹 (取值常是 4MB/5MB 整数倍),
    ##      与真实 free 不是同一个数 (时大时小)。
    ##   实测 (134 dev, 323 张 InnoDB 表): 两种排序的 TOP200 只有 163/200 张相同,
    ##   真实可清理空间最大的 django_q_task (18.6MB) 在原排序里只排第 11 位。
    ## => 排序键与展示列不一致 => 点了表头排序, 页面顺序和箭头方向对不上。
    ##
    ## ★ 这里只做**白名单校验** (排哪一列 / 什么方向);
    ##   真正的 ORDER BY 表达式在连上目标 MySQL **之后**才拼 ——
    ##   因为排序键里的 ibd 来源表要运行时探测 (不同 MySQL 实现暴露的 I_S 表不一样),
    ##   见 _detect_tablespace_table()。
    SORT_KEYS = ("data_free", "size", "pct", "table")
    sort_by = (request.GET.get("sort_by") or "data_free").strip()
    if sort_by not in SORT_KEYS:
        sort_by = "data_free"
    sort_dir = (request.GET.get("sort_dir") or "desc").strip().lower()
    if sort_dir not in ("asc", "desc"):
        sort_dir = "desc"
    direction = "ASC" if sort_dir == "asc" else "DESC"

    # 直连 MySQL 查 INFORMATION_SCHEMA（不走 Django ORM）
    import pymysql
    try:
        conn = pymysql.connect(
            host=host, port=port, user=user, password=password,
            connect_timeout=5, autocommit=True,
        )
    except Exception as exc:  # noqa: BLE001
        return JsonResponse({
            "ok": False,
            "error": f"连 MySQL 失败：{exc}",
            "host": host, "port": port,
        }, status=500)

    # ★ 12/17 修: MySQL 8.0 的 INFORMATION_SCHEMA.TABLES 统计默认走**数据字典缓存**,
    #   information_schema_stats_expiry 默认 **86400 秒 (24 小时)**
    #   => 碎片回收完成后重新拉列表, 读到的还是**回收前**的 DATA_LENGTH/INDEX_LENGTH,
    #      碎片率看起来一点没变 (实测 prod instance 5: 缓存口径 99.8% / 实时口径 16.5%,
    #      而 SHOW TABLE STATUS 显示 Create_time 就是回收时刻、Rows=269063 —— 回收确实成功)。
    #   设为 0 = 每次都实时从存储引擎读统计。
    #   - MySQL 5.7 没有这个变量 => SET 报错就忽略, 5.7 行为保持不变;
    #   - 这是**会话级**变量, 只影响本连接, 不改任何服务器配置。
    try:
        with conn.cursor() as _stat_cur:
            _stat_cur.execute("SET SESSION information_schema_stats_expiry = 0")
    except Exception:  # noqa: BLE001  (5.7 没这个变量, 忽略即可)
        pass

    try:
        with conn.cursor() as cur:
            # 8/25 改: LEFT JOIN <表空间表> 拿 FILE_SIZE (ibd 实际大小),
            #       8.0.22 INFORMATION_SCHEMA.TABLES.DATA_FREE 字段严重虚高
            #       (返回 tablespace 预分配, 不是真可清理碎片, 误导 DBA 看到 99.3% 假象).
            #       真实碎片率 = (FILE_SIZE - DATA - INDEX) / FILE_SIZE
            #
            # 12/17 改 (prod 兼容): 表空间表的**名字在不同 MySQL 实现上不一样**, 不能写死 ——
            #       134 dev (MySQL 8.0.22)          有 INFORMATION_SCHEMA.INNODB_TABLESPACES
            #       110 prod (MySQL 5.7.44 聚合实现) 有 INFORMATION_SCHEMA.INNODB_SYS_TABLESPACES
            #       写死任一个, 另一端都直接 1109 "Unknown table ... in information_schema"
            #       => 运行时探测, 用第一个能 SELECT FILE_SIZE 的; 都没有就降级 (碎片率恒 0)。
            #       关联: docs/changelogs/2026-12-17_gh-ost-rebuild-list-tablespace-compat.md
            ts_table = _detect_tablespace_table(cur)
            if ts_table:
                # ★ 12/17 修 1690: ibd 尺寸与 DATA/INDEX 一律 **CAST AS SIGNED** ——
                #   这三个列都是 BIGINT UNSIGNED, 直接相减在
                #   **FILE_SIZE < DATA_LENGTH+INDEX_LENGTH** 时无符号下溢 =>
                #   MySQL 报 1690 "BIGINT UNSIGNED value is out of range"。
                #   (prod instance 5 实测踩到; 旧代码这个减法在 Python 侧做, 所以没事)
                #   改成有符号后负数不再报错, 由外层 GREATEST(..., 0) 夹到 0,
                #   与 Python 侧 max(0, ...) 同义。
                ibd_expr = (
                    "COALESCE(CAST(its.FILE_SIZE AS SIGNED), "
                    "CAST(t.DATA_LENGTH AS SIGNED) + CAST(t.INDEX_LENGTH AS SIGNED))"
                )
                join_sql = (
                    "LEFT JOIN INFORMATION_SCHEMA.%s its "
                    "ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)" % ts_table
                )
            else:
                # 两张表都没有 => 拿不到 ibd 实际大小, 碎片率退化成 0 (如实显示「测不出」)
                ibd_expr = (
                    "(CAST(t.DATA_LENGTH AS SIGNED) + CAST(t.INDEX_LENGTH AS SIGNED))"
                )
                join_sql = ""
            # 排序键与展示列同口径 (ibd 来源与上面 SELECT 用的是同一个表达式)
            # ★ 减法两边同样 CAST AS SIGNED —— 见上面的 1690 说明
            real_free_expr = (
                "GREATEST((%s) - CAST(t.DATA_LENGTH AS SIGNED) "
                "- CAST(t.INDEX_LENGTH AS SIGNED), 0)" % ibd_expr
            )
            sort_fields = {
                # 真实可清理空间 (bytes)
                "data_free": (real_free_expr,),
                # 总大小 (bytes)
                "size": ("(t.DATA_LENGTH + t.INDEX_LENGTH)",),
                # 真实碎片率 (%)
                "pct": (real_free_expr + " / NULLIF(%s, 0) * 100" % ibd_expr,),
                # 库.表 名字排序 (两列同方向)
                "table": ("t.TABLE_SCHEMA", "t.TABLE_NAME"),
            }
            order_parts = ["%s %s" % (expr, direction) for expr in sort_fields[sort_by]]
            if sort_by != "table":
                # 排序键并列时用 库.表 兜底 => 顺序稳定 (前端分页不会重复行或漏行)
                order_parts.append("t.TABLE_SCHEMA ASC")
                order_parts.append("t.TABLE_NAME ASC")
            order_sql = ", ".join(order_parts)
            cur.execute('''
                SELECT t.TABLE_SCHEMA, t.TABLE_NAME,
                       t.DATA_FREE, t.DATA_LENGTH, t.INDEX_LENGTH,
                       ''' + ibd_expr + ''' AS ibd_size
                FROM INFORMATION_SCHEMA.TABLES t
                ''' + join_sql + '''
                WHERE t.ENGINE = 'InnoDB'
                  AND t.TABLE_SCHEMA NOT IN ('mysql', 'information_schema',
                                           'performance_schema', 'sys')
                  AND t.TABLE_TYPE = 'BASE TABLE'
                ORDER BY ''' + order_sql + '''
                LIMIT 200
            ''')
            rows = cur.fetchall()
    finally:
        conn.close()

    tables = []
    for schema, name, data_free, data_len, idx_len, ibd_size in rows:
        data_free = data_free or 0
        data_len = data_len or 0
        idx_len = idx_len or 0
        ibd_size = ibd_size or 0
        total_mb = (data_len + idx_len) / 1024 / 1024
        # 真实 ibd 文件大小
        ibd_mb = ibd_size / 1024 / 1024
        # 8/25 改: 用 ibd 实际大小算碎片率, 不用 INFORMATION_SCHEMA.TABLES.DATA_FREE
        # 关联: docs/changelogs/2026-08-25_v0405-fragmentation-algorithm-fix.md
        # 真实 free = ibd 实际 - data - index
        # pct = free / ibd_size
        # 8.0.22 文档: DATA_FREE 字段是 tablespace 预分配, 不代表可清理
        #              实际 ibd 128KB 的表 DATA_FREE 报 9MB (虚高 70 倍)
        real_free_bytes = max(0, ibd_size - data_len - idx_len)
        real_free_mb = real_free_bytes / 1024 / 1024
        pct = (real_free_bytes / ibd_size * 100) if ibd_size > 0 else 0.0
        tables.append({
            "db": schema,
            "table": name,
            "data_free_mb": round(real_free_mb, 2),  # 8/25: 真实 free (ibd - data - idx)
            "size_mb": round(total_mb, 2),
            "ibd_size_mb": round(ibd_mb, 2),          # 8/25 新增: ibd 实际大小
            "data_free_pct": round(pct, 1),             # 8/25: 真实 pct
        })

    return JsonResponse({
        "ok": True,
        "instance_id": instance.id,
        "instance_name": instance.instance_name,
        "sort_by": sort_by,
        "sort_dir": sort_dir,
        "tables": tables,
    })


@login_required
@require_POST
def rebuild_start(request: HttpRequest) -> JsonResponse:
    """DBA 选表触发 rebuild task。

    入参（JSON body 或 form-encoded）:
        instance_id: int, 必填
        db: str, 必填
        table: str, 必填

    流程:
        1. 灰度开关校验（CUSTOM_GH_OST_REBUILD_ENABLED）
        2. 入参校验
        3. 同表冲突检查（已有 running/queued 则拒绝）
        4. 写 task（task_type=rebuild, workflow=NULL, target_table=db.table）
        5. start_rebuild_process Popen gh-ost
        6. 写 PID + started_at + status=running
        7. 启动 poller 3s 轮询

    返回:
        {"ok": true, "task_id": N, "status": "running", "pid": P, "target_table": "db.table"}

    权限 (8/25 16:09 改 perm 守卫, 触发动作比 view 更严):
        需 ``ddl_gh_ost.add_ddlghosttask`` perm (Django admin 自动注册的标准 perm)。
        跟 view 守卫的区别: view 让人"看", add 让人"做"。
        触发 rebuild 是"做"动作, 必须 add perm。
        superuser 自动通过, 没 perm 返 403 JSON (不 raise PermissionDenied, 8/13 教训)。
    """
    # 0. perm 守卫 (8/25 加, add_ddlghosttask 比 view_ddlghosttask 更严)
    if not request.user.has_perm("ddl_gh_ost.add_ddlghosttask"):
        logger.warning(
            "用户 %s 访问 /gh_ost/rebuild/start/ 被拒: 无 add_ddlghosttask 权限",
            request.user.username,
        )
        return JsonResponse(
            {
                "ok": False,
                "error": (
                    "您没有触发碎片回收的权限, 请联系 DBA 在 admin 后台 "
                    "/admin/auth/group/ 权限组中分配 'Can add gh-ost 任务'。"
                ),
            },
            status=403,
        )

    # 1. 灰度开关
    if not getattr(settings, "CUSTOM_GH_OST_REBUILD_ENABLED", True):
        return JsonResponse({
            "ok": False,
            "error": "rebuild 功能未启用（设 CUSTOM_GH_OST_REBUILD_ENABLED=True 开启）",
        }, status=403)

    # 2. 入参（兼容 form-encoded + JSON body）
    if request.content_type == "application/json":
        try:
            payload = json.loads(request.body or b"{}")
        except json.JSONDecodeError:
            return JsonResponse({"ok": False, "error": "JSON body 解析失败"}, status=400)
        instance_id = payload.get("instance_id")
        db = payload.get("db")
        table = payload.get("table")
    else:
        instance_id = request.POST.get("instance_id")
        db = request.POST.get("db")
        table = request.POST.get("table")

    if not all([instance_id, db, table]):
        return JsonResponse({
            "ok": False,
            "error": "instance_id / db / table 必填",
        }, status=400)
    try:
        instance = Instance.objects.get(pk=int(instance_id))
    except (Instance.DoesNotExist, ValueError):
        return JsonResponse({"ok": False, "error": f"instance #{instance_id} 不存在"}, status=404)

    ## CUSTOM-MODIFIED: v0.4.5-alpha 改 409 拒绝为排队入队 @ 2026-08-06 @ mavis
    ## CUSTOM-MODIFIED: v0.4.5-alpha 修 queue 漏洞加 instance 字段 @ 2026-08-10 @ mavis
    ## CUSTOM-MODIFIED: v0.4.5 拍板改 ENGINE+ROW_FORMAT+CHARSET @ 2026-08-13 @ mavis
    ## CUSTOM-MODIFIED: v0.4.5 简化到 ENGINE=InnoDB (1 层) @ 2026-08-25 @ mavis
    # 3. 查原表属性, 拼 alter 子句 (8/25 17:30 简化: 1 层 ENGINE=InnoDB)
    # 业务: rebuild 任务触发时查 information_schema.tables 拿原表 ENGINE/CHARSET/ROW_FORMAT/COLLATION,
    #       但 alter 只用 ENGINE=InnoDB (8/25 17:30 简化决定). 5.7 改 ENGINE 改自己走 COPY 触发整表重写,
    #       8.0 走 INSTANT 跳过 (架构性限制, 接受). rebuilt_charset/row_format/collation 仍然存,
    #       用来记录"原表属性", 排查用.
    table_info = _fetch_table_info_for_rebuild(instance, db, table)
    rebuild_alter = _build_rebuild_alter_clause(table_info)

    # 4. 写 task（直接入队，queue 自动推进）
    # 同表已有 running/cut_over 任务时，本 task 进入 queued 状态等前序完成
    task = DdlGhostTask.objects.create(
        workflow=None,           # rebuild 不挂工单
        task_type="rebuild",
        db_name=db,
        table_name=table,
        target_table=f"{db}.{table}",
        instance=instance,        # CUSTOM: rebuild 任务必填 instance（gh-ost 连接凭据源）
        enabled=True,
        status="queued",
        created_by=request.user.username,
        max_load_threads_running=30,
        timeout_seconds=7200,
        # 8/13 拍板: 5 字段记录"原表属性" + rebuild 用了什么 alter
        # 8/25 简化: alter 只用 ENGINE=InnoDB, 但其他 4 字段仍存原表属性
        rebuilt_charset=table_info["charset"],
        rebuilt_row_format=table_info["row_format"],
        rebuilt_collation=table_info["collation"],
        rebuilt_alter_full=rebuild_alter,
    )
    logger.info(
        "rebuild task created: task_id=%s db=%s table=%s user=%s alter=%s",
        task.id, db, table, request.user.username, rebuild_alter,
    )

    # 4. 调 queue 推进 —— 如果同表无 running 任务，本 task 立即启动；否则排队等
    from .services.queue import get_queue_position, try_advance_queue
    queue_pos_before = get_queue_position(task)
    advanced = try_advance_queue(db, table)
    # 重新读 task 拿最新 status（queue 推进会改 status / ghost_pid / started_at）
    task.refresh_from_db()
    if advanced is None:
        # queue 空，理论上不可能（本 task 刚 create），但兜底
        return JsonResponse({"ok": False, "error": "queue 推进异常，请联系 DBA"}, status=500)
    if task.id != advanced.id:
        # 推进的是别人（前面有任务），本 task 排队
        return JsonResponse({
            "ok": True,
            "task_id": task.id,
            "status": task.status,
            "queue_position": queue_pos_before,
            "target_table": task.target_table,
            "advanced_task_id": advanced.id,
            "msg": f"已入队，前面 task #{advanced.id} 在执行",
        })

    # 5. 本 task 已被 queue 推进，PID 写好，poller 启了
    logger.info(
        "rebuild task started: task_id=%s pid=%s target=%s user=%s",
        task.id, task.ghost_pid, task.target_table, request.user.username,
    )
    return JsonResponse({
        "ok": True,
        "task_id": task.id,
        "status": task.status,
        "pid": task.ghost_pid,
        "target_table": task.target_table,
    })


# ===========================================================================
# CUSTOM-MODIFIED: v0.4.5-alpha 视图 —— rebuild 进度面板 + 状态查询 @ 2026-08-06 @ mavis
# ===========================================================================

@login_required
@require_GET
## CUSTOM-MODIFIED: v0.3.0-beta 前端 UI 集成 —— 允许 rebuild progress 页被 iframe 嵌入
## @ 2026-08-10 @ mavis
@xframe_options_exempt
def rebuild_progress_page(request: HttpRequest, task_id: int) -> HttpResponse:
    """渲染 rebuild 进度面板（admin 内部可访问）。

    模板路径:``sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/progress_rebuild.html``

    权限 (8/25 16:09 改 perm 守卫, 跟 rebuild_select_page 一致):
        需 ``ddl_gh_ost.view_ddlghosttask_rebuild`` perm, 没 perm 返 403 HTML 错误页
        (跟 admin_list 一致, render 端点用 raise PermissionDenied 即可)
    """
    # 8/25 加 perm 守卫
    if not request.user.has_perm("ddl_gh_ost.view_ddlghosttask_rebuild"):
        raise PermissionDenied(
            "您没有查看 gh-ost 任务进度的权限, 请联系 DBA 在 admin 后台 "
            "/admin/auth/group/ 权限组中分配 'Can view gh-ost 碎片回收'。"
        )
    task = get_object_or_404(DdlGhostTask, pk=task_id, task_type="rebuild")
    return render(request, "ddl_gh_ost/progress_rebuild.html", {
        "task": task,
    })


# ===========================================================================
# CUSTOM-MODIFIED: 碎片回收进度页的「占位页」+ 轮询端点 @ 2026-12-15 @ mavis
# 关联: docs/changelogs/2026-12-15_gh-ost-rebuild-progress-new-tab.md
#
# 为什么需要这两个端点:
#   选表页点「开始回收」时 task_id 还没拿到, 但 window.open 必须在**用户手势的
#   同步上下文**里调 (异步回调里调会被弹窗拦截器吞掉) -> 只能先开一个占位页。
#   而部分宿主 (Electron 内置浏览器) 的 window.open **返回 null**: 标签页被宿主
#   自己开出来了, 但页面拿不到那个窗口的句柄, 事后改它的 location 改不动
#   (134 dev 浏览器实测: 新标签页停在占位页, 进度页没跳过去)。
#   => 让占位页**自己**轮询找到刚建的 task, 再自己跳到进度页 —— 与宿主无关。
# ===========================================================================


@login_required
@require_GET
def rebuild_progress_pending(request: HttpRequest) -> HttpResponse:
    """碎片回收进度页的**占位页** —— 新标签页先开这个, 找到新 task 后自动跳进度页。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_gh-ost-rebuild-progress-new-tab.md
    ##
    ## 权限: 需 ``ddl_gh_ost.view_ddlghosttask_rebuild`` (跟 rebuild_select_page 一致)
    """
    if not request.user.has_perm("ddl_gh_ost.view_ddlghosttask_rebuild"):
        raise PermissionDenied(
            "您没有查看 gh-ost 任务进度的权限, 请联系 DBA 在 admin 后台 "
            "/admin/auth/group/ 权限组中分配 'Can view gh-ost 碎片回收'。"
        )
    # 回看 10s: 占位页的渲染可能比 task 创建晚 (浏览器加载延迟), 留足余量,
    # 同时避免把「上一次触发」的旧 task 当成本次。
    since = timezone.now() - timedelta(seconds=10)
    ## CUSTOM-MODIFIED: 2026-12-16 @ mavis
    ## 关联: docs/changelogs/2026-12-16_gh-ost-rebuild-batch-progress.md
    ## count = 本次勾选了几张表 (点按钮时选表页就知道) -> 占位页据此决定
    ##   跳「单 task 进度页」还是「批次进度页」。
    raw_count = (request.GET.get("count") or "").strip()
    count = int(raw_count) if raw_count.isdigit() else 0
    return render(request, "ddl_gh_ost/progress_rebuild_pending.html", {
        "since": since.isoformat(),
        "count": count,
    })


@login_required
@require_GET
def rebuild_pending_status(request: HttpRequest) -> JsonResponse:
    """占位页轮询端点 —— 找「刚建的」碎片回收 task。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_gh-ost-rebuild-progress-new-tab.md
    ##
    ## 入参:
    ##     GET /gh_ost/rebuild/pending_status/?since=<ISO8601>
    ##
    ## 返回:
    ##     {"ok": true, "pending": true}                     还没建出 task
    ##     {"ok": true, "pending": false, "task_id": N, ...} 找到了 -> 前端跳转
    """
    if not request.user.has_perm("ddl_gh_ost.view_ddlghosttask_rebuild"):
        return JsonResponse(
            {
                "ok": False,
                "error": (
                    "您没有查看 gh-ost 任务进度的权限, 请联系 DBA 在 admin 后台 "
                    "/admin/auth/group/ 权限组中分配 'Can view gh-ost 碎片回收'。"
                ),
            },
            status=403,
        )
    raw = (request.GET.get("since") or "").strip()
    since = parse_datetime(raw) if raw else None
    if since is None:
        since = timezone.now() - timedelta(seconds=10)
    elif settings.USE_TZ:
        if timezone.is_naive(since):
            since = timezone.make_aware(since, timezone.get_current_timezone())
    elif timezone.is_aware(since):
        # ★ 项目 USE_TZ=False —— MySQL 后端不接受 aware datetime, 统一转成 naive 本地时间
        since = timezone.make_naive(since, timezone.get_current_timezone())

    qs = DdlGhostTask.objects.filter(task_type="rebuild", created_at__gte=since)
    # 优先本人提交的; 本人没有就退回全量 (兼容 created_by 为空的老数据)
    ## CUSTOM-MODIFIED: 2026-12-16 @ mavis
    ## 关联: docs/changelogs/2026-12-16_gh-ost-rebuild-batch-progress.md
    ## ★ 原来只返回**一个** task (order_by("-id").first()) -> 批量提交时, 占位页只跟踪
    ##   批次里**最早创建**的那个 (往往是小表, 几秒就完成) -> 页面上写「100% 成功」,
    ##   而批次里真正耗时的大表还在跑。
    ##   生产现场 (2026-12-16): 一次勾 10 张表 -> #104 (221 行) 已成功,
    ##   #112 (954 万行) 还在 copying 85%, 而新标签页停在 #104 的「成功」上。
    ## 现在返回**整批** ids -> 占位页/批次页拿得到全部。
    tasks = list(qs.filter(created_by=request.user.username).order_by("id"))
    if not tasks:
        tasks = list(qs.order_by("id"))
    if not tasks:
        return JsonResponse({"ok": True, "pending": True})
    latest = tasks[-1]
    return JsonResponse({
        "ok": True,
        "pending": False,
        "task_id": latest.id,
        "task_ids": [t.id for t in tasks],
        "count": len(tasks),
        "status": latest.status,
        "target_table": latest.target_table,
    })


@login_required
@require_GET
def rebuild_batch_status(request: HttpRequest) -> JsonResponse:
    """批量进度查询 —— 一次拿 N 个碎片回收 task 的状态。

    ## CUSTOM-MODIFIED: 2026-12-16 @ mavis
    ## 关联: docs/changelogs/2026-12-16_gh-ost-rebuild-batch-progress.md
    ##
    ## 为什么单独开一个端点: 批次进度页每 3s 要刷新 N 个 task 的状态,
    ##   逐个打 /status/<id>/ 就是 N 个请求 -> 这里**一次请求**返回全部。
    ##
    ## 入参:
    ##     GET /gh_ost/rebuild/batch_status/?ids=104,105,106
    ##
    ## 可见性: 与任务管理页同一口径 —— 非 DBA 只能看**自己提交**的 task。
    """
    if not request.user.has_perm("ddl_gh_ost.view_ddlghosttask_rebuild"):
        return JsonResponse(
            {
                "ok": False,
                "error": (
                    "您没有查看 gh-ost 任务进度的权限, 请联系 DBA 在 admin 后台 "
                    "/admin/auth/group/ 权限组中分配 'Can view gh-ost 碎片回收'。"
                ),
            },
            status=403,
        )
    ids = []
    for part in (request.GET.get("ids") or "").split(","):
        part = part.strip()
        if part.isdigit():
            ids.append(int(part))
    ids = ids[:100]
    if not ids:
        return JsonResponse({"ok": True, "tasks": []})
    qs = DdlGhostTask.objects.filter(task_type="rebuild", id__in=ids)
    if not _is_admin_or_dba(request.user):
        qs = qs.filter(created_by=request.user.username)
    found = {t.id: t for t in qs}
    tasks = []
    for tid in ids:
        t = found.get(tid)
        if t is None:
            tasks.append({"id": tid, "status": "missing", "pct": 0})
            continue
        tasks.append({
            "id": t.id,
            "target_table": t.target_table,
            "status": t.status,
            "status_display": t.get_status_display(),
            "current_stage": t.current_stage,
            "pct": t.progress_pct,
            "rows_copied": t.progress_rows_copied,
            "rows_total": t.progress_rows_total,
            "speed": t.progress_speed_rows_per_sec,
            "eta_seconds": t.progress_eta_seconds,
            "error_message": t.error_message,
        })
    return JsonResponse({"ok": True, "tasks": tasks})


@login_required
@require_GET
def rebuild_progress_batch(request: HttpRequest) -> HttpResponse:
    """碎片回收**批次**进度页 —— 一次提交 N 张表时看整批。

    ## CUSTOM-MODIFIED: 2026-12-16 @ mavis
    ## 关联: docs/changelogs/2026-12-16_gh-ost-rebuild-batch-progress.md
    ##
    ## 生产现场 (2026-12-16): 一次勾 10 张表, 新标签页跳到 #104 的进度页显示
    ## 「100% 成功 / 迁移完成」, 而 #112 (954 万行) 还在 copying 85% ——
    ## 页面上完全看不出「这只是 10 个里的第 1 个」。批次页把整批列出来并给汇总。
    ##
    ## 入参:
    ##     GET /gh_ost/rebuild/progress/batch/?ids=104,105,...&since=<ISO>&count=10
    ##   ids   —— 已知 task id (逗号分隔)
    ##   since —— 批次起点 (ISO8601), 用来**追加**还没创建出来的 task
    ##   count —— 期望的 task 数 (勾了几张表)
    """
    if not request.user.has_perm("ddl_gh_ost.view_ddlghosttask_rebuild"):
        raise PermissionDenied(
            "您没有查看 gh-ost 任务进度的权限, 请联系 DBA 在 admin 后台 "
            "/admin/auth/group/ 权限组中分配 'Can view gh-ost 碎片回收'。"
        )
    ids = []
    for part in (request.GET.get("ids") or "").split(","):
        part = part.strip()
        if part.isdigit():
            ids.append(int(part))
    ids = ids[:100]
    since = (request.GET.get("since") or "").strip()
    raw_count = (request.GET.get("count") or "").strip()
    count = int(raw_count) if raw_count.isdigit() else 0
    return render(request, "ddl_gh_ost/progress_rebuild_batch.html", {
        "ids": ids,
        "since": since,
        "count": count,
    })

@login_required
@require_GET
def rebuild_status(request: HttpRequest, task_id: int) -> JsonResponse:
    """rebuild 任务进度查询（前端 polling 3s 一次，复用 ghost status 字段）。

    权限 (8/25 16:09 加 perm 守卫, 8/26 22:16 拆 perm 独立分配):
        需 ``ddl_gh_ost.view_ddlghosttask_rebuild`` perm, 没 perm 返 403 JSON
        (AJAX polling 端点必须返 JSON, 不能 raise, 8/13 教训)

    入参:
        GET /gh_ost/rebuild/status/<task_id>/

    返回:
        与 ghost status 端点相同字段（pct / rows / speed / eta / threads_running / message 等）
    """
    # 8/25 加 perm 守卫 (status 是 AJAX polling 端点, 返 JSON 不用 raise)
    if not request.user.has_perm("ddl_gh_ost.view_ddlghosttask_rebuild"):
        return JsonResponse(
            {
                "ok": False,
                "error": (
                    "您没有查看 gh-ost 任务状态的权限, 请联系 DBA 在 admin 后台 "
                    "/admin/auth/group/ 权限组中分配 'Can view gh-ost 碎片回收'。"
                ),
            },
            status=403,
        )
    task = DdlGhostTask.objects.filter(pk=task_id, task_type="rebuild").first()
    if not task:
        return JsonResponse({"ok": False, "error": "rebuild task 不存在"}, status=404)
    return JsonResponse({
        "ok": True,
        "task_id": task.id,
        "task_type": task.task_type,
        "target_table": task.target_table,
        "status": task.status,
        "current_stage": task.current_stage,
        "progress": {
            "pct": task.progress_pct,
            "rows_copied": task.progress_rows_copied,
            "rows_total": task.progress_rows_total,
            "speed": task.progress_speed_rows_per_sec,
            "eta_seconds": task.progress_eta_seconds,
            "threads_running": task.progress_threads_running,
            "message": task.progress_message,
        },
        "last_heartbeat_at": (
            task.last_heartbeat_at.isoformat() if task.last_heartbeat_at else None
        ),
        "started_at": task.started_at.isoformat() if task.started_at else None,
        "finished_at": task.finished_at.isoformat() if task.finished_at else None,
        "duration_seconds": task.duration_seconds,
        "stderr_tail": task.stderr_tail[-2000:],
        "error_message": task.error_message,
    })


# ===========================================================================
# CUSTOM-MODIFIED: gh-ost 任务管理列表页 @ 2026-08-12 @ mavis
# 关联设计: docs/designs/2026-08-05_gh-ost-product-design.html v0.3.0 §"DBA admin 列表页"
# 业务背景: Django admin 后台有 ext_ddl_ghost_task, 但 DBA 不知道去 admin 后台翻。
#           这是一个独立的产品级页面, 挂在 Archery 主菜单, 列表 + 状态统计 + 取消/重试/回滚 一站式。
# 关联 changelog: docs/changelogs/2026-08-12_gh-ost-task-list-page.md
# ===========================================================================

@login_required
@require_GET
def admin_list(request: HttpRequest) -> HttpResponse:
    """gh-ost 任务管理列表页 (DBA 运维入口).

    URL: GET /gh_ost/admin_list/
    权限: 需 ``ddl_gh_ost.view_ddlghosttask`` 权限 (Django admin 自动注册的标准 perm)。
          superuser 自动通过。DBA 在 admin 后台 ``/admin/auth/group/`` 给目标组
          勾上"Can view gh-ost 任务"即可分配, 无需改代码 / 无需 migration。
          没有 perm 的用户: 菜单不显示 + 直接访问 URL 返回 403。

    可见性 (C 方案延伸, 2026-08-13):
      - ``is_superuser`` 或属于 ``DBA / DBA组长`` 组 → 看全量 (运维视角)
      - 其他有 perm 的用户 (RD 组长 / 高级 RD 等) → 只看自己提交的 task
        (走 ``workflow__engineer == request.user.username`` 过滤)
      - 4 张状态统计卡跟随列表范围 (DBA 看全量, RD 看自己的)

    Query params:
        - task_type: "ghost" | "rebuild" | "" (全部)
        - status: "active" | "success" | "failed" | "cancelled" | "" (全部)
        - q: 关键字 (工单名 / db.表)
    """
    from django.db.models import Q  # 局部 import 避免顶层污染

    # 0. perm 守卫 (跟其他 SQL 页面一致, 可在 admin 后台分配)
    if not request.user.has_perm("ddl_gh_ost.view_ddlghosttask"):
        logger.warning(
            "用户 %s 访问 /gh_ost/admin_list/ 被拒: 无 view_ddlghosttask 权限",
            request.user.username,
        )
        raise PermissionDenied("您没有查看 gh-ost 任务管理列表的权限, 请联系 DBA 在 admin 后台权限组中分配。")

    # 0.5 角色判定 (DBA 视角 vs 提交人视角)
    is_admin_or_dba = _is_admin_or_dba(request.user)
    # 0.6 操作权判定 (D38 续 5: 审批人组只看不能操作)
    can_operate = _can_operate_gh_ost(request.user)

    # 1. 拿筛选参数
    filter_type = request.GET.get("task_type", "").strip()
    filter_status = request.GET.get("status", "").strip()
    filter_q = request.GET.get("q", "").strip()

    # 2. 构造 query
    qs = DdlGhostTask.objects.select_related("workflow", "workflow__instance").order_by("-id")

    if filter_type in ("ghost", "rebuild"):
        qs = qs.filter(task_type=filter_type)

    # status 状态筛选 (active 是多个 in 查询)
    if filter_status == "active":
        qs = qs.filter(status__in=("pending", "precheck_failed", "queued", "running", "cut_over", "connecting", "copying"))
    elif filter_status in ("success", "failed", "cancelled"):
        qs = qs.filter(status=filter_status)

    # 关键字搜索
    if filter_q:
        qs = qs.filter(
            Q(workflow__workflow_name__icontains=filter_q)
            | Q(workflow__db_name__icontains=filter_q)
            | Q(target_table__icontains=filter_q)
        )

    # 2.5 提交人过滤 (C 方案延伸: 非 DBA 视角只看自己)
    #    ghost 场景 task.workflow 有 engineer; rebuild 场景 workflow=NULL,
    #    对 RD 来说 rebuild 看不到任何 task (他本来也不该管 rebuild)。
    if not is_admin_or_dba:
        qs = qs.filter(workflow__engineer=request.user.username)

    # 3. 拿全部 (生产场景 task 量不大, 一次性渲染简单, 真多了再分页)
    tasks = list(qs[:200])  # 限 200 防爆

    # 4. 状态统计 (DBA 看全量, RD 看自己的 — 跟列表范围一致)
    stat_qs = DdlGhostTask.objects.all()
    if not is_admin_or_dba:
        stat_qs = stat_qs.filter(workflow__engineer=request.user.username)
    all_count = stat_qs.count()
    active_count = stat_qs.filter(
        status__in=("pending", "precheck_failed", "queued", "running", "cut_over", "connecting", "copying")
    ).count()
    success_count = stat_qs.filter(status="success").count()
    failed_count = stat_qs.filter(status__in=("failed", "rolled_back")).count()

    return render(request, "ddl_gh_ost/task_list.html", {
        "tasks": tasks,
        "total": all_count,
        "active_count": active_count,
        "success_count": success_count,
        "failed_count": failed_count,
        "filter_type": filter_type,
        "filter_status": filter_status,
        "filter_q": filter_q,
        "is_admin_or_dba": is_admin_or_dba,
        "can_operate": can_operate,  # D38 续 5: cancel/retry/rollback 按钮判定
    })


# ===========================================================================
# CUSTOM-MODIFIED: 任务列表页可见性角色判定 @ 2026-08-13 @ mavis
# 关联: docs/changelogs/2026-08-13_gh-ost-admin-list-scope.md
# 业务: DBA 视角看全量, 普通用户 (RD 等) 只看自己提交的 task。
#       替代 hardcode `is_superuser`, 走 group name 白名单 (DBA / DBA组长),
#       跟 Archery 上游 workflow_audit_setting 审批组命名保持一致。
# ===========================================================================
def _is_admin_or_dba(user) -> bool:
    """判定用户是否"运维视角" — 看 gh-ost 任务全量。

    True:  superuser 或属于 ``DBA`` / ``DBA组长`` / ``审批人`` 组 → 看全量
    False: 其他用户 → 只看自己提交的 task (workflow.engineer == user.username)

    设计原因: Archery 上游没有统一的 "is_dba" 字段, 审批组 (workflow_audit_setting)
    用 group.id 配, 这里走 group.name 简单白名单。后续若需要更细粒度 (按部门),
    改这里 + task_list.html 头部提示即可, 不影响 perm 守卫。

    2026-09-07 加 "审批人" 组白名单 @ mavis: 副总/总监/经理 等非 DBA 审批人
    需要看全量 gh-ost 任务列表做审批, 但不应该继承 DBA 组长整套权限
    (审批流 / rebuild 触发 / 选表页等). 单独建 "审批人" 组解耦.
    """
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return user.groups.filter(name__in=("DBA", "DBA组长", "审批人")).exists()


# ===========================================================================
# CUSTOM-MODIFIED: 任务列表页"操作"角色判定 @ 2026-09-09 @ mavis (D38 续 5)
# 关联: docs/changelogs/2026-09-09_ddl-sync-w2-d38-续5-审批人组只读.md
# 业务: D35 9/7 拍板"审批人"组只用来"看全量"审批, 不应该有 cancel/retry/rollback
#       等高危操作权 (9/9 14:42 业务方反馈: 审批人 lisp 看到了"回滚"按钮, 期望只读).
# 修法: 加 can_operate helper, 比 is_admin_or_dba 严格, **不含审批人组**:
#       can_operate = superuser / DBA / DBA组长 (DBA 真正有运维操作权)
#       审批人组 = 跟 _is_admin_or_dba 一样能看全量, 但 can_operate=False
#       模板里 cancel/retry/rollback 按钮从 `is_admin_or_dba` 改成 `can_operate`
# ===========================================================================
def _can_operate_gh_ost(user) -> bool:
    """判定用户是否能"操作" gh-ost 任务 (cancel/retry/rollback).

    True:  superuser 或属于 ``DBA`` / ``DBA组长`` 组 → 能 cancel/retry/rollback
    False: 其他用户 (含 ``审批人`` 组 / RD 等) → 只能看, 不能操作

    设计原因: 跟 _is_admin_or_dba 区分. 审批人组 (副总/总监/经理) 只用来"看全量"
    做审批, 不应该有 cancel/retry/rollback 高危操作权. 单独 helper 解耦.

    跟 _is_admin_or_dba 的差别: 审批人组 True (能看) / False (不能操作).
    """
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return user.groups.filter(name__in=("DBA", "DBA组长")).exists()


# ===========================================================================
# CUSTOM-MODIFIED: v0.4.5 选表页面 (DBA 主动重建入口) @ 2026-08-25 @ mavis
# 关联设计: docs/designs/2026-08-13_v0405-ghost-rebuild-design.md §6.3
# 业务背景:
#   设计稿 §6.3 计划建一个"DBA 选表页面" — 业务前端 3 步流程 (选 instance → 看 top
#   碎片表 → 点开始)。原计划 8/12 写但被 gh-ost 任务管理列表页 + 字段 diff 等优先级
#   挤掉, 8/13 v0.4.5 拍板 3 决策时只补了 admin 后台 batch_rebuild action (方案 A),
#   独立选表页面 (方案 B) 留到 8/25 补。
#   8/25 用户拍板走方案 B: 不进 admin 后台, 主菜单入口一气呵成。
#
# 流程:
#   1. GET /gh_ost/rebuild/select/  → 渲染 select.html, 传可用 instance 列表
#   2. 前端选 instance → AJAX GET /gh_ost/rebuild/list/?instance_id=N 拿 top 表
#   3. 前端勾表 + 点开始 → AJAX POST /gh_ost/rebuild/start/ 触发
#   4. 拿到 task_id → 跳 /gh_ost/rebuild/progress/<task_id>/ 看 polling
# ===========================================================================

@ensure_csrf_cookie
@login_required
@require_GET
def rebuild_select_page(request: HttpRequest) -> HttpResponse:
    """DBA 选表页面 —— 业务前端入口（不走 admin 后台）。

    URL: GET /gh_ost/rebuild/select/

    ## CUSTOM-MODIFIED: 2026-12-16 @ mavis
    ## 关联: docs/changelogs/2026-12-16_gh-ost-rebuild-select-csrf-cookie.md
    ##
    ## ★ 本页的 JS 用 `getCookie('csrftoken')` 当 X-CSRFToken 提交 rebuild/start/,
    ##   但**本页自己从不种 csrftoken cookie** (base.html / 本模板都没有
    ##   {% csrf_token %}, 响应头里也没有 Set-Cookie: csrftoken)。
    ##   => 依赖用户碰巧访问过别的带 csrf_token 表单的页面 (登录页 / SQL 审核页)。
    ##   => 新会话 / 清过 cookie 的浏览器直接打开本页提交 -> Django 403
    ##      "CSRF cookie not set" -> 前端只显示「网络错误: Unexpected token '<'」。
    ##   加 @ensure_csrf_cookie 让本页自己种下 cookie, 不再靠运气。
    
    权限 (8/25 16:09 用户拍板改 perm 守卫, 跟 admin_list 一致):
        需 ``ddl_gh_ost.view_ddlghosttask`` perm (Django admin 自动注册的标准 perm)。
        superuser 自动通过。DBA 在 admin 后台 ``/admin/auth/group/`` 给目标组
        勾上 "Can view gh-ost 任务" 即可分配, 无需改代码 / 无需 migration。
        没有 perm 的用户: 菜单不显示 + 直接访问 URL 返回 403。

    设计原因 (8/25 拍板, 跟 admin_list 守卫统一):
        - 之前用 _is_admin_or_dba group 守卫 (写死 DBA/DBA组长), 不可分配
        - 改为 perm 后, 4 个端点 (rebuild_select/list/status/progress) 用 view 守卫,
          rebuild_start 用 add 守卫 (触发动作更严)
        - 110 prod 默认所有 group 都没 perm, RD 默认 403 (跟现状一致)
        - DBA 想临时给运维负责人开放, admin 后台勾 perm 即可, 不需要改代码

    模板: ddl_gh_ost/rebuild_select.html (Element UI + 3 步流程)

    关联 changelog: docs/changelogs/2026-08-25_v0405-rebuild-perm-guard.md
    """
    # 0. perm 守卫 (跟 admin_list 一致, 可在 admin 后台分配)
    if not request.user.has_perm("ddl_gh_ost.view_ddlghosttask_rebuild"):
        logger.warning(
            "用户 %s 访问 /gh_ost/rebuild/select/ 被拒: 无 view_ddlghosttask_rebuild 权限",
            request.user.username,
        )
        raise PermissionDenied(
            "您没有访问碎片回收页面的权限, 请联系 DBA 在 admin 后台 "
            "/admin/auth/group/ 权限组中分配 'Can view gh-ost 碎片回收'。"
        )

    # 1. 拿所有 instance 列表, 按 instance_name 排序
    #    设计: 跟 admin_list 一致, 列所有 instance, 不按用户过滤
    #    (DBA 一般有所有 instance 凭据, 走 _get_creds 内部 .env 兜底)
    instances = list(
        Instance.objects.all().order_by("instance_name")
    )

    # 2. 当前 instance_id (URL ?instance_id=N, 用来刷新页面时保留选中)
    try:
        current_instance_id = int(request.GET.get("instance_id", "0") or "0")
    except (TypeError, ValueError):
        current_instance_id = 0

    return render(request, "ddl_gh_ost/rebuild_select.html", {
        "instances": instances,
        "current_instance_id": current_instance_id,
    })


# ===========================================================================
# CUSTOM-MODIFIED: gh-ost 任务运维操作 perm 守卫 (change_ddlghosttask) @ 2026-08-13 @ mavis
# 关联: docs/changelogs/2026-08-13_gh-ost-action-endpoint-perm.md
# 业务: cancel / retry / rollback 3 个端点统一加 perm 守卫, 跟 view_ddlghosttask 同样套路。
#       0 DB 改动, DBA 在 admin 后台勾选 "Can change gh-ost 任务" 即生效。
# ===========================================================================
def _require_change_perm(request, action: str = ""):
    """gh-ost 任务运维操作端点统一 perm 守卫。

    调用方: ``start`` / ``cancel`` / ``retry`` / ``rollback`` 4 端点, 任何登录用户都能访问
            但需要 ``ddl_gh_ost.change_ddlghosttask`` 权限才能执行。

    ## CUSTOM-MODIFIED: 改 return JsonResponse (status=403) 替代 raise PermissionDenied @ 2026-08-13 @ mavis
    ## 关联: docs/changelogs/2026-08-13_gh-ost-action-endpoint-perm.md (后续)
    ## 业务: progress.html 进度面板"启动 gh-ost" / "取消迁移" 按钮 AJAX 调端点。
    ##      RD 没 perm 时, raise PermissionDenied → Django middleware 返 403 HTML 错误页,
    ##      前端 alert() 弹了整页 HTML 源码 ("<!DOCTYPE html>...") 而不是 JSON 错误。
    ##      改成返 JsonResponse 让前端 alert 看到结构化错误信息。

    行为: 没 perm → 返 ``JsonResponse({"ok": False, "error": "..."}, status=403)``
          有 perm → 返 ``None``, 调用方继续执行。

    Returns:
        None: 有 perm, 调用方继续
        JsonResponse (status=403): 没 perm, 调用方直接 return

    Args:
        request: Django request
        action: 端点动作名 (start / cancel / retry / rollback), 仅用于日志记录

    设计原因:
      - 跟 view_ddlghosttask 同样套路, admin 后台 4 个标准 perm 自动注册 (view/add/change/delete)
      - 0 DB 改动, DBA 在 admin 后台 /admin/auth/group/<id>/change/ 勾选即生效
      - superuser 自动通过 (Django has_perm 对 is_superuser 永远 True)
      - 不写死 group name, 跟 view 守卫保持一致 (避免产品混淆)

    与 _is_admin_or_dba 的区别:
      - _is_admin_or_dba: 前端列表页"看全量 vs 看自己" 的角色判定, 跟 group 绑定
      - _require_change_perm: 端点硬墙, 跟 perm 绑定
      - 两者解耦: 列表页可以按角色给某些人看全量, 但端点永远需要 perm
    """
    if not request.user.has_perm("ddl_gh_ost.change_ddlghosttask"):
        logger.warning(
            "用户 %s 访问 gh-ost %s 端点被拒: 无 change_ddlghosttask 权限",
            request.user.username, action or "unknown",
        )
        return JsonResponse(
            {
                "ok": False,
                "error": (
                    f"您没有 gh-ost 任务 {action} 权限。"
                    "请联系 DBA 在 admin 后台 /admin/auth/group/ 权限组中分配 \"Can change gh-ost 任务\"。"
                ),
            },
            status=403,
        )
    return None


# ===========================================================================
# CUSTOM-MODIFIED: v0.4.5 拍板 3 决策改 ENGINE+ROW_FORMAT+CHARSET @ 2026-08-13 @ mavis
# 关联: docs/changelogs/2026-08-13_v0405-rebuilt-fields.md
#       docs/designs/2026-08-13_v0405-ghost-rebuild-design.md §4
# 业务: rebuild 任务触发时查 information_schema.tables 拿原表属性,
#       拼 ENGINE+ROW_FORMAT+CHARSET+COLLATION 形式的 alter (3 层防护确保
#       5.7 触发物理重写, 字符集不漂, COMMENT 业务描述保留).
#
# 8/25 16:55 用户拍板回滚方案 C (改字符集), 因 8.0.22 改 CHARSET 也走 INSTANT
# 跳过, 改碎片率算法 (用 INNODB_TABLESPACES.FILE_SIZE) 才能让 DBA 看到真实碎片率.
# 关联: docs/changelogs/2026-08-25_v0405-fragmentation-algorithm-fix.md
# ===========================================================================
def _fetch_table_info_for_rebuild(instance, db_name: str, table_name: str) -> dict:
    """rebuild 场景专用: 查 information_schema.tables 拿原表 ENGINE/ROW_FORMAT/CHARSET/COLLATION.

    Returns:
        {
            "engine": "InnoDB",
            "row_format": "Dynamic",
            "charset": "utf8mb4",                  # 从 TABLE_COLLATION 解析
            "collation": "utf8mb4_general_ci",
        }

    Raises:
        TableNotExistForRebuildError: 表不存在
    """
    import pymysql
    user, password = (
        instance.get_username_password()
        if hasattr(instance, "get_username_password")
        else (instance.user, instance.password)
    )
    conn = pymysql.connect(
        host=instance.host, port=instance.port, user=user, password=password,
        database=db_name, connect_timeout=5, autocommit=True,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT ENGINE, ROW_FORMAT, TABLE_COLLATION "
                "FROM information_schema.tables "
                "WHERE table_schema=%s AND table_name=%s",
                (db_name, table_name),
            )
            row = cur.fetchone()
            if not row:
                raise TableNotExistForRebuildError(
                    f"表 {db_name}.{table_name} 不存在或无权限"
                )
            engine, row_format, collation = row
            # 从 TABLE_COLLATION 提取 charset
            # utf8mb4_general_ci → utf8mb4
            # utf8mb4_bin → utf8mb4
            # latin1_swedish_ci → latin1
            charset = collation.split("_")[0] if "_" in collation else collation
            return {
                "engine": engine,
                "row_format": row_format,
                "charset": charset,
                "collation": collation,
            }
    finally:
        conn.close()


def _build_rebuild_alter_clause(table_info: dict) -> str:
    """rebuild 场景的 alter 子句 (8/25 17:30 简化版, 8/13 拍板 3 层防护 → 1 层).

    ## 简化背景 (8/25 17:30 用户拍板)
    8/13 拍板是 3 层防护 (ENGINE+ROW_FORMAT+CHARSET) 当时以为能让 8.0 触发物理重写.
    8/25 16:50 调研发现 8.0.22 4 种 alter 全 no-op (8.0 INSTANT 优化):
      - ENGINE 改自己 → INSTANT 跳过
      - ROW_FORMAT 改自己 → INPLACE 跳过
      - CHARSET/COLLATION 改自己 → INPLACE/INSTANT 跳过
      - OPTIMIZE TABLE 默认 ALGORITHM=DEFAULT (INSTANT no-op)
    也就是说 8.0.22 加 ROW_FORMAT/CHARSET 也不会真重写, 反而在 5.7 走 COPY 触发整表
    重写时让 gh-ost alter 子句变复杂, 没价值.

    ## 简化方案
    直接 `ALTER TABLE t ENGINE=InnoDB;` (8/25 17:30 用户拍板):
      - **5.7.44**: 改 ENGINE 改自己走 **COPY 触发整表物理重写**, ibd 真收缩 ✓
      - **8.0.22**: 改 ENGINE 改自己走 INSTANT 跳过, **不重写** (架构性限制, 接受)
      - **业务**: 110 prod (5.7) 真 work, DBA 推完后跑 rebuild 看到 ibd 真收缩

    ## 0 风险点 (5.7 行为)
    1. ENGINE 改 InnoDB (原表就是 InnoDB, 但 5.7 走 COPY 触发整表重写)
    2. 不动 ROW_FORMAT (5.7 也会触发 COPY, 但用户拍板不需要)
    3. 不动 CHARSET/COLLATION (0 风险飘字符集)
    4. **不动 COMMENT** (业务描述保留, 8/13 决策 1 的核心)

    ## 9 月 5.7→8.0 升级后
    8.0.22 + gh-ost rebuild 不能清 ibd 真实碎片 (INSTANT no-op), 需架构性修法:
      - 方案 a: gh-ost cut-over 强制 ALGORITHM=COPY (改 gh-ost, 跨工具, 需立项)
      - 方案 b: 不用 gh-ost, 直接 ALTER TABLE ... ENGINE=InnoDB, ALGORITHM=COPY (锁表)
      - 方案 c: 5.7 继续用, 8.0 走 gh-ost + DBA 手动验证 (现状)
    不在 8/27 推 110 范围, 9 月升级前再拍.

    ## 关联
    - 8/13 拍板 3 决策: docs/changelogs/2026-08-13_v0405-rebuilt-fields.md
    - 8/25 16:55 撤方案 C 改字符集: docs/changelogs/2026-08-25_v0405-fragmentation-algorithm-fix.md
    - 8/25 17:30 简化到 1 层防护: docs/changelogs/2026-08-25_v0405-rebuild-8p0-instant-caveat.md
    - 推 110 主手册: docs/runbooks/2026-08-27_push-v030-execution-manual.md §1.4
    """
    # 8/25 17:30 简化: 只返 ENGINE=InnoDB, 不带 ROW_FORMAT/CHARSET/COLLATION
    return f"ENGINE={table_info['engine']}"


class TableNotExistForRebuildError(Exception):
    """rebuild 目标表不存在."""
    pass


# ===========================================================================
# CUSTOM-MODIFIED: v0.3.x 字段 diff 端点 @ 2026-08-12 @ mavis
# 关联: docs/designs/2026-08-12_gh-ost-column-diff-mockup.html
# 业务: SQL 检测结果页 / 详情页大表 alert 都调这个端点, 给 8 维字段 diff + 11 条风险规则
# 关联 changelog: docs/changelogs/2026-08-12_gh-ost-column-diff.md
# ===========================================================================

@login_required
@require_POST
def column_diff(request: HttpRequest) -> JsonResponse:
    """字段 diff 端点.

    URL: POST /gh_ost/column_diff/
    入参 (form data 或 JSON body):
        - instance_id: int (Instance.id)
        - db_name: str
        - sql_content: str (通常是一条 ALTER TABLE)
        - table_name: str (可选, 不传从 SQL 解析)

    返回: 见 services.column_diff.column_diff_full 返回结构

    注: 普通 Django WSGIRequest 没有 .data 属性 (那是 DRF 的), 用 getattr 兜底
    """
    # 兼容 form data 和 JSON body
    def _get(key):
        v = request.POST.get(key)
        if v is None:
            v = getattr(request, "data", {}).get(key)
        return v

    try:
        instance_id = int(_get("instance_id"))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "instance_id 必填且为整数"}, status=400)
    db_name = (_get("db_name") or "").strip()
    sql_content = (_get("sql_content") or "").strip()
    table_name = (_get("table_name") or "").strip() or None

    if not db_name or not sql_content:
        return JsonResponse({"ok": False, "error": "db_name 和 sql_content 必填"}, status=400)

    from sql.models import Instance
    try:
        instance = Instance.objects.get(pk=instance_id)
    except Instance.DoesNotExist:
        return JsonResponse({"ok": False, "error": f"instance {instance_id} 不存在"}, status=404)

    from .services.column_diff import column_diff_full
    result = column_diff_full(instance, db_name, sql_content, table_name=table_name)
    return JsonResponse(result)
