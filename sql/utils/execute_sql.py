# -*- coding: UTF-8 -*-
import datetime
import logging
import traceback

from django.db import close_old_connections, connection, transaction
from django_redis import get_redis_connection
from common.utils.const import WorkflowStatus, WorkflowType
from common.config import SysConfig
from sql.engines.models import ReviewResult, ReviewSet
from sql.models import SqlWorkflow
from sql.notify import notify_for_execute, EventType
from sql.utils.workflow_audit import Audit
from sql.engines import get_engine
from sql.offlinedownload import OffLineDownLoad

logger = logging.getLogger("default")


def _check_release_batch_gate(workflow_detail, user=None):
    """上线批次顺序卡点判定（app 未启用 / 判定自身出错时返回 None ⇒ 完全零侵入）。

    ★ **失败即放行（fail-open）**：卡点判定出错时**不拦**正常工单，只记 ERROR 日志。
      真实场景：Phase 4 发了代码但漏了 migrate ⇒ ``release_batch_item`` 表不存在 ⇒
      每次判定都 OperationalError。此时若"失败即拦"，**全平台所有工单都执行不了**；
      失败即放行则行为与改动前完全一致，且日志里有明确痕迹。
      生产上的救火通道另有 ``CUSTOM_RELEASE_BATCH_GATE_ENABLED=false`` 一键旁路。

    ## CUSTOM-MODIFIED: 2026-12-29 带 user（话术点名工单时要按权限打码）@ mavis
    ## 关联变更: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.7
    异步 / 定时任务路径拿不到用户上下文 ⇒ user=None ⇒ 话术里只给工单号（不泄露名称）。
    """
    try:
        from sql.extensions.release_batch.services.gate import check_gate
    except Exception:  # pragma: no cover —— app 未启用
        return None
    try:
        return check_gate(workflow_detail, user)
    except Exception:  # pragma: no cover —— 卡点自身出错不挡工单
        logger.error(
            "上线批次卡点判定异常（已放行）: workflow_id=%s %s",
            getattr(workflow_detail, "id", "?"),
            traceback.format_exc(),
        )
        return None


def _finish_blocked_by_gate(workflow_detail, gate_result):
    """顺序卡点不通过时的收尾（**不 raise**，见设计稿 §4.5）。

    做三件事：
      1. 工单状态 → ``workflow_exception``；
      2. ``SqlWorkflowContent.execute_result`` 写入同样的错误说明 → 详情页可见
         （``SqlWorkflow`` 本身**没有** error_message 列，平台里"执行错误说明"的落点就是它）；
      3. 写一条 Audit 日志（执行结束 / 异常）。

    ★ 为什么不 raise：django-q 任务失败后 ``execute_callback`` 不会回写，
      工单状态会永远停在 ``workflow_timingtask`` ⇒ DBA 看不到任何提示。
    """
    reason = "顺序未满足：" + gate_result.reason
    # 1) 状态 → workflow_exception
    try:
        workflow_detail.status = "workflow_exception"
        workflow_detail.finish_time = datetime.datetime.now()
        workflow_detail.save(update_fields=["status", "finish_time"])
    except Exception:  # pragma: no cover
        logger.error(
            "上线批次被卡：写工单状态失败 workflow_id=%s %s",
            getattr(workflow_detail, "id", "?"),
            traceback.format_exc(),
        )
    # 2) 执行结果 → 详情页可见
    try:
        content = workflow_detail.sqlworkflowcontent
        execute_result = ReviewSet(full_sql=content.sql_content)
        execute_result.rows = [
            ReviewResult(
                stage="Execute blocked",
                errlevel=2,
                stagestatus="顺序未满足，未执行",
                errormessage=reason,
                sql=content.sql_content,
            )
        ]
        content.execute_result = execute_result.json()
        content.save()
    except Exception:  # pragma: no cover
        logger.error(
            "上线批次被卡：写执行结果失败 workflow_id=%s %s",
            getattr(workflow_detail, "id", "?"),
            traceback.format_exc(),
        )
    # 3) Audit 日志
    try:
        audit = Audit.detail_by_workflow_id(
            workflow_id=workflow_detail.id, workflow_type=WorkflowType.SQL_REVIEW
        )
        if audit:
            Audit.add_log(
                audit_id=audit.audit_id,
                operation_type=6,
                operation_type_desc="执行结束",
                operation_info="执行结果：{}".format(reason),
                operator="",
                operator_display="系统",
            )
    except Exception:  # pragma: no cover
        logger.error(
            "上线批次被卡：写工单日志失败 workflow_id=%s %s",
            getattr(workflow_detail, "id", "?"),
            traceback.format_exc(),
        )


