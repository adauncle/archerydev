import simplejson as json
from django.contrib.auth.models import Group
from django.http import HttpResponse

from common.utils.const import WorkflowStatus
from common.utils.extend_json_encoder import ExtendJSONEncoder, ExtendJSONEncoderFTime
from sql.models import SqlWorkflow, SqlExportWorkflow, WorkflowAudit, WorkflowLog
from sql.utils.resource_group import user_groups


# 获取审核列表
def lists(request):
    # 获取用户信息
    user = request.user

    limit = int(request.POST.get("limit"))
    offset = int(request.POST.get("offset"))
    workflow_type = int(request.POST.get("workflow_type"))
    limit = offset + limit
    search = request.POST.get("search", "")

    # 先获取用户所在资源组列表
    group_list = user_groups(user)
    group_ids = [group.group_id for group in group_list]
    # 再获取用户所在权限组列表
    if user.is_superuser:
        auth_group_ids = [group.id for group in Group.objects.all()]
    else:
        auth_group_ids = [group.id for group in Group.objects.filter(user=user)]

    # 只返回所在资源组当前待自己审核的数据
    ## CUSTOM-MODIFIED: v0.8.1 (DBA-bug 30) 待办列表守卫加 SqlExportWorkflow @ 2026-10-12 @ mavis
    ## 关联: docs/changelogs/2026-10-12_v0.8.1-todo-list-include-sqlexport.md
    ## 业务: 10/12 11:00 阿达叔叔反馈铃铛数 1 但 /workflow/ 列表空, 没真实连到工单
    ## 根因: 9/15 DBA-bug-7 加的守卫只查 SqlWorkflow 表, 漏了 v0 新加的 SqlExportWorkflow
    ##       SqlExportWorkflow.status 是 IntegerField 0-6 (待审核/审核中/驳回/审批通过/导出中/导出完成/导出失败)
    ##       SqlWorkflow.status 是 CharField 字符串, 2 表 status 字段类型都不一样
    ## 修法: 守卫 workflow_id__in 同时包含 SqlWorkflow (status 字符串枚举) + SqlExportWorkflow (status 数字枚举)
    ##       SqlExportWorkflow 活态 = status__in (0=待审核, 1=审核中, 4=导出中), 终态 2/3/5/6 排除
    ## 实战新发现 (跨项目可复用): 加新 wf 类型时, 待办/审批列表守卫必加对应 wf 表的 id 集合, 不然铃铛跟列表不一致
    sql_wf_ids = list(SqlWorkflow.objects.filter(
        status__in=("workflow_manreviewing", "workflow_review_pass", "workflow_timingtask")
    ).values_list("id", flat=True))
    sqlexport_wf_ids = list(SqlExportWorkflow.objects.filter(
        status__in=(0, 1, 4),  # 0=待审核, 1=审核中, 4=导出中
    ).values_list("id", flat=True))
    workflow_audit = WorkflowAudit.objects.filter(
        workflow_title__icontains=search,
        current_status=WorkflowStatus.WAITING,
        group_id__in=group_ids,
        current_audit__in=auth_group_ids,
        ## CUSTOM-MODIFIED: 9/15 待办列表加 wf.status 守卫, 终态 wf 不显示 (DBA-bug-7) @ 2026-09-15 @ mavis
        ## 根因: 待办列表只看 audit.current_status, 不联动 wf.status. wf 终止后 (workflow_abort/finish/exception/reject)
        ##       audit 表没联动 (D11 hotfix workflow_terminal_handler 漏 audit 联动), 待办列表还显示终态 wf
        ##       (马克群 9/15 18:16 反馈 wf#4827-#4830 4 个镜像工单已经 workflow_abort 还出现)
        ## 修法: 加 wf.status__in 守卫, 终态 wf 直接排除 (前端兜底, 不依赖 audit 联动)
        ## 关联: docs/changelogs/2026-09-15_todo-list-final-state-wf.md
        ## 实战新发现 (跨项目可复用): 待办/审批列表 query 设计 checklist 必加 1 条: 必加 wf.status IN (活态) 兜底过滤
        workflow_id__in=sql_wf_ids + sqlexport_wf_ids,
    )
    # 过滤工单类型
    if workflow_type != 0:
        workflow_audit = workflow_audit.filter(workflow_type=workflow_type)

    audit_list_count = workflow_audit.count()
    audit_list = workflow_audit.order_by("-audit_id")[offset:limit].values(
        "audit_id",
        "workflow_type",
        "workflow_title",
        "create_user_display",
        "create_time",
        "current_status",
        "audit_auth_groups",
        "current_audit",
        "group_name",
    )

    # QuerySet 序列化
    rows = [row for row in audit_list]

    result = {"total": audit_list_count, "rows": rows}
    # 返回查询结果
    return HttpResponse(
        json.dumps(result, cls=ExtendJSONEncoder, bigint_as_string=True),
        content_type="application/json",
    )


# 获取工单日志
def log(request):
    workflow_id = request.POST.get("workflow_id")
    workflow_type = request.POST.get("workflow_type")
    try:
        audit_id = WorkflowAudit.objects.get(
            workflow_id=workflow_id, workflow_type=workflow_type
        ).audit_id
        workflow_logs = (
            WorkflowLog.objects.filter(audit_id=audit_id)
            .order_by("-id")
            .values(
                "operation_type_desc",
                "operation_info",
                "operator_display",
                "operation_time",
            )
        )
        count = WorkflowLog.objects.filter(audit_id=audit_id).count()
    except Exception:
        workflow_logs = []
        count = 0

    # QuerySet 序列化
    rows = [row for row in workflow_logs]
    result = {"total": count, "rows": rows}
    # 返回查询结果
    return HttpResponse(
        json.dumps(result, cls=ExtendJSONEncoderFTime, bigint_as_string=True),
        content_type="application/json",
    )