def execute(workflow_id, user=None):
    """为延时或异步任务准备的execute, 传入工单ID和执行人信息"""
    # 使用当前读防止重复执行
    with transaction.atomic():
        workflow_detail = SqlWorkflow.objects.select_for_update().get(id=workflow_id)
        # 只有排队中和定时执行的数据才可以继续执行，否则直接抛错
        if workflow_detail.status not in ["workflow_queuing", "workflow_timingtask"]:
            raise Exception("工单状态不正确，禁止执行！")
        ## CUSTOM-MODIFIED: 上线批次顺序卡点 —— 二次防线（定时 / 队列） @ 2026-12-25 @ mavis
        ## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §4.4 / §4.5
        ## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md §3（交付物 1.4 / 1.5）
        ## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase1.md
        ## 插入点: select_for_update() + 状态校验**之后**、置 workflow_executing **之前**
        ##   ⇒ 与既有事务边界一致, 状态回写也在同一事务里
        ##   ⇒ 兜住"绕过 HTTP 直调"的路径
        gate_result = _check_release_batch_gate(workflow_detail, user)
        if gate_result is not None and gate_result.is_block:
            # 不执行 + 标异常 + 写执行结果 + 写 Audit, **不 raise**
            _finish_blocked_by_gate(workflow_detail, gate_result)
            ## CUSTOM-MODIFIED: 上线批次被卡通知（定时/队列路径） @ 2026-12-28 @ mavis
            ## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §5.4
            ## 关联变更: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md §3.5
            ## 通知失败**绝不影响**收尾 —— try/except 兜底，只记日志。
            try:
                from sql.extensions.release_batch.services.notify import notify_blocked

                notify_blocked(gate_result, timing=True)
            except Exception:
                logger.error(
                    "上线批次定时被卡通知发送失败 workflow_id=%s",
                    workflow_id,
                    exc_info=True,
                )
            return None
        # 将工单状态修改为执行中
        SqlWorkflow(id=workflow_id, status="workflow_executing").save(
            update_fields=["status"]
        )
    # 增加执行日志
    audit_id = Audit.detail_by_workflow_id(
        workflow_id=workflow_id, workflow_type=WorkflowType.SQL_REVIEW
    ).audit_id
    Audit.add_log(
        audit_id=audit_id,
        operation_type=5,
        operation_type_desc="执行工单",
        operation_info="工单开始执行" if user else "系统定时执行工单",
        operator=user.username if user else "",
        operator_display=user.display if user else "系统",
    )
    execute_engine = get_engine(instance=workflow_detail.instance)
    if workflow_detail.is_offline_export:
        return OffLineDownLoad().execute_offline_download(workflow=workflow_detail)
    else:
        return execute_engine.execute_workflow(workflow=workflow_detail)


def execute_callback(task):
    """异步任务的回调, 将结果填入数据库等等
    使用django-q的hook, 传入参数为整个task
    task.result 是真正的结果
    """
    # https://stackoverflow.com/questions/7835272/django-operationalerror-2006-mysql-server-has-gone-away
    if connection.connection and not connection.is_usable():
        close_old_connections()
    workflow_id = task.args[0]
    # 判断工单状态，如果不是执行中的，不允许更新信息，直接抛错记录日志
    with transaction.atomic():
        workflow = SqlWorkflow.objects.get(id=workflow_id)
        if workflow.status != "workflow_executing":
            raise Exception(f"工单{workflow.id}状态不正确，禁止重复更新执行结果！")

    workflow.finish_time = task.stopped

    if not task.success:
        # 不成功会返回错误堆栈信息，构造一个错误信息
        workflow.status = "workflow_exception"
        execute_result = ReviewSet(full_sql=workflow.sqlworkflowcontent.sql_content)
        execute_result.rows = [
            ReviewResult(
                stage="Execute failed",
                errlevel=2,
                stagestatus="异常终止",
                errormessage=task.result,
                sql=workflow.sqlworkflowcontent.sql_content,
            )
        ]
    elif task.result.warning or task.result.error:
        execute_result = task.result
        workflow.status = "workflow_exception"
    else:
        execute_result = task.result
        workflow.status = "workflow_finish"
    try:
        # 保存执行结果
        workflow.sqlworkflowcontent.execute_result = execute_result.json()
        workflow.sqlworkflowcontent.save()
        workflow.save()
    except Exception as e:
        logger.error(f"SQL工单回调异常: {workflow_id} {traceback.format_exc()}")
        SqlWorkflow.objects.filter(id=workflow_id).update(
            finish_time=task.stopped,
            status="workflow_exception",
        )
        workflow.sqlworkflowcontent.execute_result = {f"{e}"}
        workflow.sqlworkflowcontent.save()
    # 增加工单日志
    audit_id = Audit.detail_by_workflow_id(
        workflow_id=workflow_id, workflow_type=WorkflowType.SQL_REVIEW
    ).audit_id
    Audit.add_log(
        audit_id=audit_id,
        operation_type=6,
        operation_type_desc="执行结束",
        operation_info="执行结果：{}".format(workflow.get_status_display()),
        operator="",
        operator_display="系统",
    )

    # DDL工单结束后清空实例资源缓存
    if workflow.syntax_type == 1:
        r = get_redis_connection("default")
        for key in r.scan_iter(match="*insRes*", count=2000):
            r.delete(key)

    # 开启了Execute阶段通知参数才发送消息通知
    sys_config = SysConfig()
    is_notified = (
        "Execute" in sys_config.get("notify_phase_control").split(",")
        if sys_config.get("notify_phase_control")
        else True
    )
    if is_notified:
        notify_for_execute(workflow)
