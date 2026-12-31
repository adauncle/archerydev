# -*- coding: UTF-8 -*-
import os
import json
import traceback

from django.contrib.auth.decorators import permission_required
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import render, get_object_or_404
from django.http import HttpResponseRedirect, FileResponse, Http404, JsonResponse
from django.urls import reverse

from django.conf import settings
from common.config import SysConfig
from sql.engines import get_engine, engine_map
from common.utils.permission import superuser_required
from common.utils.convert import Convert
from sql.utils.tasks import task_info
from sql.offlinedownload import OffLineDownLoad
from sql.utils.resource_group import user_groups, user_instances

from .models import (
    Users,
    SqlWorkflow,
    SqlWorkflowContent,
    QueryPrivileges,
    ResourceGroup,
    QueryPrivilegesApply,
    Config,
    SQL_WORKFLOW_CHOICES,
    InstanceTag,
    Instance,
    QueryLog,
    ArchiveConfig,
    AuditEntry,
    TwoFactorAuthConfig,
    ## CUSTOM-MODIFIED: v0 数据导出工单 (DBA-bug 17) 加 SqlExportWorkflow + WorkflowAudit @ 2026-10-09 @ mavis
    SqlExportWorkflow,
    WorkflowAudit,
)
from sql.utils.workflow_audit import Audit, AuditV2, AuditException
from sql.utils.sql_review import (
    can_execute,
    can_timingtask,
    can_cancel,
    can_view,
    can_rollback,
)
from common.utils.const import Const, WorkflowType, WorkflowAction, WorkflowStatus
from sql.utils.resource_group import user_groups, user_instances
## CUSTOM-MODIFIED: 数据导出工单选资源组 @ 2026-11-02 @ mavis
## 关联: docs/changelogs/2026-11-02_sql-export-audit-group-pick-fix.md
from sql.utils.sql_export import (
    ExportGroupError,
    list_export_group_candidates,
    resolve_export_group,
)

import logging

logger = logging.getLogger("default")


def index(request):
    index_path_url = SysConfig().get("index_path_url", "sqlworkflow")
    return HttpResponseRedirect(f"/{index_path_url.strip('/')}/")


def login(request):
    """登录页面"""
    if request.user and request.user.is_authenticated:
        return HttpResponseRedirect("/")

    return render(
        request,
        "login.html",
        context={
            "sign_up_enabled": SysConfig().get("sign_up_enabled"),
            "oidc_enabled": settings.ENABLE_OIDC,
            "dingding_enabled": settings.ENABLE_DINGDING,
            "cas_enabled": settings.ENABLE_CAS,
            "oidc_btn_name": SysConfig().get("oidc_btn_name", "以OIDC登录"),
        },
    )


def twofa(request):
    """2fa认证页面"""
    if request.user.is_authenticated:
        return HttpResponseRedirect("/")

    username = request.session.get("user")
    if username:
        verify_mode = request.session.get("verify_mode")
        twofa_enabled = TwoFactorAuthConfig.objects.filter(username=username)
        user_auth_types = [twofa.auth_type for twofa in twofa_enabled]

        auth_types = []
        for user_auth_type in user_auth_types:
            auth_type = {}
            auth_type["code"] = user_auth_type
            if user_auth_type == "totp":
                auth_type["display"] = "Google身份验证器"
            elif user_auth_type == "sms":
                auth_type["display"] = "短信验证码"
            auth_types.append(auth_type)
        if "sms" in user_auth_types:
            phone = TwoFactorAuthConfig.objects.get(
                username=username, auth_type="sms"
            ).phone
        else:
            phone = 0
    else:
        return HttpResponseRedirect("/login/")

    return render(
        request,
        "2fa.html",
        context={
            "verify_mode": verify_mode,
            "auth_types": auth_types,
            "username": username,
            "phone": phone,
        },
    )


@permission_required("sql.menu_dashboard", raise_exception=True)
def dashboard(request):
    """dashboard页面"""
    return render(request, "dashboard.html")


def sqlworkflow(request):
    """SQL上线工单列表页面"""
    user = request.user
    # 过滤筛选项的数据
    filter_dict = dict()
    # 管理员，可查看所有工单
    if user.is_superuser or user.has_perm("sql.audit_user"):
        pass
    # 非管理员，拥有审核权限、资源组粒度执行权限的，可以查看组内所有工单
    elif user.has_perm("sql.sql_review") or user.has_perm(
        "sql.sql_execute_for_resource_group"
    ):
        # 先获取用户所在资源组列表
        group_list = user_groups(user)
        group_ids = [group.group_id for group in group_list]
        filter_dict["group_id__in"] = group_ids
    # 其他人只能查看自己提交的工单
    else:
        filter_dict["engineer"] = user.username
    instance_id = (
        SqlWorkflow.objects.filter(**filter_dict).values("instance_id").distinct()
    )
    instance = Instance.objects.filter(pk__in=instance_id).order_by(
        Convert("instance_name", "gbk").asc()
    )
    resource_group_id = (
        SqlWorkflow.objects.filter(**filter_dict).values("group_id").distinct()
    )
    resource_group = ResourceGroup.objects.filter(group_id__in=resource_group_id)

    ## CUSTOM-MODIFIED: 上线批次筛选下拉 + 列表页两列开关（Phase 3） @ 2026-12-28 @ mavis
    ## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §6.4 / §7
    ## 关联变更: docs/changelogs/2026-12-28_workflow-exec-order-phase3.md
    ## 下拉只列**该用户可见的批次**（按批次主组判可见范围），且要求 view_releasebatch 权限；
    ## 总开关关 ⇒ 不出现下拉、表格也不出现两列 ⇒ 行为与改动前完全一致。
    ## CUSTOM-MODIFIED: 2026-12-31 两列/下拉改为**有权限才显示** @ mavis
    ## 关联: docs/changelogs/2026-12-31_workflow-exec-order-phase4-columns-permission.md
    ## 总开关是全局的（prod 一开全员都开）⇒ 只看开关的话，没有批次权限的同事
    ## 也会在工单列表页看到两个**空列**和一个**空下拉**（纯噪声）。
    ## ⇒ 改成「总开关 **且** 有批次查看权限（view 或 change）」才显示。
    release_batches = []
    release_batch_enabled = False
    release_batch_can_change = False
    release_batch_can_view = False
    release_batch_groups = []
    try:
        from sql.extensions.release_batch.services.listview import (
            feature_enabled,
            visible_batch_choices,
        )
        from sql.extensions.release_batch.services.board import user_group_choices

        release_batch_enabled = feature_enabled()
        if release_batch_enabled:
            release_batch_can_change = request.user.has_perm("sql.change_releasebatch")
            # 有权查看批次的人才拿得到"目标批次"下拉；有调序权限的人也要能往批次里加工单
            release_batch_can_view = (
                request.user.has_perm("sql.view_releasebatch")
                or release_batch_can_change
            )
            if release_batch_can_view:
                release_batches = visible_batch_choices(request.user)
            if release_batch_can_change:
                release_batch_groups = user_group_choices(request.user)
    except Exception:  # pragma: no cover —— app 未启用时零侵入
        logger.error("上线批次列表页上下文异常: %s", traceback.format_exc())

    return render(
        request,
        "sqlworkflow.html",
        {
            "status_list": SQL_WORKFLOW_CHOICES,
            "instance": instance,
            "resource_group": resource_group,
            "release_batches": release_batches,
            "release_batch_enabled": release_batch_enabled,
            "release_batch_can_change": release_batch_can_change,
            "release_batch_can_view": release_batch_can_view,
            "release_batch_groups": release_batch_groups,
        },
    )


## CUSTOM-MODIFIED: v0 数据导出工单 (DBA-bug 17) 列表页改后端接 SqlExportWorkflow @ 2026-10-09 @ mavis
## 关联: docs/changelogs/2026-10-09_v0-sql-export-workflow.md
## 业务: 10/9 拍板 v0 数据导出工单, 列表页需要查 SqlExportWorkflow 表 (新建, 不再查 SqlWorkflow)
## 修法: 改 sqlexportworkflow view 查 SqlExportWorkflow, 模板字段映射 (engineer -> user_name / status -> 自定义 0-6 状态机)
## 限制: SqlExportWorkflow 没有 group_id 字段, 资源组粒度权限简化为"非 superuser 只看自己"
def sqlexportworkflow(request):
    """SQL数据导出工单列表页面 (v0 重写: 查 SqlExportWorkflow)
    v0.6 (DBA-bug 23) @ 2026-10-10: 4 档权限跟 SQL workflow 一致
      1. superuser 全看
      2. sql.sql_review perm 全看
      3. sql.sql_execute_for_resource_group perm 本组看 (业务方 leader 可看本组所有工单)
      4. 其他只看到自己
    v0.9 (DBA-bug 33) @ 2026-10-12: 数据导出列表细粒度管控, 拆 3 档
      1. superuser 全看
      2. sql.sqlexport_view_all perm 全看 (新加, admin 后台分配)
      3. 默认只看自己 (user_name == username)
      原因: 数据导出是敏感操作, 审批人 (dhy 等) 不应该能浏览所有工单
      铃铛 + 详情审批按钮 走 AuditV2 不受 view perm 影响
    v0.9.6 (DBA-bug 38) @ 2026-10-13: 列表 4 档放宽, 审批人能看到需要自己审批 + 自己审批完成
      1. superuser 全看 (同 v0.9)
      2. sql.sqlexport_view_all perm 全看 (同 v0.9)
      3. 自己提交的 (user_name == username) (v0.9 第 3 档)
      4. 自己审批过的 + 需要自己审批的 (v0.9.6 新增, 复用铃铛 logic 跨 wf_type)
      原因: 10/13 14:35 阿达叔叔反馈 dhy (研发组长, 列表空) 看不到自己需要审批的工单
            列表 3 档严格导致审批人只能走铃铛跳详情, 实战中审批人需要在列表浏览/筛选/排序
            实战设计: 复用铃铛 AuditV2 audit.todo 跨 wf_type 逻辑, 业务方/审批人/自己提交都看得到
    """
    user = request.user
    storage_type = SysConfig().get("storage_type")
    can_offline_download = user.is_superuser or user.has_perm("sql.offline_download")

    # 过滤: v0.9.6 (DBA-bug 38) 数据导出列表 4 档权限 (审批人能看到需要自己审批 + 自己审批完成)
    ## CUSTOM-MODIFIED: v0.9.6 (DBA-bug 38) 列表 4 档 (自己提 + 自己审过 + 需要审) @ 2026-10-13 @ mavis
    ## 关联: docs/changelogs/2026-10-13_v0.9.6-sqlexport-list-4tier.md
    ## 业务: 10/13 14:35 阿达叔叔截图 dhy 列表 "没有找到匹配的记录" (0 条)
    ##       dhy 实战是审批人 (group 6 研发组长, sql_review perm), 但 v0.9 列表 3 档严格, 看不到任何 sqlexport 工单
    ##       实战: 审批人需要列表浏览需要自己审批的工单 + 自己审批完成的工单 (跟铃铛 audit.todo logic 一致)
    ## 修法: 列表 4 档 (1) superuser (2) view_all perm (3) 自己提 (4) 自己审过/需要审
    ##       4 档实战 Q union 3 个集合: 自己提 + WorkflowAuditDetail.audit_user=自己 + audit_auth_groups 包含自己所在 group
    ## 实战教训 (跨项目): 列表权限实战设计 铃铛/列表/详情/下载 4 端点不对称 (v0.9.1 实战固化)
    ##       列表可以放宽 (审批人能浏览), 详情已放宽 (铃铛走 audit), 铃铛不动
    if user.is_superuser or user.has_perm("sql.sqlexport_view_all"):
        # 1+2 档: superuser / view_all perm 全看
        export_list = SqlExportWorkflow.objects.all()
    else:
        # 3+4 档: 自己提 + 自己审过 + 需要审 (Q union)
        from django.db.models import Q
        from sql.models import WorkflowAudit, WorkflowAuditDetail
        from common.utils.const import WorkflowType
        q = Q(user_name=user.username)  # 3 档: 自己提的
        # 4 档 A: 自己审批过的 (WorkflowAuditDetail.audit_user=user, status in [1,2])
        audit_ids_approved = list(WorkflowAuditDetail.objects.filter(
            audit_user=user.username, audit_status__in=[1, 2]
        ).values_list('audit_id', flat=True))
        approved_export_ids = list(WorkflowAudit.objects.filter(
            audit_id__in=audit_ids_approved, workflow_type=WorkflowType.SQL_EXPORT
        ).values_list('workflow_id', flat=True))
        q |= Q(id__in=approved_export_ids)
        # 4 档 B: 需要自己审批 (user 所在 group 在 audit_auth_groups 里)
        user_group_ids = list(user.groups.values_list('id', flat=True))
        for gid in user_group_ids:
            gid_str = str(gid)
            # audit_auth_groups 格式 "1,3,5", 用 contains + startswith/endswith/equals 4 种 case 覆盖
            q |= Q(audit_auth_groups__contains=',{},'.format(gid_str))
            q |= Q(audit_auth_groups__startswith='{},'.format(gid_str))
            q |= Q(audit_auth_groups__endswith=',{}'.format(gid_str))
            q |= Q(audit_auth_groups=gid_str)
        export_list = SqlExportWorkflow.objects.filter(q).distinct()
    export_list = export_list.order_by("-create_time")[:200]

    instance_ids = set(e.instance_id for e in export_list)
    # 模板里 for ins in instance 仍需要, 用 instance_map.values() 兼容
    instance_map = {i.id: i for i in Instance.objects.filter(pk__in=instance_ids)}
    instance_list = list(instance_map.values())

    return render(
        request,
        "sqlexportworkflow.html",
        {
            "status_list": SQL_WORKFLOW_CHOICES,
            "instance": instance_list,  # 兼容老模板
            "export_list": export_list,  # 新加字段
            "resource_group": [],  # 兼容老模板 (空)
            "storage_type": storage_type,
            "can_offline_download": can_offline_download,
            "EXPORT_STATUS_CHOICES": SqlExportWorkflow.EXPORT_STATUS_CHOICES,
        },
    )


## CUSTOM-MODIFIED: v0.7 (DBA-bug 24) 详情页装饰器改 menu @ 2026-10-10 @ mavis
## 关联: docs/changelogs/2026-10-10_v0.7-approve-reject-endpoint.md
## 业务: 审批人 (丁海云) 没 sqlexport_submit perm (他只审不提交), 详情页得放宽到 menu 权限
@permission_required("sql.menu_sqlexportworkflow", raise_exception=True)
def sqlexportworkflow_detail(request, export_id):
    """数据导出工单详情页 (v0 新增).
    v0.5 (DBA-bug 22) @ 2026-10-10: 中文显示审批人/当前审批组/下级审批组/审批组列表
        - 从 Group 表查 group names (group_id -> name)
        - 审批人为空时显示"待审批: <当前审批组名>"
    """
    from django.contrib.auth.models import Group as AuthGroup
    from sql.models import WorkflowAudit
    user = request.user
    try:
        export = SqlExportWorkflow.objects.get(id=export_id)
    except SqlExportWorkflow.DoesNotExist:
        return render(request, "error.html", {"errMsg": f"工单 {export_id} 不存在"}, status=404)

    # 权限: v0.9.1 (DBA-bug 34) 4 档 (列表 3 档严格, 详情/下载 4 档放宽)
    ## CUSTOM-MODIFIED: v0.9.1 (DBA-bug 34) 详情页 4 档权限 + 修 error.html msg/errMsg 字段不一致 bug @ 2026-10-12 @ mavis
    ## 关联: docs/changelogs/2026-10-12_v0.9.1-detail-4tier-and-error-html-msg.md
    ## 业务: 10/12 16:57 阿达叔叔反馈 dhy 铃铛跳详情空白
    ##       v0.9 (DBA-bug 33) 详情 3 档太严, dhy (审批人, sql_review perm, 但没 sqlexport_view_all) 被拒
    ##       + error.html 模板 {{errMsg}} 跟 view 传 {{msg}} 字段不一致, 错误页永远空白 (v0 实战埋的坑)
    ## 修法:
    ## 1. 详情/下载 4 档: (1) superuser (2) sql.sqlexport_view_all (3) sql.sql_review/audit_user 审批人 (4) 自己
    ##    列表 (sqlexportworkflow + sqlexport_list API) 仍 3 档严格 (v0.9 修法不变)
    ##    详情/下载 加审批人 perm 走铃铛跳详情 (跟铃铛 logic 一致, sql_review 走 AuditV2 触铃铛)
    ## 2. v0 写的 10 处 render error.html {{msg}} 改 {{errMsg}} 跟 common/templates/error.html 模板一致
    ## 实战新发现 (跨项目):
    ##   铃铛/列表/详情/下载 权限设计可以不对称 — 列表严格 (数据敏感), 详情/下载 放宽 (审批人走铃铛必须能看)
    ## CUSTOM-MODIFIED: v0.9 (DBA-bug 33) 详情页 3 档权限 (默认只看自己 + perm 全看) @ 2026-10-12 @ mavis
    ## 关联: docs/changelogs/2026-10-12_v0.9-list-view-perm.md
    ## 业务: 跟列表一致, 默认只看自己, 想看全量通过 perm 分配
    ## 3 档: (1) superuser (2) sql.sqlexport_view_all perm (3) 自己
    ## 注意: 审批人 (dhy) 没 view_all perm 也能从铃铛 /workflow/<audit_id>/ 跳详情审批
    ##       铃铛 + is_can_review 走 AuditV2.can_operate, 跟 view perm 拆开
    has_perm_view_all = user.has_perm("sql.sqlexport_view_all")
    has_perm_audit = user.has_perm("sql.sql_review") or user.has_perm("sql.audit_user")
    is_owner = export.user_name == user.username
    if not (user.is_superuser or has_perm_view_all or has_perm_audit or is_owner):
        return render(request, "error.html", {"errMsg": "无权查看此工单"}, status=403)

    # 找对应 WorkflowAudit
    audit = WorkflowAudit.objects.filter(
        workflow_id=export.id,
        workflow_type=WorkflowType.SQL_EXPORT,
    ).first()

    # v0.7 (DBA-bug 24) is_can_review: 走 AuditV2.can_operate(PASS) 跟 SQL workflow 一致
    ## 业务: 10/10 阿达叔叔反馈丁海云 (研发组长) 在 wf#6 详情页看不到"通过"按钮
    ## 修法: 跟 SQL workflow detail view 一样, 调 can_operate(PASS, user) 算 is_can_review
    ## 关联: docs/changelogs/2026-10-10_v0.7-approve-reject-endpoint.md
    is_can_review = False
    if audit and export.status == 0:  # status=0 待审核才能审
        try:
            from sql.utils.workflow_audit import get_auditor
            auditor = get_auditor(workflow=export, workflow_type=WorkflowType.SQL_EXPORT)
            auditor.get_review_info()  # 触发 self.audit 加载
            auditor.can_operate(WorkflowAction.PASS, user)
            is_can_review = True
        except Exception:
            is_can_review = False

    # v0.5: 审批组 id -> 中文名 字典 (供 template 用)
    audit_group_names = {}  # {"6": "研发组长", "15": "副总", ...}
    if audit and audit.audit_auth_groups:
        try:
            auth_ids = [int(x) for x in audit.audit_auth_groups.split(",") if x.strip()]
            for aid in auth_ids:
                try:
                    audit_group_names[str(aid)] = AuthGroup.objects.get(id=aid).name
                except AuthGroup.DoesNotExist:
                    audit_group_names[str(aid)] = f"id={aid}"
        except (ValueError, AttributeError):
            pass

    # v0.5: 审批人为空时显示"待审批: <当前审批组名>"
    pending_auditor = ""
    if audit and (not export.audit_user) and audit.current_audit and audit.current_audit != "-1":
        pending_auditor = audit_group_names.get(audit.current_audit, f"id={audit.current_audit}")

    # v0.5: 准备中文显示的审批字段 (current/next/audit_auth_groups)
    current_audit_name = ""
    if audit and audit.current_audit and audit.current_audit != "-1":
        current_audit_name = audit_group_names.get(audit.current_audit, audit.current_audit)
    next_audit_name = ""
    if audit and audit.next_audit and audit.next_audit != "-1":
        next_audit_name = audit_group_names.get(audit.next_audit, audit.next_audit)
    # 审批组列表 "研发组长->副总" 形式
    audit_flow_names = ""
    if audit and audit.audit_auth_groups:
        names_list = []
        try:
            for aid in [int(x) for x in audit.audit_auth_groups.split(",") if x.strip()]:
                names_list.append(audit_group_names.get(str(aid), f"id={aid}"))
        except (ValueError, AttributeError):
            pass
        audit_flow_names = "->".join(names_list) if names_list else "未配置审批流"
    # SqlExportWorkflow.audit_auth_groups 也要转中文
    export_audit_flow_names = ""
    if export.audit_auth_groups:
        names_list = []
        try:
            for aid in [int(x) for x in export.audit_auth_groups.split(",") if x.strip()]:
                names_list.append(audit_group_names.get(str(aid), f"id={aid}"))
        except (ValueError, AttributeError):
            pass
        export_audit_flow_names = "->".join(names_list) if names_list else "auto_pass (无需审批)"

    return render(request, "sqlexportworkflow_detail.html", {
        "export": export,
        "audit": audit,
        "pending_auditor": pending_auditor,        # v0.5: 待审批人名 (如 "研发组长")
        "current_audit_name": current_audit_name,  # v0.5: 当前审批组中文名
        "next_audit_name": next_audit_name,        # v0.5: 下级审批组中文名
        "audit_flow_names": audit_flow_names,      # v0.5: 审批组列表中文 "研发组长->副总"
        "export_audit_flow_names": export_audit_flow_names,  # v0.5: SqlExportWorkflow.audit_auth_groups 中文
        "EXPORT_STATUS_CHOICES": SqlExportWorkflow.EXPORT_STATUS_CHOICES,
        "is_can_review": is_can_review,            # v0.7 (DBA-bug 24) 审批按钮渲染开关
    })


@permission_required("sql.sqlexport_submit", raise_exception=True)
def sqlexport_download(request, export_id):
    """下载导出文件 (v0 新增). 仅申请人/superuser/审批人可下载."""
    from django.http import FileResponse, Http404
    import os
    user = request.user
    try:
        export = SqlExportWorkflow.objects.get(id=export_id)
    except SqlExportWorkflow.DoesNotExist:
        raise Http404(f"工单 {export_id} 不存在")

    # v0.9.1 (DBA-bug 34) 4 档权限 (跟详情一致, 列表 3 档严格)
    ## CUSTOM-MODIFIED: v0.9.1 (DBA-bug 34) 下载 4 档权限 (superuser / view_all / 审批人 / 自己) @ 2026-10-12 @ mavis
    ## 关联: docs/changelogs/2026-10-12_v0.9.1-detail-4tier-and-error-html-msg.md
    ## 4 档: (1) superuser (2) sql.sqlexport_view_all (3) sql.sql_review/audit_user 审批人 (4) 自己
    has_perm_view_all_dl = user.has_perm("sql.sqlexport_view_all")
    has_perm_audit_dl = user.has_perm("sql.sql_review") or user.has_perm("sql.audit_user")
    if not (user.is_superuser or has_perm_view_all_dl or has_perm_audit_dl or export.user_name == user.username):
        return render(request, "error.html", {"errMsg": "无权下载"}, status=403)

    if not export.file_path or not os.path.exists(export.file_path):
        return render(request, "error.html", {"errMsg": "文件不存在或导出失败"}, status=404)

    return FileResponse(
        open(export.file_path, "rb"),
        as_attachment=True,
        filename=os.path.basename(export.file_path),
    )


## CUSTOM-MODIFIED: v0.7 (DBA-bug 24) 审批通过/驳回端点 @ 2026-10-10 @ mavis
## 关联: docs/changelogs/2026-10-10_v0.7-approve-reject-endpoint.md
## 业务: 10/10 阿达叔叔反馈丁海云 (研发组长) 在 wf#6 详情页看不到"通过"按钮
## 修法: 跟 SQL workflow 一样走 AuditV2.operate(PASS/REJECT) + 全流程 PASSED 触发 do_sql_export
##       装饰器改 sql.sql_review (DBA 跟研发组长都有, 跟 SQL workflow 审批人一致)
@permission_required("sql.sql_review", raise_exception=True)
def sqlexport_passed(request):
    """数据导出工单审核通过 (v0.7 新增).
    跟 SQL workflow /passed/ 端点一致, 走 AuditV2.operate(PASS):
    - 中间审批级: audit.current_status 仍 WAITING, next_audit 跳到下一级
    - 全流程通过 (audit.current_status == WorkflowStatus.PASSED): 改 export.status=2 + async_task 异步导出
    """
    from django.utils import timezone
    from django_q.tasks import async_task as _async_task
    from sql.utils.workflow_audit import get_auditor
    from sql.models import WorkflowAudit
    from sql.notify import notify_for_audit

    export_id = request.POST.get("workflow_id")
    audit_remark = request.POST.get("audit_remark", "")
    if not export_id:
        return render(request, "error.html", {"errMsg": "workflow_id 参数为空"}, status=400)
    try:
        export = SqlExportWorkflow.objects.get(id=int(export_id))
    except (SqlExportWorkflow.DoesNotExist, ValueError):
        return render(request, "error.html", {"errMsg": f"工单 {export_id} 不存在"}, status=404)

    user = request.user
    try:
        auditor = get_auditor(workflow=export, workflow_type=WorkflowType.SQL_EXPORT)
        auditor.get_review_info()  # 触发 self.audit 加载
        with transaction.atomic():
            workflow_audit_detail = auditor.operate(WorkflowAction.PASS, user, audit_remark)
        # 全流程通过 (audit.current_status == WorkflowStatus.PASSED=1) → 改 export.status=2 + 异步导出
        if auditor.audit.current_status == WorkflowStatus.PASSED:
            export.status = 2  # 审批通过
            export.audit_user = user.username
            export.approved_at = timezone.now()
            export.save(update_fields=["status", "audit_user", "approved_at", "sys_time"])
            _async_task(
                "sql.utils.sql_export.do_sql_export",
                export_id=export.id,
                timeout=600,
                task_name=f"sqlexport-{export.id}",
            )
    except Exception as e:
        return render(request, "error.html", {"errMsg": f"审核失败: {e}"}, status=400)

    # 通知 (中间级 + 全流程都通知, 跟 SQL workflow 一致)
    try:
        notify_for_audit(workflow_audit=auditor.audit, workflow_audit_detail=workflow_audit_detail)
    except Exception as notify_err:
        logger.warning("sqlexport_passed notify failed: export_id=%s err=%s", export.id, notify_err)

    return HttpResponseRedirect(reverse("sql:sqlexport_detail", args=(export.id,)))


## CUSTOM-MODIFIED: v0.7 (DBA-bug 24) 审核不通过端点 @ 2026-10-10 @ mavis
@permission_required("sql.sql_review", raise_exception=True)
def sqlexport_cancel(request):
    """数据导出工单审核不通过 / 驳回 (v0.7 新增).
    走 AuditV2.operate(REJECT), 改 export.status=3 (驳回).
    """
    from django.utils import timezone
    from sql.utils.workflow_audit import get_auditor
    from sql.notify import notify_for_audit

    export_id = request.POST.get("workflow_id")
    audit_remark = request.POST.get("audit_remark", "")
    if not export_id:
        return render(request, "error.html", {"errMsg": "workflow_id 参数为空"}, status=400)
    try:
        export = SqlExportWorkflow.objects.get(id=int(export_id))
    except (SqlExportWorkflow.DoesNotExist, ValueError):
        return render(request, "error.html", {"errMsg": f"工单 {export_id} 不存在"}, status=404)

    user = request.user
    try:
        auditor = get_auditor(workflow=export, workflow_type=WorkflowType.SQL_EXPORT)
        auditor.get_review_info()  # 触发 self.audit 加载
        with transaction.atomic():
            workflow_audit_detail = auditor.operate(WorkflowAction.REJECT, user, audit_remark)
        # audit.current_status == WorkflowStatus.REJECTED (=2) → 改 export.status=3 (驳回)
        if auditor.audit.current_status == WorkflowStatus.REJECTED:
            export.status = 3
            export.audit_user = user.username
            export.save(update_fields=["status", "audit_user", "sys_time"])
    except Exception as e:
        return render(request, "error.html", {"errMsg": f"驳回失败: {e}"}, status=400)

    try:
        notify_for_audit(workflow_audit=auditor.audit, workflow_audit_detail=workflow_audit_detail)
    except Exception as notify_err:
        logger.warning("sqlexport_cancel notify failed: export_id=%s err=%s", export.id, notify_err)

    return HttpResponseRedirect(reverse("sql:sqlexport_detail", args=(export.id,)))


## CUSTOM-MODIFIED: v0-delta 修列表页 JS 拉错 url 限制 @ 2026-10-09 @ mavis
## 关联: docs/changelogs/2026-10-09_v0-sql-export-workflow-delta.md
## 业务: v0-gamma 后列表页 JS 仍然拉 /sqlworkflow_list/ (查 SqlWorkflow), 业务方看不到 SqlExportWorkflow
##       阿达叔叔 134 dev 验证截图显示"没有找到匹配的记录" (实际数据在 SqlExportWorkflow 表)
## 修法: 新增 /sqlexport_list/ API 端点 (查 SqlExportWorkflow), 模板改用新端点
@permission_required("sql.menu_sqlexportworkflow", raise_exception=True)
def sqlexport_list(request):
    """数据导出工单列表 JSON API (供列表页 JS 拉数据).
    入参 (POST form): limit / offset / search / sort / order
    返回: {total: N, rows: [{id, title, user_name, instance_name, db_name, status, status_display, create_time, format, file_size, row_count, ...}]}
    """
    import json
    user = request.user
    # 过滤: v0.9 (DBA-bug 33) 数据导出列表 3 档权限 (跟 sqlexportworkflow view 一致)
    ## CUSTOM-MODIFIED: v0.9 (DBA-bug 33) API 端点列表 3 档权限 @ 2026-10-12 @ mavis
    ## 关联: docs/changelogs/2026-10-12_v0.9-list-view-perm.md
    ## 业务: 10/12 15:36 阿达叔叔拍板"默认只看自己, 想看全量通过权限菜单分配"
    ## 修法: 跟 sqlexportworkflow view 一致, 拆 perm 3 档
    ## 注意: 这个是 /sqlexport_list/ JSON API (前端 JS ajax 拉数据), 模板走 JS 渲染
    ##       不是后端 render 表格行, drill 必查这个 API 不是 HTML body
    if user.is_superuser or user.has_perm("sql.sqlexport_view_all"):
        # 1+2 档: superuser / view_all perm 全看
        queryset = SqlExportWorkflow.objects.all()
    else:
        # 3+4 档: 自己提 + 自己审过 + 需要审 (Q union, 跟 sqlexportworkflow view 一致)
        from django.db.models import Q
        from sql.models import WorkflowAudit, WorkflowAuditDetail
        from common.utils.const import WorkflowType
        q = Q(user_name=user.username)  # 3 档: 自己提的
        # 4 档 A: 自己审批过的 (WorkflowAuditDetail.audit_user=user, status in [1,2])
        audit_ids_approved = list(WorkflowAuditDetail.objects.filter(
            audit_user=user.username, audit_status__in=[1, 2]
        ).values_list('audit_id', flat=True))
        approved_export_ids = list(WorkflowAudit.objects.filter(
            audit_id__in=audit_ids_approved, workflow_type=WorkflowType.SQL_EXPORT
        ).values_list('workflow_id', flat=True))
        q |= Q(id__in=approved_export_ids)
        # 4 档 B: v0.9.11 (DBA-bug 44) 收紧 — 匹配 WorkflowAudit.current_audit (当前待审 group) 不是 SqlExportWorkflow.audit_auth_groups (完整审批流)
        ## CUSTOM-MODIFIED: v0.9.11 列表 4 档 B 收紧 @ 2026-10-14 @ mavis
        ## 关联: docs/changelogs/2026-10-14_v0.9.11-sqlexport-list-perm-b.md
        ## 业务: 10/14 16:43 阿达叔叔截图 dhy 看到 6 条别人工单 (v0.9 4 档 B 匹配完整审批流, 任何研发组长组的人都能看所有 SQL_EXPORT)
        ## 修法: 匹配 WorkflowAudit.current_audit (当前待审 group) 且工单 status=0 (待审核), 只看"现在轮到我审的"
        ## 实战 (跨项目): 工单权限过滤要按"当前实际待审"算, 不能按"完整审批流"算 (实战踩坑 v0.9.11 固化)
        user_group_ids = list(user.groups.values_list('id', flat=True))
        user_group_ids_str = [str(gid) for gid in user_group_ids]
        if user_group_ids_str:
            audit_ids_need_review = list(WorkflowAudit.objects.filter(
                workflow_type=WorkflowType.SQL_EXPORT,
                current_audit__in=user_group_ids_str,
            ).values_list('workflow_id', flat=True))
            # 限定工单 status=0 (待审核), 排除已审完 / 已撤回 / 失败
            export_ids_need_review = list(SqlExportWorkflow.objects.filter(
                id__in=audit_ids_need_review, status=0,
            ).values_list('id', flat=True))
            q |= Q(id__in=export_ids_need_review)
        queryset = SqlExportWorkflow.objects.filter(q).distinct()
    # 过滤: v0.9.4 (DBA-bug 36) status 过滤
    ## CUSTOM-MODIFIED: v0.9.4 (DBA-bug 36) status 过滤 @ 2026-10-13 @ mavis
    ## 关联: docs/changelogs/2026-10-13_v0.9.4-sqlexport-status-filter.md
    ## 业务: 10/13 13:30 阿达叔叔截图 110 prod sqlexport 列表 status 筛选不生效
    ##       下拉选"审核中"返 19 条全状态, 实际期望只 status=1 (审核中)
    ## 根因: v0.9 (DBA-bug 33) 实战 drill 漏测 status 过滤功能 (drill 只看 total 数量, 没传 status 验变 0)
    ##       前端 sqlexportworkflow.html:77-79 传 params.status, 后端 sqlexport_list view 没读
    ## 修法: queryset.filter(status=int(status)) 跟前端 ajax 传参对齐
    ## 实战教训 (跨项目): 列表 API drill 必测 (a) 不传 status (b) status=1 (c) status=5 (d) 边界 status=99 返 0
    status_filter = request.POST.get("status")
    if status_filter not in (None, ""):
        try:
            queryset = queryset.filter(status=int(status_filter))
        except (TypeError, ValueError):
            pass
    # 过滤: v0.9.10 (DBA-bug 43) 时间范围筛选
    ## CUSTOM-MODIFIED: v0.9.10 时间范围筛选 @ 2026-10-14 @ mavis
    ## 关联: docs/changelogs/2026-10-14_v0.9.10-sqlexport-time-range.md
    ## 业务: 10/14 16:23 阿达叔叔提 v0.9.9 后续需求, 加时间范围 (今日/本周/本月/全部) 快速定位新工单
    ## 修法: 读 time_range 字符串, 解析成 create_time__gte=start, 跟 status 过滤独立可叠加
    ## 实战 (跨项目): 越界 / invalid time_range 兜底不报错, 降级到 all (实战 v0.9.10 教训固化)
    from django.utils import timezone as _tz
    from datetime import timedelta as _td
    time_range = request.POST.get("time_range", "all")
    if time_range in ("today", "week", "month"):
        _now = _tz.now()
        if time_range == "today":
            _start = _now.replace(hour=0, minute=0, second=0, microsecond=0)
        elif time_range == "week":
            # 本周一 00:00 (Python weekday() = 0 = 周一)
            _start = (_now - _td(days=_now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        elif time_range == "month":
            # 本月 1 号 00:00
            _start = _now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        queryset = queryset.filter(create_time__gte=_start)
    total = queryset.count()

    # 分页
    try:
        limit = int(request.POST.get("limit", 20))
        offset = int(request.POST.get("offset", 0))
    except (TypeError, ValueError):
        limit, offset = 20, 0
    # 搜索
    search = (request.POST.get("search") or "").strip()
    if search:
        queryset = queryset.filter(title__icontains=search)
    # 排序 (默认 create_time desc) — v0.9.9 修复: 读 sort + order 2 个参数 (实战踩坑: 之前只读 sort, 忽略 order, 列表一直是升序)
    sort = request.POST.get("sort", "create_time")
    order = (request.POST.get("order", "desc") or "desc").lower()
    sort_field = sort.lstrip("-")
    if sort_field in ("id", "title", "status", "create_time", "user_name"):
        if order == "desc" and not sort.startswith("-"):
            sort = "-" + sort_field
        elif order == "asc" and sort.startswith("-"):
            sort = sort_field
        queryset = queryset.order_by(sort)

    rows_data = list(queryset[offset:offset + limit].values(
        "id", "title", "user_name", "user_display", "instance_id",
        "db_name", "export_format", "status", "create_time",
        "approved_at", "finished_at", "file_size", "row_count", "file_path",
        "error_msg",
    ))
    # 补 instance_name + status_display
    instance_ids = set(r["instance_id"] for r in rows_data)
    inst_map = {i.id: i.instance_name for i in Instance.objects.filter(pk__in=instance_ids)}
    STATUS_DISPLAY = dict(SqlExportWorkflow.EXPORT_STATUS_CHOICES)
    for r in rows_data:
        r["instance_name"] = inst_map.get(r["instance_id"], "")
        r["status_display"] = STATUS_DISPLAY.get(r["status"], "未知")
        # 时间 ISO 格式
        r["create_time"] = r["create_time"].strftime("%Y-%m-%d %H:%M:%S") if r["create_time"] else ""
        r["approved_at"] = r["approved_at"].strftime("%Y-%m-%d %H:%M:%S") if r["approved_at"] else ""
        r["finished_at"] = r["finished_at"].strftime("%Y-%m-%d %H:%M:%S") if r["finished_at"] else ""
    return JsonResponse({"total": total, "rows": rows_data})


## CUSTOM-MODIFIED: v0.9.7 (DBA-bug 39) 列表导出按钮 - 导出当前查询结果到 XLSX @ 2026-10-13 @ mavis
## 关联: docs/changelogs/2026-10-13_v0.9.7-sqlexport-list-export.md
## 业务: 10/13 15:30 阿达叔叔截图 mkq /sqlexportworkflow/ 看到 22 条全量, 提需求
##       (1) 列表分页 20 条 (已 v0.9.6 修, 强刷后 1-20/20 OK)
##       (2) 列表导出按钮 - 导出当前查询结果 (status/search 过滤同步) 到 XLSX
## 修法: 新增 sqlexport_list_export view, 复用 sqlexport_list 4 档权限 (superuser/view_all/自己提/自己审过+需要审)
##       走 openpyxl 写 XLSX, 跟前端 sqlexportworkflow.html toolbar 导出按钮对接
## 实战: 走 POST (跟 sqlexport_list 一致, CSRF 友好), 不走 GET (URL 受 gunicorn 4094 限制, 实战 v0.9.5 教训)
## 实战字段: ID/工单名称/申请人/工单组/目标实例/数据库/格式/状态/审批人/创建时间/审批通过时间/完成时间/文件大小/导出行数/错误信息
@permission_required("sql.menu_sqlexportworkflow", raise_exception=True)
def sqlexport_list_export(request):
    """数据导出工单列表导出 XLSX (v0.9.7 新增, 复用 sqlexport_list 4 档权限)
    入参 (POST form): status / search (跟列表 1:1 同步过滤)
    返回: XLSX 二进制流 (Content-Disposition: attachment)
    """
    import io
    from datetime import datetime
    from openpyxl import Workbook
    from openpyxl.styles import Font, Alignment, PatternFill
    from django.http import HttpResponse

    user = request.user
    # 4 档权限过滤 (跟 sqlexport_list view 一致, 实战 v0.9.6 固化)
    if user.is_superuser or user.has_perm("sql.sqlexport_view_all"):
        # 1+2 档: superuser / view_all perm 全看
        queryset = SqlExportWorkflow.objects.all()
    else:
        # 3+4 档: 自己提 + 自己审过 + 需要审 (Q union, 跟 sqlexportworkflow view 一致)
        from django.db.models import Q
        from sql.models import WorkflowAudit, WorkflowAuditDetail
        from common.utils.const import WorkflowType
        q = Q(user_name=user.username)  # 3 档: 自己提的
        # 4 档 A: 自己审批过的 (WorkflowAuditDetail.audit_user=user, status in [1,2])
        audit_ids_approved = list(WorkflowAuditDetail.objects.filter(
            audit_user=user.username, audit_status__in=[1, 2]
        ).values_list('audit_id', flat=True))
        approved_export_ids = list(WorkflowAudit.objects.filter(
            audit_id__in=audit_ids_approved, workflow_type=WorkflowType.SQL_EXPORT
        ).values_list('workflow_id', flat=True))
        q |= Q(id__in=approved_export_ids)
        # 4 档 B: v0.9.11 (DBA-bug 44) 收紧 — 匹配 WorkflowAudit.current_audit (当前待审 group) 不是 SqlExportWorkflow.audit_auth_groups (完整审批流)
        ## CUSTOM-MODIFIED: v0.9.11 列表 4 档 B 收紧 @ 2026-10-14 @ mavis
        ## 关联: docs/changelogs/2026-10-14_v0.9.11-sqlexport-list-perm-b.md
        ## 业务: 10/14 16:43 阿达叔叔截图 dhy 看到 6 条别人工单 (v0.9 4 档 B 匹配完整审批流, 任何研发组长组的人都能看所有 SQL_EXPORT)
        ## 修法: 匹配 WorkflowAudit.current_audit (当前待审 group) 且工单 status=0 (待审核), 只看"现在轮到我审的"
        ## 实战 (跨项目): 工单权限过滤要按"当前实际待审"算, 不能按"完整审批流"算 (实战踩坑 v0.9.11 固化)
        user_group_ids = list(user.groups.values_list('id', flat=True))
        user_group_ids_str = [str(gid) for gid in user_group_ids]
        if user_group_ids_str:
            audit_ids_need_review = list(WorkflowAudit.objects.filter(
                workflow_type=WorkflowType.SQL_EXPORT,
                current_audit__in=user_group_ids_str,
            ).values_list('workflow_id', flat=True))
            # 限定工单 status=0 (待审核), 排除已审完 / 已撤回 / 失败
            export_ids_need_review = list(SqlExportWorkflow.objects.filter(
                id__in=audit_ids_need_review, status=0,
            ).values_list('id', flat=True))
            q |= Q(id__in=export_ids_need_review)
        queryset = SqlExportWorkflow.objects.filter(q).distinct()
    # status 过滤 (跟列表 1:1, 实战 v0.9.4 固化)
    status_filter = request.POST.get("status")
    if status_filter not in (None, ""):
        try:
            queryset = queryset.filter(status=int(status_filter))
        except (TypeError, ValueError):
            pass
    # 时间范围过滤 (跟列表 1:1 一致) — v0.9.10 跟 sqlexport_list 同步
    ## CUSTOM-MODIFIED: v0.9.10 时间范围筛选 @ 2026-10-14 @ mavis
    ## 关联: docs/changelogs/2026-10-14_v0.9.10-sqlexport-time-range.md
    from django.utils import timezone as _tz
    from datetime import timedelta as _td
    time_range = request.POST.get("time_range", "all")
    if time_range in ("today", "week", "month"):
        _now = _tz.now()
        if time_range == "today":
            _start = _now.replace(hour=0, minute=0, second=0, microsecond=0)
        elif time_range == "week":
            _start = (_now - _td(days=_now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        elif time_range == "month":
            _start = _now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        queryset = queryset.filter(create_time__gte=_start)
    # search 过滤 (跟列表 1:1, 实战按 title 模糊匹配)
    search = (request.POST.get("search") or "").strip()
    if search:
        queryset = queryset.filter(title__icontains=search)
    # 排序 (跟列表 1:1 一致) — v0.9.9 跟 sqlexport_list 同步读 sort + order
    sort = request.POST.get("sort", "create_time")
    order = (request.POST.get("order", "desc") or "desc").lower()
    sort_field = sort.lstrip("-")
    if sort_field in ("id", "title", "status", "create_time", "user_name"):
        if order == "desc" and not sort.startswith("-"):
            sort = "-" + sort_field
        elif order == "asc" and sort.startswith("-"):
            sort = sort_field
        queryset = queryset.order_by(sort)
    # 实战: 列表导出走全量 (不分页), 10w+ 行用 openpyxl write_only=True
    rows = list(queryset.values(
        "id", "title", "user_name", "user_display", "group_name",
        "instance_id", "db_name", "export_format", "status",
        "audit_user", "create_time", "approved_at", "finished_at",
        "file_size", "row_count", "error_msg",
    ))
    # 补 instance_name (批量查, 减少 query)
    instance_ids = set(r["instance_id"] for r in rows)
    inst_map = {i.id: i.instance_name for i in Instance.objects.filter(pk__in=instance_ids)}
    # 状态文案
    STATUS_DISPLAY = dict(SqlExportWorkflow.EXPORT_STATUS_CHOICES)

    # 写 XLSX (openpyxl Workbook, 小数据量直接 in-memory)
    ## 实战 134 dev 6 case 演练踩坑: Workbook(write_only=flag) 变量传参会丢数据行
    ##       实战只 append 1 行 (header), 数据行全丢, openpyxl 3.1.5 行为差异
    ## 修法: 不用变量传 write_only, 改 if/else 拆开 (A: write_only, B: 普通 + 样式 + 列宽)
    headers = [
        "工单ID", "工单名称", "申请人", "申请人中文名", "工单组",
        "目标实例", "数据库", "格式", "状态", "审批人",
        "创建时间", "审批通过时间", "完成时间", "文件大小", "导出行数", "错误信息",
    ]

    def format_size(size_bytes):
        if not size_bytes or size_bytes <= 0:
            return ""
        if size_bytes < 1024:
            return f"{size_bytes} B"
        if size_bytes < 1024 * 1024:
            return f"{size_bytes / 1024:.2f} KB"
        return f"{size_bytes / 1024 / 1024:.2f} MB"

    def fmt_time(t):
        return t.strftime("%Y-%m-%d %H:%M:%S") if t else ""

    def build_row(r):
        return [
            r["id"],
            r["title"] or "",
            r["user_name"] or "",
            r["user_display"] or "",
            r["group_name"] or "",
            inst_map.get(r["instance_id"], ""),
            r["db_name"] or "",
            (r["export_format"] or "").upper(),
            STATUS_DISPLAY.get(r["status"], "未知"),
            r["audit_user"] or "",
            fmt_time(r["create_time"]),
            fmt_time(r["approved_at"]),
            fmt_time(r["finished_at"]),
            format_size(r["file_size"]),
            r["row_count"] or 0,
            (r["error_msg"] or "")[:2000],  # 错误信息截断, 避免单格爆 Excel 限制
        ]

    if len(rows) > 5000:
        # 实战: 大数据量走 write_only 模式, 不支持样式/列宽
        wb = Workbook(write_only=True)
        ws = wb.create_sheet("数据导出工单")
        ws.append(headers)
        for r in rows:
            ws.append(build_row(r))
    else:
        # 实战: 小数据量走普通模式, 表头加粗 + 冻结首行 + 列宽
        wb = Workbook()
        ws = wb.active
        ws.title = "数据导出工单"
        ws.append(headers)
        # 表头加粗 + 背景
        for cell in ws[1]:
            cell.font = Font(bold=True)
            cell.fill = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")
            cell.alignment = Alignment(horizontal="center", vertical="center")
        for r in rows:
            ws.append(build_row(r))
        # 冻结首行
        ws.freeze_panes = "A2"
        # 列宽自适应
        from openpyxl.utils import get_column_letter
        col_widths = [8, 30, 12, 12, 15, 18, 15, 8, 10, 12, 18, 18, 18, 12, 10, 30]
        for idx, width in enumerate(col_widths, 1):
            ws.column_dimensions[get_column_letter(idx)].width = width

    # 写到内存
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    # 实战: 文件名带时间戳, 避免多次导出冲突
    filename = f"sqlexport_list_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    response = HttpResponse(
        buf.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Content-Length"] = len(buf.getvalue())
    return response


@permission_required("sql.sql_submit", raise_exception=True)
def submit_sql(request):
    """提交SQL的页面"""
    user = request.user
    # 获取组信息
    group_list = user_groups(user)

    # 获取系统配置
    archer_config = SysConfig()

    # 主动创建标签
    InstanceTag.objects.get_or_create(
        tag_code="can_write", defaults={"tag_name": "支持上线", "active": True}
    )

    ## CUSTOM-MODIFIED: v0.3.0-beta 提交页 "启用 gh-ost" 勾选联动 —— 模板用 enable_ghost
    ## @ 2026-08-10 @ mavis
    enable_ghost = bool(getattr(settings, "CUSTOM_GH_OST_ENABLED", False))

    context = {
        "group_list": group_list,
        "enable_backup_switch": archer_config.get("enable_backup_switch"),
        "engines": engine_map,
        "enable_ghost": enable_ghost,
    }
    return render(request, "sqlsubmit.html", context)


def _workflow_sql_text(workflow: SqlWorkflow) -> str:
    """拿工单的 SQL 文本, 兼容老工单无 content 行的情况."""
    try:
        return workflow.sqlworkflowcontent.sql_content or ""
    except SqlWorkflowContent.DoesNotExist:
        return ""


def _parse_first_alter(sql_content: str) -> dict:
    """简化版 ALTER 解析, 拿 db + table.

    跟 gh-ost 的 _parse_first_alter 等价, 这里不引跨 app 函数避免启动期循环.
    返回 {"db": str|None, "table": str|None, "full": str|None}, 失败返 None.

    9/11 DBA-bug-1 修法: 预处理 SQL, 去掉 use/注释/空行后再 re.match.
    8/26 漏测: 8 个单元测试 case 都是单条干净 ALTER, 没覆盖 use + 注释前缀场景.
    9/11 实战踩坑 (wf#4803 业务方 drop index 工单): 真实 SQL 经常是
        use hly_platform;
        -- 删除无用索引 xxx
        ALTER TABLE waybill_union_carrier drop index idx_way_bill_id
    re.match 从字符串开头匹配, 看到 u/- 直接 NO MATCH, table=None, 大表 alert 不显示.
    修法: 逐行扫描, 跳过 use / -- 注释 / 空行, 找到第一个 ALTER 再 re.match.
    关联: docs/changelogs/2026-09-11_dba-bug-1-big-table-alert-drop-index-and-review-visibility.md

    9/11 DBA-bug-2 修法: regex 支持反引号 schema.
    9/11 实战踩坑 (consume_flow 5M+ 行 modify column 工单): 业务方 MySQL 客户端默认输出 `schema`.`table`,
    views.py regex 之前是 `[^`\s.()]+` 不接受反引号, 解析时把 `hly_billing` 当 table, consume_flow 丢了
    → 大表 alert 跟字段 diff 端点 /gh_ost/column_diff/ 不一致 (column_diff.py 早就有反引号支持).
    修法: regex schema 段 `\`?[^`\s.()]+\`?` 跟 column_diff.py:402-405 / :756-758 保持一致.
    关联: docs/changelogs/2026-09-11_dba-bug-2-big-table-alert-backtick-schema.md
    @ 2026-09-11 @ mavis

    ## CUSTOM-MODIFIED: 9/17 DBA-bug-10 加 CREATE INDEX 识别 (等价 ALTER) @ 2026-09-17 @ mavis
    ## 关联: docs/changelogs/2026-09-17_dba-bug-10-create-index-bypass-alter-check.md
    ## 根因 (9/17 16:59 wf#4849 实战): 业务方用 CREATE INDEX ... ON 业务方表 (170万行)
    ##       绕过 _parse_first_alter → 大表 alert / gh-ost 检测 / 字段 diff 全部失效
    ##       DBA 审核时没看到 170万行表锁表风险 (CREATE INDEX 在大表上会锁表 5-10 分钟)
    ## 修法: CREATE INDEX ... ON tbl ... 在 MySQL 等价于 ALTER TABLE ADD INDEX
    ##       同样属于表结构变更, 应走 ALTER 路径 (大表 alert + gh-ost)
    ##       关联 schema CREATE TABLE / VIEW / DATABASE 等还是归 _detect_non_alter
    """
    import re
    if not sql_content:
        return None
    # CUSTOM-MODIFIED: 9/11 DBA-bug-1 预处理 SQL 前缀 (use / -- 注释 / 空行)
    cleaned_lines = []
    for line in sql_content.splitlines():
        stripped = line.strip()
        ## CUSTOM-MODIFIED: DBA-bug-11 加 ## 注释跳过 (业务方习惯) @ 2026-09-21 @ mavis
        ## 关联: docs/changelogs/2026-09-21_dba-bug-11-precheck-hash-comment.md
        ## 根因: 业务方用 Python 风格 ## 注释, 老代码只识别 MySQL -- 注释
        ##       cleaned 开头是 ## 不匹配 ALTER regex → 字段 diff / 大表 alert 解析不到
        ## 修法: startswith("--") OR startswith("##") 都跳过
        if not stripped or stripped.startswith("--") or stripped.startswith("##"):
            continue
        if re.match(r"^\s*use\s+", stripped, re.IGNORECASE):
            continue
        cleaned_lines.append(stripped)
    cleaned = "\n".join(cleaned_lines).strip()
    # CUSTOM-MODIFIED: 9/11 DBA-bug-2 schema 段支持反引号 (跟 column_diff.py:402-405 保持一致)
    # 实战踩坑: 业务方 MySQL 客户端默认输出 `schema`.`table`, 老 regex [^`\s.()]+ 不接受反引号
    #          会把 `hly_billing` 当 table, consume_flow 丢了, 大表 alert 不触发
    # DBA-bug-10: ALTER TABLE / CREATE INDEX 分 2 个 regex, CREATE INDEX 跳过 idx_name + USING
    # 语法: ALTER TABLE tbl / CREATE [UNIQUE|FULLTEXT|SPATIAL] INDEX idx_name [USING type] ON tbl (col)
    m = re.match(
        r"^\s*ALTER\s+TABLE\s+`?(?P<schema>`?[^`\s.()]+`?\.)?`?(?P<table>[^`\s(]+)`?",
        cleaned,
        re.IGNORECASE,
    )
    if not m:
        # CREATE INDEX 跳过 idx_name + USING, 抓 ON 后面 table
        m = re.match(
            r"^\s*CREATE\s+(?:UNIQUE\s+|FULLTEXT\s+|SPATIAL\s+)?INDEX\s+`?[^`\s]+`?\s+"
            r"(?:USING\s+\w+\s+)?ON\s+"
            r"`?(?P<schema>`?[^`\s.()]+`?\.)?`?(?P<table>[^`\s(]+)`?",
            cleaned,
            re.IGNORECASE,
        )
    if not m:
        return None
    # DBA-bug-10: rstrip(".") 去掉 schema 段尾点 (regex 含 `\`?\.)` 抓了尾点)
    schema = (m.group("schema") or "").rstrip(".").strip("`")
    table = (m.group("table") or "").strip("`")
    return {"db": schema or None, "table": table or None, "full": cleaned}


## CUSTOM-MODIFIED: DBA-bug-9.5 加 _parse_all_alters 扫所有 ALTER @ 2026-09-16 @ mavis
## 关联: docs/changelogs/2026-09-16_dba-bug-9-ghost-multi-statement.md §实战接
## 根因: 业务方实测 wf#4841 类似工单 4 张大表, 但 _parse_first_alter 只解第一张,
##       big_table_alert 只检测第一张, 其他 3 张没大表提示
## 改法: 加 _parse_all_alters 扫所有 ALTER, 返回 list[{"db", "table", "full"}]
## CUSTOM-MODIFIED: 9/17 DBA-bug-10 加 CREATE INDEX 识别 @ 2026-09-17 @ mavis
## 关联: docs/changelogs/2026-09-17_dba-bug-10-create-index-bypass-alter-check.md
def _parse_all_alters(sql_content: str) -> list:
    """扫 SQL 内容里的所有 ALTER TABLE / CREATE INDEX (兼容 db.table / 反引号 / use + 注释前缀).

    Returns:
        list of {"db": str|None, "table": str|None, "full": str}
        空 SQL / 没 ALTER 或 CREATE INDEX 返 []
    """
    import re
    if not sql_content:
        return []
    result = []
    # 按 ; 切 + 跳过 use/注释/空行
    for raw_stmt in sql_content.split(";"):
        cleaned_lines = []
        for line in raw_stmt.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("--"):
                continue
            if re.match(r"^\s*use\s+", stripped, re.IGNORECASE):
                continue
            cleaned_lines.append(stripped)
        cleaned = "\n".join(cleaned_lines).strip()
        if not cleaned:
            continue
        # 复用 _parse_first_alter 的 regex
        # DBA-bug-10: ALTER TABLE / CREATE INDEX 分 2 个 regex (CREATE INDEX 跳过 idx_name)
        m = re.match(
            r"^\s*ALTER\s+TABLE\s+`?(?P<schema>`?[^`\s.()]+`?\.)?`?(?P<table>[^`\s(]+)`?",
            cleaned,
            re.IGNORECASE,
        )
        if not m:
            m = re.match(
                r"^\s*CREATE\s+(?:UNIQUE\s+|FULLTEXT\s+|SPATIAL\s+)?INDEX\s+`?[^`\s]+`?\s+"
                r"(?:USING\s+\w+\s+)?ON\s+"
                r"`?(?P<schema>`?[^`\s.()]+`?\.)?`?(?P<table>[^`\s(]+)`?",
                cleaned,
                re.IGNORECASE,
            )
        if m:
            schema = (m.group("schema") or "").rstrip(".").strip("`")
            table = (m.group("table") or "").strip("`")
            result.append({
                "db": schema or None,
                "table": table or None,
                "full": cleaned,
            })
    return result


## CUSTOM-MODIFIED: DBA-bug-9.5 加 _detect_non_alter 检测非 ALTER 类型 @ 2026-09-16 @ mavis
## 关联: docs/changelogs/2026-09-16_dba-bug-9-ghost-multi-statement.md §实战接
## 根因: 业务方实测工单含 CREATE TABLE + ALTER, backend 拒绝, 但前端 SQL 检测弹窗没显示
##       "请拆分独立工单" 提示
## 改法: 加 _detect_non_alter 扫 SQL 返回所有非 ALTER 类型 (CREATE/INSERT/UPDATE/DELETE)
## CUSTOM-MODIFIED: 9/17 DBA-bug-10 CREATE INDEX 不归 CREATE (等价 ALTER) @ 2026-09-17 @ mavis
## 关联: docs/changelogs/2026-09-17_dba-bug-10-create-index-bypass-alter-check.md
def _detect_non_alter(sql_content: str) -> list:
    """扫 SQL 内容里所有非 ALTER TABLE 语句 (CREATE TABLE/VIEW/DB + INSERT/UPDATE/DELETE/USE).

    CREATE INDEX 视为 ALTER 类 (等价 ALTER TABLE ADD INDEX), 不归入 non_alter.

    Returns:
        list of {"stmt_type": "CREATE"|"INSERT"|"UPDATE"|"DELETE", "full": str (前 200 字符)}
        空 SQL / 全是 ALTER/CREATE INDEX/USE 返 []
    """
    import re
    if not sql_content:
        return []
    result = []
    for raw_stmt in sql_content.split(";"):
        cleaned_lines = []
        for line in raw_stmt.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("--"):
                continue
            cleaned_lines.append(stripped)
        cleaned = "\n".join(cleaned_lines).strip()
        if not cleaned:
            continue
        # 取首 token
        first_word = cleaned.split()[0].upper() if cleaned.split() else ""
        if first_word == "CREATE":
            # DBA-bug-10: CREATE INDEX 等价 ALTER, 不归 CREATE 类
            # CREATE TABLE/VIEW/DATABASE/FUNCTION/PROCEDURE/TRIGGER 等才是真正的非 ALTER
            if re.match(r"^\s*CREATE\s+(?:UNIQUE\s+|FULLTEXT\s+|SPATIAL\s+)?INDEX\b",
                        cleaned, re.IGNORECASE):
                continue  # 跳过, 不归入 non_alter
            result.append({
                "stmt_type": "CREATE",
                "full": cleaned[:200] + ("..." if len(cleaned) > 200 else ""),
            })
        elif first_word in ("INSERT", "UPDATE", "DELETE"):
            result.append({
                "stmt_type": first_word,
                "full": cleaned[:200] + ("..." if len(cleaned) > 200 else ""),
            })
    return result


## CUSTOM-MODIFIED: v1 优化加 _check_mixed_ddl 混合 DDL 检测 @ 2026-09-17 @ mavis
## 关联: docs/changelogs/2026-09-17_v1-optimize-mixed-ddl-block-submit.md
## 业务: 9/16 wf#4841 业务方工单含 4 CREATE + 4 ALTER, 旧提醒无效, 业务方还是提交, 工单显示"成功"
##       但实际 7/8 失败 (CREATE 丢失, 9/16 阿达叔叔拍板)
## 修法: 检测到混合 DDL (CREATE/INSERT/UPDATE/DELETE + ALTER) → return ok=False, 前端 disable 提交
##       + 后端 WorkflowList.post() 兜底 reject, 不让混合 DDL 工单提交
## 适用: 所有工单 (不限于 gh-ost, 普通工单也禁)
## CUSTOM-MODIFIED: 9/17 DBA-bug-10 CREATE INDEX 归 ALTER 类 (不算混合) @ 2026-09-17 @ mavis
## 关联: docs/changelogs/2026-09-17_dba-bug-10-create-index-bypass-alter-check.md
def _check_mixed_ddl(sql_content: str) -> dict:
    """扫 SQL 内容检测是否含混合 DDL (CREATE TABLE/VIEW/DB + INSERT/UPDATE/DELETE + ALTER).

    CREATE INDEX 视为 ALTER 类 (等价 ALTER TABLE ADD INDEX), 不算混合.

    Returns:
        {"ok": True} 全 ALTER 或全 CREATE/INSERT/UPDATE/DELETE (单类) → 允许
        {"ok": False, "error": str, "alter_count": int, "other_count": int,
         "types": list[str]} 混合 DDL → 拒绝 + 业务方必须拆单
    """
    if not sql_content:
        return {"ok": True}
    types_seen = set()
    for raw_stmt in sql_content.split(";"):
        cleaned_lines = []
        for line in raw_stmt.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("--"):
                continue
            cleaned_lines.append(stripped)
        cleaned = "\n".join(cleaned_lines).strip()
        if not cleaned:
            continue
        first_word = cleaned.split()[0].upper() if cleaned.split() else ""
        if first_word == "ALTER":
            types_seen.add("ALTER")
        elif first_word == "CREATE":
            # DBA-bug-10: CREATE INDEX 等价 ALTER, 归 ALTER 类 (不算混合)
            import re as _re
            if _re.match(r"^\s*CREATE\s+(?:UNIQUE\s+|FULLTEXT\s+|SPATIAL\s+)?INDEX\b",
                         cleaned, _re.IGNORECASE):
                types_seen.add("ALTER")
            else:
                types_seen.add("CREATE")
        elif first_word in ("INSERT", "UPDATE", "DELETE"):
            types_seen.add(first_word)
    has_alter = "ALTER" in types_seen
    has_other = bool(types_seen - {"ALTER"})  # CREATE / INSERT / UPDATE / DELETE
    if has_alter and has_other:
        other_types = sorted(types_seen - {"ALTER"})
        return {
            "ok": False,
            "error": (
                f"工单含混合 DDL (ALTER + {', '.join(other_types)}), "
                f"请拆分成独立工单: CREATE/INSERT/UPDATE/DELETE 单独提交, "
                f"ALTER 单独提交"
            ),
            "alter_count": 1,
            "other_count": len(other_types),
            "types": list(types_seen),
        }
    return {"ok": True}


def _get_table_size_info(instance, db_name: str, table_name: str) -> dict:
    """CUSTOM: 查 instance 库的某表大小 + 行数.

    返回 {"rows": int, "size_mb": float, "table_name": str}, 查不到返 None.
    用于大表 DDL 防呆检测 (详情页红色 alert + 立即执行 confirm).
    """
    import logging
    logger = logging.getLogger("default")
    if not (instance and db_name and table_name):
        return None
    try:
        # 用 PyMySQL 直连 (走 instance user/password 凭据, 兼容 ssh tunnel 通过查询 engine)
        from sql.models import Instance
        # 取明文凭据
        user, password = instance.get_username_password() if hasattr(instance, "get_username_password") else (instance.user, instance.password)
        host = instance.host
        port = instance.port
        import pymysql
        conn = pymysql.connect(
            host=host, port=port, user=user, password=password,
            database=db_name, connect_timeout=5, autocommit=True,
        )
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT TABLE_ROWS, DATA_LENGTH + INDEX_LENGTH "
                    "FROM information_schema.tables "
                    "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
                    (db_name, table_name),
                )
                row = cur.fetchone()
                if not row:
                    return None
                rows = int(row[0] or 0)
                size_bytes = int(row[1] or 0)
                return {
                    "rows": rows,
                    "size_mb": round(size_bytes / 1024 / 1024, 1),
                    "table_name": table_name,
                }
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        logger.exception("_get_table_size_info failed: %s.%s", db_name, table_name)
        return None


def detail(request, workflow_id):
    """展示SQL工单详细页面"""
    workflow_detail = get_object_or_404(SqlWorkflow, pk=workflow_id)
    audit_handler = AuditV2(workflow=workflow_detail)
    if not can_view(request.user, workflow_id):
        raise PermissionDenied
    review_info = audit_handler.get_review_info()

    ## CUSTOM-MODIFIED: 上线批次顺序卡点 —— 工单详情页区块数据 @ 2026-12-25 @ mavis
    ## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §6.3
    ## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase1.md
    ## 取数逻辑放在 release_batch app 的 services/board.py（不在上游文件里写业务逻辑）；
    ## app 未启用 / 判定出错时返回 in_batch=False ⇒ 详情页与改动前完全一致。
    ## CUSTOM-MODIFIED: 2026-12-29 传 request.user（工单标识要按权限打码）@ mavis
    ## 关联变更: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.7
    try:
        from sql.extensions.release_batch.services.board import (
            build_workflow_context,
        )

        release_batch_ctx = build_workflow_context(workflow_detail, request.user)
    except Exception:  # pragma: no cover —— 功能未启用时零侵入
        logger.error("上线批次详情页上下文异常: %s", traceback.format_exc())
        release_batch_ctx = {"in_batch": False}

    ## CUSTOM-MODIFIED: v0.3.0-beta 接前端 UI —— 详情页展示 gh-ost 启用按钮 / 进度面板
    ## 关键修复: 必须前移到 is_can_execute 计算之前，否则 Python UnboundLocalError
    ## 关联设计: docs/designs/2026-08-05_gh-ost-product-design.html §启用 gh-ost
    ## @ 2026-08-10 @ mavis
    ## CUSTOM-MODIFIED: v0.3.0-beta 审批守卫 + lazy auto-enable
    ## - 去掉 manreviewing: 审批前不能点启用 (用户报的真 bug)
    ## - lazy auto-enable: enable_gh_ost=True + status=review_pass + 没 task → 渲染前自动调 _enable_ghost_for_workflow
    ## 关联 changelog: docs/changelogs/2026-08-11_gh-ost-approval-gating.md
    ## @ 2026-08-11 @ mavis
    has_ghost_task = False
    can_enable_ghost = False
    ghost_task = None
    has_active_ghost_task = False  # active task 在跑时禁用原路径"立即执行"按钮
    ghost_task_is_terminal = False  # 终态历史 (UI 区分 active vs terminal)
    ## CUSTOM-MODIFIED: DBA-bug-13 加 has_native_alter 守卫 + 已加入小表原生 ALTER 队列 状态 @ 2026-09-22 @ mavis
    ## 关联: docs/changelogs/2026-09-22_dba-bug-13-mirror-ef-loop-button.md
    ## 根因 (9/22 wf#4873): enable 后端判 smart 模式 + size_info 查到的表 < 10w 行 → 加入 small_alters
    ##       但**不创建 DdlGhostTask** → 返 ok=True 但 0 task
    ##       前端 location.reload() 后 has_ghost_task=False → 又显示"启用 gh-ost"按钮 → 业务方循环点
    ## 修法: can_enable_ghost 加 `not has_native_alter` 守卫 + UI 显示"已加入小表原生 ALTER 队列"
    has_native_alter = False

    # CUSTOM: v0.3.0-beta 大表 DDL 防呆 —— 解析首条 ALTER 查表大小
    ## 业务: 防止 RD 漏勾 gh-ost 时 DBA 走原路径"立即执行" 锁表
    ## 阈值: 行数 ≥ 10w 或 大小 ≥ 100MB 视为大表
    ## @ 2026-08-11 @ mavis
    big_table_alert = None  # None or dict{rows, size_mb, table_name}
    ## CUSTOM-MODIFIED: DBA-bug-9.5 加 big_tables 列表 (所有大表) @ 2026-09-16 @ mavis
    ## 关联: docs/changelogs/2026-09-16_dba-bug-9-ghost-multi-statement.md §实战接
    ## 根因: 业务方实测 wf#4841 类似工单 4 张大表, 旧版只检测第一张 (因为 _parse_first_alter),
    ##       其他 3 张没大表提示, 审批人/DBA 漏看风险
    ## 改法: 扫所有 ALTER, 每张表都查大小, 顶层 big_table_alert 取第一张触发 (兼容老 detail.html),
    ##       big_tables 列表含所有大表 (前端 detail.html 循环展示)
    big_tables = []  # list of dict{rows, size_mb, table_name}
    ## CUSTOM-MODIFIED: 2026-12-10 加 alter_count @ mavis
    ## 关联: docs/changelogs/2026-12-10_big-table-alert-threshold-display-mismatch.md
    ## 业务: detail.html 的多表告警块写的是 "{{ alter_count|default:"多" }} 条 ALTER",
    ##       但 alter_count 从来没进过 context -> 永远显示"共 多条 ALTER" (12/10 wf#5226 实测)。
    ## 修法: 把扫到的 ALTER 条数传进 context。
    alter_count = 0
    ## CUSTOM-MODIFIED: 9/11 DBA-bug-1 状态限制放宽 (审批中 + 审批通过 + 已完成 都检测) @ 2026-09-11 @ mavis
    ## 业务: 审批人在 workflow_manreviewing 状态就要看到大表提示 (而不是审批通过后才看到)
    ## 8/11 v0.3.0-beta 设计初心是 DBA 兜底 (审批通过后 DBA 执行前才提示), 漏了审批人防呆
    ## 9/11 实战踩坑: 阿达叔叔翻 wf#4803 (已正常结束) 详情页, 大表 alert 完全没有 (回看历史工单也看不到)
    ## 修法: status in (manreviewing, review_pass, finish, finish_manual) 都触发
    ## 关联: docs/changelogs/2026-09-11_dba-bug-1-big-table-alert-drop-index-and-review-visibility.md
    status_for_alert = workflow_detail.status in (
        "workflow_manreviewing",
        "workflow_review_pass",
        "workflow_finish",
        "workflow_finish_manual",
    )
    ## CUSTOM-MODIFIED: DBA-bug-9.5 加 non_alter_stmts 检测 @ 2026-09-16 @ mavis
    ## 业务: 工单含 CREATE/INSERT/UPDATE/DELETE 时, 在详情页提示"gh-ost 模式不支持, 请拆分"
    ## CUSTOM-MODIFIED: DBA-bug-9.5b 加 enable_gh_ost 守卫 @ 2026-09-17 @ mavis
    ## 业务: 工单没勾 gh-ost 时, 不该显示"gh-ost 模式不支持"警告 (无关场景)
    ## 实战 (9/17 wf#4848): 业务方先含 CREATE+ALTER 提交, 后删 ALTER 只剩 CREATE, 警告一直显示
    ## 修法: enable_gh_ost=False 时, non_alter_stmts 设为空, detail.html 不渲染警告块
    non_alter_stmts = []  # list of dict{stmt_type, full}
    if status_for_alert and getattr(workflow_detail, "enable_gh_ost", False):
        try:
            sql_text = _workflow_sql_text(workflow_detail)
            # DBA-bug-9.5: 扫所有 ALTER, 不是只第一张
            all_alters = _parse_all_alters(sql_text)
            alter_count = len(all_alters)
            for stmt in all_alters:
                if not stmt.get("table"):
                    continue
                ## CUSTOM-MODIFIED: DBA-bug-48 改走统一风险评估 @ 2026-10-21 @ mavis
                ## 关联: docs/changelogs/2026-10-21_dba-bug-48-risk-tiered-threshold.md
                ## 业务: 老代码在这里自己读阈值判断, 与 ddl_gh_ost/views.py 的 smart 分流
                ##       是**两份独立实现**, 容易漂移 (DBA-bug 47 加 INSTANT 短路时这两边
                ##       就已经不同步了)。现统一调 table_risk.build_big_table_alert,
                ##       保证"页面红色告警"与"实际分流"永远一致。
                try:
                    from sql.extensions.ddl_gh_ost.services.table_risk import (
                        build_big_table_alert,
                    )
                    alert = build_big_table_alert(
                        instance=workflow_detail.instance,
                        db_name=stmt.get("db") or workflow_detail.db_name,
                        table_name=stmt["table"],
                        alter_sql=stmt["full"],
                    )
                except Exception:  # noqa: BLE001
                    logger.warning("DBA-bug-48 big_table_alert failed: %s.%s",
                                   stmt.get("db"), stmt["table"], exc_info=True)
                    alert = None
                if alert:
                    big_tables.append(alert)
                    if big_table_alert is None:
                        big_table_alert = alert  # 兼容老字段
            # DBA-bug-9.5: 检测非 ALTER
            non_alter_stmts = _detect_non_alter(sql_text)
        except Exception:  # noqa: BLE001
            logger.exception("big_table_alter detect crashed: wf=%s", workflow_detail.id)

    if getattr(settings, "CUSTOM_GH_OST_ENABLED", False):
        from sql.extensions.ddl_gh_ost.models import DdlGhostTask

        # ===== lazy auto-enable: 审批通过 + 提交人勾了 gh-ost → 自动启用 =====
        if (
            getattr(workflow_detail, "enable_gh_ost", False)
            and workflow_detail.status == "workflow_review_pass"
        ):
            try:
                existing = DdlGhostTask.objects.filter(workflow=workflow_detail).first()
                if existing is None:
                    # 审批通过且没 task → 自动启用
                    from sql.extensions.ddl_gh_ost.views import _enable_ghost_for_workflow
                    auto_result = _enable_ghost_for_workflow(
                        workflow_detail, created_by=f"lazy-auto(提交人={workflow_detail.engineer})"
                    )
                    if not auto_result.get("ok"):
                        # 不阻塞详情页渲染, 记录 warning
                        logger.warning(
                            "lazy auto-enable failed: wf=%s result=%s",
                            workflow_detail.id, auto_result,
                        )
            except Exception:  # noqa: BLE001
                logger.exception("lazy auto-enable crashed: wf=%s", workflow_detail.id)

        # ===== CUSTOM-MODIFIED: DBA-bug-9 改成 query 多个, 取最新 + list @ 2026-09-16 @ mavis
        ## 关联: docs/changelogs/2026-09-16_dba-bug-9-ghost-multi-statement.md
        ## 业务: 一个工单可能含多条 ALTER TABLE, 每个 ALTER 一个 ghost task
        ##       ghost_task 字段保留兼容 (= 第一个 task), ghost_tasks = 全部 task 列表
        ghost_tasks = list(
            DdlGhostTask.objects.filter(
                workflow=workflow_detail, task_type="ghost",
            ).order_by("statement_index", "id")
        )
        has_ghost_task = bool(ghost_tasks)
        # ghost_task 兼容老代码 (取第一个)
        ghost_task = ghost_tasks[0] if ghost_tasks else None
        ghost_task_is_terminal = (
            all(t.is_terminal for t in ghost_tasks) if ghost_tasks else False
        )
        # active = 至少有一个 task 在跑
        ## CUSTOM-MODIFIED: 2026-11-30 precheck_failed 不再算 active @ mavis
        ## 关联: docs/changelogs/2026-11-30_ddl-ghost-precheck-failed-deadlock.md
        ## 业务: precheck_failed 的语义是「死在预检阶段」, 不是「在跑」——
        ##       没有 gh-ost 进程 / 没有 PID / started_at 为空, 它永远不会自己动。
        ##       老代码把它算进 active ⇒ is_can_execute 永远 False ⇒ 「立即执行」按钮消失,
        ##       而 cancel 后端支持它、前端按钮却不显示, retry 白名单也不含它
        ##       ⇒ 工单彻底死锁 (审核通过却谁都执行不了)。
        ## 修法: 从 active 里摘掉, 单独用 has_precheck_failed_ghost_task 标记,
        ##       由 detail.html 显示告警块 + 给出「重新预检并重试 / 取消迁移」两个出口。
        ## 安全: precheck 6 项里只有 table_type 失败时普通 ALTER 才有锁表风险,
        ##       告警块里对该项单独标红提示。
        has_active_ghost_task = any(
            t.status in ("queued", "running", "cut_over")
            for t in ghost_tasks
        )
        active_ghost_tasks = [
            t for t in ghost_tasks
            if t.status in ("queued", "running", "cut_over")
        ]
        # 预检失败 (已终止, 等 DBA 决策: 重试 or 取消走普通执行)
        precheck_failed_ghost_tasks = [
            t for t in ghost_tasks if t.status == "precheck_failed"
        ]
        has_precheck_failed_ghost_task = bool(precheck_failed_ghost_tasks)
        # 启用条件: superuser / DBA 组 / 工单 submitter
        from django.contrib.auth.models import Group
        user = request.user
        is_submitter = (user.username == workflow_detail.engineer)
        is_dba_group = user.groups.filter(name__in=["DBA", "DBA组长"]).exists()
        # 已存在 task (不论 active/terminal) → 不再显示"启用"按钮
        # 终态 task 想要重启用走 /gh_ost/retry/ 端点 (仅 failed/cancelled 可用)
        # CUSTOM-MODIFIED: 审批守卫 —— 去掉 manreviewing, 仅 review_pass + timingtask
        # CUSTOM-MODIFIED: v0.3.0-beta DBA 兜底 —— 任何有 sql.sql_review 权限的 DBA 都能启用
        ## 业务背景: DBA 是兜底角色, RD 漏勾 gh-ost 时 DBA 必须能启用, 不能让流程卡住
        ## 134 dev 上 DBA user 没绑 "DBA"/"DBA组长" auth_group, 改用 has_perm 更准
        ## @ 2026-08-11 @ mavis
        ## CUSTOM-MODIFIED: DBA-bug-13 can_enable_ghost 加 not has_native_alter 守卫 @ 2026-09-22 @ mavis
        ## 业务: 已加入 small_alters (smart 模式小表原生) 的工单, 不能再点"启用 gh-ost"按钮
        ##       否则 enable 端点会再次加入 small_alters (重复, 浪费资源)
        ##       + UI 又显示按钮 → 业务方循环点
        ## CUSTOM-MODIFIED: 2026-11-30 has_native_alter 加 has_ghost_task 守卫 @ mavis
        ## 关联: docs/changelogs/2026-11-30_ddl-ghost-precheck-failed-deadlock.md
        ## 业务: native_alter_results 只被 gh-ost 的 start 端点消费。没有 ghost task
        ##       就没有 start, 这些记录**永远不会执行** (修复前写入的存量工单同此)。
        ##       => 只有确实有 gh-ost 任务时, 小表原生队列才算"存在"。
        has_native_alter = bool(workflow_detail.native_alter_results) and has_ghost_task
        ## CUSTOM-MODIFIED: 2026-11-30 can_enable_ghost 加 not enable_gh_ost 守卫 @ mavis
        ## 关联: docs/changelogs/2026-11-30_ddl-ghost-precheck-failed-deadlock.md
        ## 业务: enable_gh_ost=True 说明提交人**已经申请过** gh-ost, lazy auto-enable
        ##       已经处理过 (能建 task 就建, 判成 INSTANT 就不建)。
        ##       再显示「启用 gh-ost」按钮, 业务方/DBA 点它 -> 重新判一遍 -> 还是
        ##       INSTANT -> 还是不建 task -> 什么都不会发生 (纯浪费 + 困惑)。
        ##       改动 5 (没有 ghost task 时不写 native_alter_results) 让 has_native_alter
        ##       变 False, 不加这道守卫就会重新造出一个循环点。
        ## 修法: 只在提交人**没勾** gh-ost 时才显示「启用 gh-ost」按钮 (DBA 兜底路径)。
        can_enable_ghost = (
            (user.is_superuser
             or user.has_perm("sql.sql_review")  # DBA 兜底: 有审阅 perm 就能启用
             or is_dba_group                      # 兼容老路径: auth_group 是 DBA/DBA组长
             or is_submitter)
            and workflow_detail.status in ("workflow_review_pass", "workflow_timingtask")
            and not has_ghost_task
            and not has_native_alter
            and not getattr(workflow_detail, "enable_gh_ost", False)
        )

    # 自动审批不通过的不需要获取下列信息
    if workflow_detail.status != "workflow_autoreviewwrong":
        # 是否可审核
        is_can_review = Audit.can_review(request.user, workflow_id, 2)
        # 是否可执行 TODO 这几个判断方法入参都修改为workflow对象，可减少多次数据库交互
        ## CUSTOM-MODIFIED: v0.3.0-beta 修复 gh-ost 与原路径"立即执行"冲突
        ## 关键修复: has_active_ghost_task=True 时禁用立即执行按钮，避免双 ALTER
        ## task 终态 (cancelled/failed/rolled_back) 后 has_active_ghost_task=False
        ## 立即执行按钮重新可见，DBA 可点"取消迁移"否决后走原路径
        ## @ 2026-08-10 @ mavis
        is_can_execute = can_execute(request.user, workflow_id) and not has_active_ghost_task
        # 是否可定时执行
        is_can_timingtask = can_timingtask(request.user, workflow_id)
        # 是否可取消
        is_can_cancel = can_cancel(request.user, workflow_id)
        # 是否可查看回滚信息
        is_can_rollback = can_rollback(request.user, workflow_id)

        # 获取审核日志
        try:
            audit_detail = Audit.detail_by_workflow_id(
                workflow_id=workflow_id,
                workflow_type=WorkflowType.SQL_REVIEW,
            )
            audit_id = audit_detail.audit_id
            last_operation_info = (
                Audit.logs(audit_id=audit_id).latest("id").operation_info
            )
        except Exception as e:
            logger.debug(f"无审核日志记录，错误信息{e}")
            last_operation_info = ""
    else:
        is_can_review = False
        is_can_execute = False
        is_can_timingtask = False
        is_can_cancel = False
        is_can_rollback = False
        last_operation_info = None

    # 获取定时执行任务信息
    if workflow_detail.status == "workflow_timingtask":
        job_id = Const.workflowJobprefix["sqlreview"] + "-" + str(workflow_id)
        job = task_info(job_id)
        if job:
            run_date = job.next_run
        else:
            run_date = ""
    else:
        run_date = ""

    # 添加当前审核人信息
    current_reviewers = []
    for node in review_info.nodes:
        if node.is_current_node == False:
            continue
        for user in node.group.user_set.filter(is_active=1):
            # 确保 group_name 和 group.name 类型一致
            group_names = [group.group_name for group in user_groups(user)]
            if workflow_detail.group_name in group_names:
                current_reviewers.append(user)

    # 获取是否开启手工执行确认
    manual = SysConfig().get("manual")

    ## CUSTOM-MODIFIED: v0.5.0 D9 阶段 1 DDL 跨库同步 镜像/源工单 alert 标识
    ## 业务: 业务 RD 拿到镜像工单时知道这是 v0.5.0 自动生成的, 能跳回源工单; 源工单页能看所有镜像工单
    ## 实战: D18 9/2 验证 /detail/119/ 发现镜像工单页没有 "🤖 镜像工单" 标识, 没有源工单 link, 用户看不出工单从哪来
    ## try/except 兜底: ddl_sync app 不可用 / 任何异常都不让 detail 500 (跟 W1-D3 §9.3 实战 1 信号 handler 兜底同套路)
    ## @ 2026-09-02 @ mavis
    ## CUSTOM-MODIFIED: D19 9/3 镜像工单直接显示 SQL (用户报"看不到提交的 SQL"反馈)
    ## 实战: wf#121 等审批状态, Archery detail.html 主表是 workflow_log (审核日志), 没审核日志行
    ## → 主表空, 完整 SQL 藏在 detailFormatter 子表展开里点不动
    ## 修法: 镜像工单 alert 块内直接展示 SQL 内容, 业务 RD 不用展开也能看到自动生成的 SQL
    ## @ 2026-09-03 @ mavis
    ddl_sync_as_target = None
    ddl_sync_as_source = []
    mirror_sql_content = None
    ## CUSTOM-MODIFIED: 2026-11-23 E9 @ mavis
    ## 关联: docs/changelogs/2026-11-23_ddl-sync-detail-only-mirror-workflows.md
    ## 跨库同步块**只展示真的生成了镜像工单的条目** (2026-09-02 原始设计如此)
    ## ddl_sync_block_state: done / progress / failed —— 徽标与 alert 颜色按镜像工单真实状态汇总
    ddl_sync_block_state = "done"
    try:
        from sql.extensions.ddl_sync.models import DdlSyncHistory
        ddl_sync_as_target = (
            DdlSyncHistory.objects
            .filter(target_workflow_id=workflow_id)
            .select_related(
                "pair", "source_workflow", "source_workflow__instance",
                "target_workflow", "target_workflow__instance",
            )
            .order_by("-created_at")
            .first()
        )
        ddl_sync_as_source = list(
            DdlSyncHistory.objects
            .filter(source_workflow_id=workflow_id)
            ## CUSTOM-MODIFIED: 2026-11-23 E9 @ mavis
            ## 关联: docs/changelogs/2026-11-23_ddl-sync-detail-only-mirror-workflows.md
            ## 只留真的生成了镜像工单的记录 —— 没生成镜像工单的**不展示**
            ## (不能改成按 sync_status 过滤: failed 的镜像工单必须让 DBA 看见)
            .exclude(target_workflow_id=None)
            .select_related(
                "pair", "target_workflow", "target_workflow__instance",
            )
            .order_by("-created_at")[:50]
        )
        ## CUSTOM-MODIFIED: 2026-11-23 渲染前补表名 + 汇总块状态 @ mavis
        ## 关联: docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md (表名兜底)
        ##           docs/changelogs/2026-11-23_ddl-sync-detail-only-mirror-workflows.md (块状态)
        ## 1) 表名兜底: 历史 history 行 table_name 是 '(未识别)', 用 ddl_text 在**内存里**
        ##    重新解析补上 —— **不写库** (历史数据不用刷, 跟 E3 审计日志 schema 归一化同套路)
        ## 2) 块状态: failed/rolled_back -> 异常; pending/syncing -> 联动中; 全 synced -> 已完成
        try:
            from sql.extensions.ddl_sync.services.sync_trigger import (
                _extract_statement_table,
            )

            _states = set()
            for _h in ddl_sync_as_source:
                if not _h.table_name or _h.table_name == "(未识别)":
                    _t = _extract_statement_table(_h.ddl_text or "", loose=True)
                    if _t:
                        _h.table_name = _t
                _states.add(_h.sync_status)
            if _states & {"failed", "rolled_back"}:
                ddl_sync_block_state = "failed"
            elif _states & {"pending", "syncing"}:
                ddl_sync_block_state = "progress"
            else:
                ddl_sync_block_state = "done"
        except Exception:
            logger.warning(
                "ddl_sync: 补表名/汇总块状态失败 (不影响页面渲染)",
                exc_info=True,
            )
        # 镜像工单直接展示 SQL (避开 Archery detail.html workflow_log 子表展开设计)
        if ddl_sync_as_target and ddl_sync_as_target.target_workflow_id:
            sql_content_obj = SqlWorkflowContent.objects.filter(
                workflow_id=ddl_sync_as_target.target_workflow_id
            ).first()
            if sql_content_obj:
                mirror_sql_content = sql_content_obj.sql_content
    except Exception:
        logger.exception("ddl_sync history lookup failed (likely ddl_sync app 不可用)")

    context = {
        "workflow_detail": workflow_detail,
        "current_reviewers": current_reviewers,
        "last_operation_info": last_operation_info,
        "is_can_review": is_can_review,
        "is_can_execute": is_can_execute,
        "is_can_timingtask": is_can_timingtask,
        "is_can_cancel": is_can_cancel,
        "is_can_rollback": is_can_rollback,
        "review_info": review_info,
        "manual": manual,
        "run_date": run_date,
        "has_ghost_task": has_ghost_task,
        "can_enable_ghost": can_enable_ghost,
        "ghost_task": ghost_task,
        "ghost_task_is_terminal": ghost_task_is_terminal,
        ## CUSTOM-MODIFIED: 2026-11-30 加 precheck_failed 上下文 @ mavis
        ## 关联: docs/changelogs/2026-11-30_ddl-ghost-precheck-failed-deadlock.md
        "has_precheck_failed_ghost_task": has_precheck_failed_ghost_task,
        "precheck_failed_ghost_tasks": precheck_failed_ghost_tasks,
        ## CUSTOM-MODIFIED: DBA-bug-13 加 has_native_alter 上下文 @ 2026-09-22 @ mavis
        ## 关联: docs/changelogs/2026-09-22_dba-bug-13-mirror-ef-loop-button.md
        "has_native_alter": has_native_alter,
        ## CUSTOM-MODIFIED: DBA-bug-9 多 task 列表字段 @ 2026-09-16 @ mavis
        ## 关联: docs/changelogs/2026-09-16_dba-bug-9-ghost-multi-statement.md
        "ghost_tasks": ghost_tasks,
        "active_ghost_tasks": active_ghost_tasks,
        # CUSTOM: 提交人申请 gh-ost 标记 (审批前显示"等审批", 审批后自动启用)
        "enable_gh_ost_marked": bool(getattr(workflow_detail, "enable_gh_ost", False)),
        # CUSTOM: 大表 DDL 防呆 (None = 不触发, dict = 触发红色 alert)
        "big_table_alert": big_table_alert,
        ## CUSTOM-MODIFIED: 2026-12-10 加 alter_count @ mavis
        ## 关联: docs/changelogs/2026-12-10_big-table-alert-threshold-display-mismatch.md
        ## 业务: detail.html 多表告警块要显示真实 ALTER 条数, 不再永远显示"多条"。
        "alter_count": alter_count,
        ## CUSTOM-MODIFIED: DBA-bug-9.5 加 big_tables 列表 + non_alter_stmts @ 2026-09-16 @ mavis
        ## 关联: docs/changelogs/2026-09-16_dba-bug-9-ghost-multi-statement.md
        "big_tables": big_tables,
        "non_alter_stmts": non_alter_stmts,
        ## CUSTOM-MODIFIED: 8/26 detail 页字段 diff inline 区域 (业务 RD 审核/执行阶段) @ 2026-08-26 @ mavis
        ## 业务: alter 变更不管表大小都属高风险, 提交/审核/执行三阶段都要字段 diff
        ## 8/12 v0.3.x 设计只覆盖 sqlsubmit.html 提单时弹 modal, detail 页审核/执行无字段 diff 区域
        ## 8/26 实战: mkq 业务工单 4746 反馈 detail 页没字段 diff, 8/26 21:11 用户拍板加 inline 区域
        ## 用 json.dumps 包装, 避免 Django template 渲染 SQL 字符串时把换行 / 特殊字符暴露成 JS 标识符
        ## 关联 changelog: docs/changelogs/2026-08-26_detail-page-column-diff.md
        "sql_content_for_diff": json.dumps(_workflow_sql_text(workflow_detail)),
        "instance_id_for_diff": workflow_detail.instance_id or 0,
        "db_name_for_diff": json.dumps(workflow_detail.db_name or ""),
        # CUSTOM: v0.5.0 DDL 跨库同步 alert 标识 (D9 阶段 1 联动)
        "ddl_sync_as_target": ddl_sync_as_target,
        "ddl_sync_as_source": ddl_sync_as_source,
        "ddl_sync_block_state": ddl_sync_block_state,
        # CUSTOM: 镜像工单 SQL 直接展示 (D19 实战: 避开 Archery workflow_log 子表展开)
        "mirror_sql_content": mirror_sql_content,
        ## CUSTOM-MODIFIED: 上线批次顺序卡点 —— 详情页区块 @ 2026-12-25 @ mavis
        ## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase1.md
        "release_batch_ctx": release_batch_ctx,
    }
    return render(request, "detail.html", context)


def rollback(request):
    """展示回滚的SQL页面"""
    workflow_id = request.GET.get("workflow_id")
    if not can_rollback(request.user, workflow_id):
        raise PermissionDenied
    download = request.GET.get("download")
    if workflow_id == "" or workflow_id is None:
        context = {"errMsg": "workflow_id参数为空."}
        return render(request, "error.html", context)
    workflow = SqlWorkflow.objects.get(id=int(workflow_id))

    # 直接下载回滚语句
    if download:
        try:
            query_engine = get_engine(instance=workflow.instance)
            list_backup_sql = query_engine.get_rollback(workflow=workflow)
        except Exception as msg:
            logger.error(traceback.format_exc())
            context = {"errMsg": msg}
            return render(request, "error.html", context)

        # 获取数据，存入目录
        path = os.path.join(settings.BASE_DIR, "downloads/rollback")
        os.makedirs(path, exist_ok=True)
        file_name = f"{path}/rollback_{workflow_id}.sql"
        with open(file_name, "w") as f:
            for sql in list_backup_sql:
                f.write(f"/*{sql[0]}*/\n{sql[1]}\n")
        # 返回
        response = FileResponse(open(file_name, "rb"))
        response["Content-Type"] = "application/octet-stream"
        response["Content-Disposition"] = (
            f'attachment;filename="rollback_{workflow_id}.sql"'
        )
        return response
    # 异步获取，并在页面展示，如果数据量大加载会缓慢
    else:
        rollback_workflow_name = (
            f"【回滚工单】原工单Id:{workflow_id} ,{workflow.workflow_name}"
        )
        context = {
            "workflow_detail": workflow,
            "rollback_workflow_name": rollback_workflow_name,
        }
        return render(request, "rollback.html", context)


@permission_required("sql.menu_sqlanalyze", raise_exception=True)
def sqlanalyze(request):
    """SQL分析页面"""
    return render(request, "sqlanalyze.html")


@permission_required("sql.menu_query", raise_exception=True)
def sqlquery(request):
    """SQL在线查询页面"""
    # 主动创建标签
    InstanceTag.objects.get_or_create(
        tag_code="can_read", defaults={"tag_name": "支持查询", "active": True}
    )
    # 收藏语句
    user = request.user
    group_list = user_groups(user)
    storage_type = SysConfig().get("storage_type")

    favorites = QueryLog.objects.filter(username=user.username, favorite=True).values(
        "id", "alias"
    )
    can_download = 1 if user.has_perm("sql.query_download") or user.is_superuser else 0
    can_offline_download = user.has_perm("sql.offline_download") or user.is_superuser
    context = {
        "favorites": favorites,
        "can_download": can_download,
        "engines": engine_map,
        "group_list": group_list,
        "storage_type": storage_type,
        "can_offline_download": can_offline_download,
    }
    return render(request, "sqlquery.html", context)


@permission_required("sql.menu_queryapplylist", raise_exception=True)
def queryapplylist(request):
    """查询权限申请列表页面"""
    user = request.user
    # 获取资源组
    group_list = user_groups(user)

    context = {"group_list": group_list, "engines": engine_map}
    return render(request, "queryapplylist.html", context)


def queryapplydetail(request, apply_id):
    """查询权限申请详情页面"""
    workflow_detail = QueryPrivilegesApply.objects.get(apply_id=apply_id)
    # 获取当前审批和审批流程
    audit_handler = AuditV2(workflow=workflow_detail)
    review_info = audit_handler.get_review_info()

    # 是否可审核
    is_can_review = Audit.can_review(request.user, apply_id, 1)
    # 获取审核日志
    if workflow_detail.status == 2:
        try:
            audit_id = Audit.detail_by_workflow_id(
                workflow_id=apply_id, workflow_type=1
            ).audit_id
            last_operation_info = (
                Audit.logs(audit_id=audit_id).latest("id").operation_info
            )
        except Exception as e:
            logger.debug(f"无审核日志记录，错误信息{e}")
            last_operation_info = ""
    else:
        last_operation_info = ""

    # 添加当前审核人信息
    current_reviewers = []
    for node in review_info.nodes:
        if node.is_current_node == False:
            continue
        for user in node.group.user_set.filter(is_active=1):
            # 确保 group_name 和 group.name 类型一致
            group_names = [group.group_name for group in user_groups(user)]
            if workflow_detail.group_name in group_names:
                current_reviewers.append(user)

    context = {
        "workflow_detail": workflow_detail,
        "current_reviewers": current_reviewers,
        "review_info": review_info,
        "last_operation_info": last_operation_info,
        "is_can_review": is_can_review,
    }
    return render(request, "queryapplydetail.html", context)


def queryuserprivileges(request):
    """查询权限管理页面"""
    # 获取所有用户
    user_list = (
        QueryPrivileges.objects.filter(is_deleted=0).values("user_display").distinct()
    )
    context = {"user_list": user_list}
    return render(request, "queryuserprivileges.html", context)


@permission_required("sql.menu_sqladvisor", raise_exception=True)
def sqladvisor(request):
    """SQL优化工具页面"""
    return render(request, "sqladvisor.html")


@permission_required("sql.menu_slowquery", raise_exception=True)
def slowquery(request):
    """SQL慢日志页面"""
    return render(request, "slowquery.html")


@permission_required("sql.menu_instance", raise_exception=True)
def instance(request):
    """实例管理页面"""
    # 获取实例标签
    tags = InstanceTag.objects.filter(active=True)
    return render(request, "instance.html", {"tags": tags, "engines": engine_map})


@permission_required("sql.menu_instance_account", raise_exception=True)
def instanceaccount(request):
    """实例账号管理页面"""
    return render(request, "instanceaccount.html")


@permission_required("sql.menu_database", raise_exception=True)
def database(request):
    """实例数据库管理页面"""
    # 获取所有有效用户，通知对象
    active_user = Users.objects.filter(is_active=1)

    return render(request, "database.html", {"active_user": active_user})


@permission_required("sql.menu_dbdiagnostic", raise_exception=True)
def dbdiagnostic(request):
    """会话管理页面"""
    return render(request, "dbdiagnostic.html")


@permission_required("sql.menu_data_dictionary", raise_exception=True)
def data_dictionary(request):
    """数据字典页面"""
    return render(request, "data_dictionary.html", locals())


@permission_required("sql.menu_param", raise_exception=True)
def instance_param(request):
    """实例参数管理页面"""
    return render(request, "param.html")


@permission_required("sql.menu_param_compare", raise_exception=True)
def param_compare(request):
    """参数对比页面"""
    return render(request, "param_compare.html")


@permission_required("sql.menu_my2sql", raise_exception=True)
def my2sql(request):
    """my2sql页面"""
    return render(request, "my2sql.html")


@permission_required("sql.menu_schemasync", raise_exception=True)
def schemasync(request):
    """数据库差异对比页面"""
    return render(request, "schemasync.html")


@permission_required("sql.menu_archive", raise_exception=True)
def archive(request):
    """归档列表页面"""
    # 获取资源组
    group_list = user_groups(request.user)
    ins_list = user_instances(request.user, db_type=["mysql"]).order_by(
        Convert("instance_name", "gbk").asc()
    )
    return render(
        request, "archive.html", {"group_list": group_list, "ins_list": ins_list}
    )


def archive_detail(request, id):
    """归档详情页面"""
    archive_config = ArchiveConfig.objects.get(pk=id)
    # 获取当前审批和审批流程、是否可审核
    audit_handler = AuditV2(
        workflow=archive_config, resource_group=archive_config.resource_group
    )
    review_info = audit_handler.get_review_info()
    try:
        audit_handler.can_operate(WorkflowAction.PASS, request.user)
        can_review = True
    except AuditException:
        can_review = False
    # 获取审核日志
    if archive_config.status == 2:
        try:
            audit_id = Audit.detail_by_workflow_id(
                workflow_id=id, workflow_type=3
            ).audit_id
            last_operation_info = (
                Audit.logs(audit_id=audit_id).latest("id").operation_info
            )
        except Exception as e:
            logger.debug(f"归档配置{id}无审核日志记录，错误信息{e}")
            last_operation_info = ""
    else:
        last_operation_info = ""

    # 添加当前审核人信息
    current_reviewers = []
    for node in review_info.nodes:
        if node.is_current_node == False:
            continue
        for user in node.group.user_set.filter(is_active=1):
            # 确保 group_name 和 group.name 类型一致
            group_names = [group.group_name for group in user_groups(user)]
            if archive_config.resource_group.group_name in group_names:
                current_reviewers.append(user)

    context = {
        "archive_config": archive_config,
        "current_reviewers": current_reviewers,
        "review_info": review_info,
        "last_operation_info": last_operation_info,
        "can_review": can_review,
    }
    return render(request, "archivedetail.html", context)


@superuser_required
def config(request):
    """配置管理页面"""
    # 获取所有资源组名称
    group_list = ResourceGroup.objects.all()
    # 获取所有权限组
    auth_group_list = Group.objects.all()
    # 获取所有实例标签
    instance_tags = InstanceTag.objects.all()
    # 支持自动审核的数据库类型
    db_type = ["mysql", "oracle", "mongo", "clickhouse", "redis", "doris", "tdengine"]
    # 获取所有配置项
    all_config = Config.objects.all().values("item", "value")
    sys_config = {}
    for items in all_config:
        sys_config[items["item"]] = items["value"]

    # 设置OPENAI部分配置不存在时的默认值
    if not sys_config.get("default_chat_model", ""):
        sys_config["default_chat_model"] = "gpt-3.5-turbo"
    if not sys_config.get("default_query_template", ""):
        sys_config["default_query_template"] = (
            "你是一个熟悉 {{db_type}} 的工程师, 我会给你一些基本信息和要求, 你会生成一个查询语句给我使用, 不要返回任何注释和序号, 仅返回查询语句：{{table_schema}} \n {{user_input}}"
        )
    ## CUSTOM-MODIFIED: 2026-12-28 上线批次顺序通知开关默认开 @ mavis
    ## 关联: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md §3.6
    ## 配置项不存在 ⇒ 视为"开"（设计稿 §5.4 要求默认开）。
    ## 之所以注入成显式的 "true" 而不是留空：配置页的开关按 value === 'true' 判显隐，
    ## 留空会被渲染成"关"，管理员一保存就把通知关了。
    if "release_batch_notify_enabled" not in sys_config:
        sys_config["release_batch_notify_enabled"] = "true"

    context = {
        "group_list": group_list,
        "auth_group_list": auth_group_list,
        "instance_tags": instance_tags,
        "db_type": db_type,
        "config": sys_config,
        "workflow_choices": WorkflowType,
    }
    return render(request, "config.html", context)


@superuser_required
def group(request):
    """资源组管理页面"""
    return render(request, "group.html")


@superuser_required
def groupmgmt(request, group_id):
    """资源组组关系管理页面"""
    group = ResourceGroup.objects.get(group_id=group_id)
    return render(request, "groupmgmt.html", {"group": group})


def workflows(request):
    """待办列表页面"""
    return render(request, "workflow.html")


def workflowsdetail(request, audit_id):
    """待办详情"""
    # 按照不同的workflow_type返回不同的详情
    audit_detail = Audit.detail(audit_id)
    if not audit_detail:
        raise Http404("不存在对应的工单记录")
    if audit_detail.workflow_type == WorkflowType.QUERY:
        return HttpResponseRedirect(
            reverse("sql:queryapplydetail", args=(audit_detail.workflow_id,))
        )
    elif audit_detail.workflow_type == WorkflowType.SQL_REVIEW:
        return HttpResponseRedirect(
            reverse("sql:detail", args=(audit_detail.workflow_id,))
        )
    elif audit_detail.workflow_type == WorkflowType.ARCHIVE:
        return HttpResponseRedirect(
            reverse("sql:archive_detail", args=(audit_detail.workflow_id,))
        )
    elif audit_detail.workflow_type == WorkflowType.SQL_EXPORT:
        ## CUSTOM-MODIFIED: v0.8 (DBA-bug 29) 待办铃铛跳数据导出工单详情 @ 2026-10-12 @ mavis
        ## 关联: docs/changelogs/2026-10-12_v0.8-bell-notification.md
        ## 业务: 阿达叔叔反馈铃铛点击看不到数据导出工单, workflowsdetail 之前没 SQL_EXPORT case (会 500)
        ## 修法: 跳 sqlexport_detail 走 v0.7.1 中文显示 + 审批按钮
        return HttpResponseRedirect(
            reverse("sql:sqlexport_detail", args=(audit_detail.workflow_id,))
        )


@permission_required("sql.menu_document", raise_exception=True)
def dbaprinciples(request):
    """SQL文档页面 - 显示 MySQL 数据库设计规范。

    ## CUSTOM-MODIFIED: 8/24 修 FileNotFoundError @ 2026-08-24 @ mavis
    ## 关联: docs/changelogs/2026-08-24_dbaprinciples-file-not-found.md
    ## 根因 (8/24): Archery 上游 views.py:870 读 docs/docs.md, 但仓库里没这个文件
    ##       134 dev 实际有 docs/upstream/docs.md (项目自己维护的 MySQL 设计规范)
    ## 修法: 优先读 docs/upstream/docs.md, 兜底读 docs/architecture.md, 都没有显示友好提示
    """
    candidates = [
        os.path.join(settings.BASE_DIR, "docs/upstream/docs.md"),
        os.path.join(settings.BASE_DIR, "docs/architecture.md"),
    ]
    md = None
    for file in candidates:
        if os.path.exists(file):
            try:
                with open(file, "r", encoding="utf-8") as f:
                    md = f.read().replace("\n", "\\n")
                logger.info("dbaprinciples 读 %s (%d chars)", file, len(md))
                break
            except OSError as exc:
                logger.warning("dbaprinciples 读 %s 失败: %s", file, exc)
                continue
    if md is None:
        md = (
            "# 文档暂未提供\n\n"
            "请运维管理员将 MySQL 数据库设计规范放到以下任一位置:\n\n"
            "- `docs/upstream/docs.md`\n"
            "- `docs/architecture.md`\n\n"
            "推荐放 `docs/upstream/docs.md` (跟 134 dev 一致)。\n"
        )
    return render(request, "dbaprinciples.html", {"md": md})


@permission_required("sql.audit_user", raise_exception=True)
def audit(request):
    """通用审计日志页面"""
    _action_types = AuditEntry.objects.values_list("action").distinct()
    action_types = [i[0] for i in _action_types]
    return render(request, "audit.html", {"action_types": action_types})


@permission_required("sql.audit_user", raise_exception=True)
def audit_sqlquery(request):
    """SQL在线查询页面审计"""
    user = request.user
    favorites = QueryLog.objects.filter(username=user.username, favorite=True).values(
        "id", "alias"
    )
    return render(request, "audit_sqlquery.html", {"favorites": favorites})


def audit_sqlworkflow(request):
    """SQL上线工单列表页面"""
    user = request.user
    # 过滤筛选项的数据
    filter_dict = dict()
    # 管理员，可查看所有工单
    if user.is_superuser or user.has_perm("sql.audit_user"):
        pass
    # 非管理员，拥有审核权限、资源组粒度执行权限的，可以查看组内所有工单
    elif user.has_perm("sql.sql_review") or user.has_perm(
        "sql.sql_execute_for_resource_group"
    ):
        # 先获取用户所在资源组列表
        group_list = user_groups(user)
        group_ids = [group.group_id for group in group_list]
        filter_dict["group_id__in"] = group_ids
    # 其他人只能查看自己提交的工单
    else:
        filter_dict["engineer"] = user.username
    instance_id = (
        SqlWorkflow.objects.filter(**filter_dict).values("instance_id").distinct()
    )
    instance = Instance.objects.filter(pk__in=instance_id)
    resource_group_id = (
        SqlWorkflow.objects.filter(**filter_dict).values("group_id").distinct()
    )
    resource_group = ResourceGroup.objects.filter(group_id__in=resource_group_id)

    return render(
        request,
        "audit_sqlworkflow.html",
        {
            "status_list": SQL_WORKFLOW_CHOICES,
            "instance": instance,
            "resource_group": resource_group,
        },
    )


@permission_required("sql.sqlexport_submit", raise_exception=True)
def sqlexportsubmit(request):
    """SQL导出工单页面"""
    # 主动创建标签
    InstanceTag.objects.get_or_create(
        tag_code="can_read", defaults={"tag_name": "支持查询", "active": True}
    )
    # 收藏语句
    user = request.user
    group_list = user_groups(user)
    # 获取所有配置项
    max_export_rows = SysConfig().get("max_export_rows")
    max_export_rows = int(max_export_rows) if max_export_rows else 10000

    favorites = QueryLog.objects.filter(username=user.username, favorite=True).values(
        "id", "alias"
    )
    can_download = user.has_perm("sql.query_download") or user.is_superuser
    can_offline_download = user.has_perm("sql.offline_download") or user.is_superuser
    context = {
        "favorites": favorites,
        "can_download": can_download,
        "engines": engine_map,
        "group_list": group_list,
        "max_export_rows": max_export_rows,
        "can_offline_download": can_offline_download,
    }
    return render(request, "sqlexportsubmit.html", context)


# CUSTOM-MODIFIED: v0.1 (DBA-bug 18) 新建导出工单 (v0 风格) 页面 @ 2026-10-09 @ mavis
# 关联: docs/changelogs/2026-10-09_v0-sql-export-v0.1-query-export-button.md
# 业务: v0-alpha 只建了 SqlExportWorkflow 表 + POST 端点, 缺创建页 form
#       上游老 /sqlexportsubmit/ (34KB 模板 + /api/v1/workflow/ 老路径) 保留不破坏 bookmark
#       v0.1 起新增 /sqlexportsubmit_v0/ 路径 (本 view), 接收 GET 参数预填
#       接收: instance_name / db_name / max_rows / sql (base64 encoded utf-8)
#       渲染: sql/templates/sqlexportsubmit_v0.html
#       权限: sql.sqlexport_submit (跟老 sqlexportsubmit 一致)
@permission_required("sql.sqlexport_submit", raise_exception=True)
def sqlexportsubmit_v0(request):
    """v0.4 新建数据导出工单页 (v0 风格, 独立 URL /sqlexportsubmit_v0/).

    接收 GET URL 参数:
        instance_name  源实例名 (从 SQL 查询页带过来, 可改)
        db_name        源数据库 (从 SQL 查询页带过来, 可改)
        max_rows       最大行数 (从 SQL 查询页的 limit 继承, 可改)
        sql            导出 SQL 的 base64 编码 (从 SQL 查询页带过来, 可改)

    v0.4 (DBA-bug 21) @ 2026-10-10: view 反查时**优先选配了 SQL_EXPORT 审批流的 group** (处理
        instance 关联多 group 脏数据, 如 110 prod ETC-本地查询 关联 4 个 group 异常).
        然后从 WorkflowAuditSetting + Group 表读出 group names 显示"对应审批流程: 研发组长->副总".
    业务方体验: 选 instance -> 系统自动选资源组 + 自动取审批流 -> 蓝色提示框显示流程 -> 直接提交.
    """
    import base64
    user = request.user

    # 1. 解码 POST form 参数 (v0.9.5 DBA-bug 37 改 GET->POST 修 URL 超长 414)
    ## CUSTOM-MODIFIED: v0.9.5 (DBA-bug 37) POST form 接收 SQL @ 2026-10-13 @ mavis
    ## 关联: docs/changelogs/2026-10-13_v0.9.5-sqlexport-submit-post.md
    ## 业务: 10/13 13:50 阿达叔叔反馈 110 prod /sqlquery/ 写复杂 UPDATE (hly_etc_agency JSON 函数, 8KB+ SQL)
    ##       点"查询导出工单"按钮 -> Bad Request "Request Line is too large (6763 > 4094)"
    ## 根因: sql/templates/sqlquery.html 原版走 GET URL 传 base64(SQL), URL > 4094 字节 (gunicorn 默认 limit-request-line)
    ## 修法: 1) 前端 sqlquery.html 改 JS 动态创建 form (method=POST action=/sqlexportsubmit_v0/) + hidden input (instance_name/db_name/max_rows/sql) + auto submit
    ##       2) 后端 view 改 request.GET -> request.POST 接收这 4 个字段
    ## 实战教训 (跨项目): 长参数 / 大数据传参必走 POST body, 不用 GET URL. GET URL 长度限制 (gunicorn 4094 / nginx 4096 / IE 2083)
    pre_instance_name = (request.POST.get("instance_name") or "").strip()
    pre_db_name = (request.POST.get("db_name") or "").strip()
    pre_max_rows_raw = (request.POST.get("max_rows") or "").strip()
    pre_sql_b64 = (request.POST.get("sql") or "").strip()
    try:
        pre_max_rows = int(pre_max_rows_raw) if pre_max_rows_raw else 10000
    except ValueError:
        pre_max_rows = 10000
    pre_sql_content = ""
    if pre_sql_b64:
        try:
            pre_sql_content = base64.b64decode(pre_sql_b64.encode("ascii")).decode("utf-8", errors="replace")
        except Exception:
            pre_sql_content = ""

    # 2. 业务方可见的实例列表 (走 can_read 标签 + 用户关联资源组)
    instance_qs = user_instances(user, tag_codes=["can_read"]).order_by("instance_name")
    instance_list = [{"instance_name": i.instance_name} for i in instance_qs]

    # 3. v0.4 自动从 instance 反查 group_id + group_name + 审批流 group names
    ## v0.4 改进: 多 group 时**优先选配了 SQL_EXPORT 审批流的 group** (处理 110 prod ETC-本地查询 4 group 脏数据)
    ##          然后从 WorkflowAuditSetting + Group 表读出 group names 显示"对应审批流程: 研发组长->副总"
    pre_group_id = 0
    pre_group_name = ""
    pre_audit_flow = ""  # 审批流程可读名, 例 "研发组长->副总" (空表示未配置)
    export_group_candidates = []
    if pre_instance_name:
        try:
            inst = Instance.objects.get(instance_name=pre_instance_name)
            ## CUSTOM-MODIFIED: 候选列出 + 让提交人选 (DBA-bug 53) @ 2026-11-02 @ mavis
            ## 关联: docs/changelogs/2026-11-02_sql-export-audit-group-pick-fix.md
            ## 根因: 老逻辑是"按 group_id 升序取第一个配了导出审批流的组"。110 prod 实例
            ##       「ETC-本地查询」关联 4 组、其中 3 组都配了 -> 永远选 group_id 最小的
            ##       prod 业务部 -> 审批流走成「大数据组」(该组只有 1 人) = 审批绕过风险。
            ## 改法: 候选抽到 sql/utils/sql_export.py 单一来源; 多候选时页面列出来让用户选,
            ##       默认选名字与实例最匹配的那个; 后端同步校验合法性。
            export_group_candidates = list_export_group_candidates(inst)
            if export_group_candidates:
                chosen = export_group_candidates[0]  # 默认选得分最高的(名字最匹配)
                pre_group_id = chosen["group_id"]
                pre_group_name = chosen["group_name"]
                pre_audit_flow = chosen["audit_flow"]
        except Instance.DoesNotExist:
            pass

    # 4. 渲染 v0 风格新建页
    context = {
        "pre_instance_name": pre_instance_name,
        "pre_db_name": pre_db_name,
        "pre_max_rows": pre_max_rows,
        "pre_sql_content": pre_sql_content,
        "pre_group_id": pre_group_id,
        "pre_group_name": pre_group_name,
        "pre_audit_flow": pre_audit_flow,  # v0.4 加
        "export_group_candidates": export_group_candidates,  # DBA-bug 53
        "instance_list": instance_list,
    }
    return render(request, "sqlexportsubmit_v0.html", context)


@permission_required("sql.sqlexport_submit", raise_exception=True)
def sqlexport_pre_check(request):
    """数据导出提交前预检，按各引擎查询规则校验并统计导出行数。"""
    result = {"status": 0, "msg": "ok", "data": {}}
    instance_name = request.POST.get("instance_name")
    db_name = request.POST.get("db_name")
    sql_content = request.POST.get("sql_content")

    if not instance_name or not db_name or not sql_content:
        result["status"] = 1
        result["msg"] = "页面提交参数可能为空"
        return JsonResponse(result)

    try:
        instance = user_instances(request.user, tag_codes=["can_read"]).get(
            instance_name=instance_name
        )
    except Instance.DoesNotExist:
        result["status"] = 1
        result["msg"] = "你所在组未关联该实例"
        return JsonResponse(result)

    instance.sql_content = sql_content
    instance.selected_db_name = db_name
    check_result = OffLineDownLoad().pre_count_check(workflow=instance)
    result["data"] = {
        "error_count": check_result.error_count,
        "warning_count": check_result.warning_count,
        "rows": check_result.to_dict(),
    }
    if check_result.error_count:
        result["status"] = 1
        result["msg"] = check_result.rows[0].errormessage if check_result.rows else ""
    return JsonResponse(result)


# CUSTOM-MODIFIED: v0 数据导出工单 (DBA-bug 17) 工单创建端点 @ 2026-10-09 @ mavis
# 关联: docs/changelogs/2026-10-09_v0-sql-export-workflow.md
# 业务: 业务方填导出 SQL -> 提交工单 -> 创建 SqlExportWorkflow + WorkflowAudit -> 走审批流
#       审批通过 callback 留到 v0-beta (step 4) 做, 现阶段只创建工单
# 拍板: 10/9 14:52 阿达叔叔 (按我建议: CSV+XLSX / 1万行 / 邮件 / 复用 SQL 审批流)
# v0.2 (DBA-bug 19) @ 2026-10-10 重大重构:
#   10/10 阿达叔叔指出审批组不合理, 应该跟 SQL workflow 一样由后端按 (workflow_type, group_id)
#   从 WorkflowAuditSetting 表自动查 audit_auth_groups
#   业务方提交时不需要传 audit_auth_groups, 改传 group_id + group_name (走 ResourceGroup)
#   走 get_auditor(workflow=export).create_audit() 替代手写 WorkflowAudit
#   关联: docs/changelogs/2026-10-10_v0.2-audit-auditor-v2-integration.md

@permission_required("sql.sqlexport_submit", raise_exception=True)
def sqlexportsubmit_groups(request):
    """数据导出工单 —— 取某实例可用的资源组候选 (DBA-bug 53).

    ## CUSTOM-MODIFIED: @ 2026-11-02 @ mavis
    ## 关联: docs/changelogs/2026-11-02_sql-export-audit-group-pick-fix.md
    ##
    ## 用途: 提交页切换"源实例"时, 实时拉该实例的资源组候选给用户选。
    ##       (一个实例可能关联多个资源组, 不同资源组的审批人不同)
    ##
    ## 权限: 与 sqlexportsubmit_create 完全一致 —— 必须对实例有 can_read。
    ## 只收 GET: 提交页用 GET 拉候选, 免掉 CSRF token 那一套。
    ## 返回: {"status":0, "data":{"instance_name":..., "candidates":[...]}}
    """
    if request.method != "GET":
        return JsonResponse({"status": 1, "msg": "method not allowed"}, status=405)

    instance_name = (request.GET.get("instance_name") or "").strip()
    if not instance_name:
        return JsonResponse({"status": 1, "msg": "缺少 instance_name"})

    try:
        instance = Instance.objects.get(instance_name=instance_name)
    except Instance.DoesNotExist:
        return JsonResponse({"status": 1, "msg": "实例 %s 不存在" % instance_name})

    # 权限: 跟提交端点同一套 (user_instances + can_read)
    try:
        user_instances(request.user, tag_codes=["can_read"]).get(id=instance.id)
    except Exception:
        return JsonResponse({"status": 1, "msg": "你所在组未关联该实例！"})

    candidates = list_export_group_candidates(instance)
    return JsonResponse({
        "status": 0,
        "data": {
            "instance_name": instance.instance_name,
            "candidates": candidates,
        },
    })


@permission_required("sql.sqlexport_submit", raise_exception=True)
def sqlexportsubmit_create(request):
    """数据导出工单提交端点 (POST).
    入参 (form data):
        title             工单名 (≤50 字符, 必填)
        instance_name     源实例 (必填)
        db_name           源数据库 (必填)
        sql_content       导出 SQL (SELECT only, 必填)
        export_format     csv / xlsx (默认 csv)
        max_rows          最大行数 (v0.1 加, 1-1000000, 默认 10000)
    v0.3 (DBA-bug 20) @ 2026-10-10 删 group_id + group_name 参数接收,
       改从 instance_name 反查 Instance.resource_group.first() 自动取资源组.
       然后 group_id 走 AuditV2.create_audit() 自动从 WorkflowAuditSetting 查审批流.
    业务方体验: 全程不需要选组/选审批组, 选 instance 就够.

    返回 (JsonResponse):
        status=0, data={workflow_id, audit_id, audit_auth_groups} 成功
        status=1, msg=... 失败
    """
    if request.method != "POST":
        return JsonResponse({"status": 1, "msg": "method not allowed"}, status=405)

    user = request.user
    title = (request.POST.get("title") or "").strip()
    instance_name = (request.POST.get("instance_name") or "").strip()
    db_name = (request.POST.get("db_name") or "").strip()
    sql_content = (request.POST.get("sql_content") or "").strip()
    export_format = (request.POST.get("export_format") or "csv").strip().lower()
    ## CUSTOM-MODIFIED: v0.1 (DBA-bug 18) 接 max_rows 参数 @ 2026-10-09 @ mavis
    ## 关联: docs/changelogs/2026-10-09_v0-sql-export-v0.1-query-export-button.md
    max_rows_raw = (request.POST.get("max_rows") or "").strip()
    try:
        max_rows = int(max_rows_raw) if max_rows_raw else 10000
    except ValueError:
        max_rows = 10000
    if max_rows < 1 or max_rows > 1000000:
        return JsonResponse({"status": 1, "msg": "max_rows 必须在 1-1000000 之间"})

    # 1. 基础参数校验
    if not all([title, instance_name, db_name, sql_content]):
        return JsonResponse({"status": 1, "msg": "工单名/实例/数据库/SQL 不能为空"})
    if len(title) > 50:
        return JsonResponse({"status": 1, "msg": "工单名不超过 50 字符"})
    if export_format not in ("csv", "xlsx"):
        return JsonResponse({"status": 1, "msg": "export_format 必须是 csv 或 xlsx"})

    # 2. 实例校验
    try:
        instance = Instance.objects.get(instance_name=instance_name)
    except Instance.DoesNotExist:
        return JsonResponse({"status": 1, "msg": f"实例 {instance_name} 不存在"})

    # 3. 业务方所在组是否关联该实例 (跟 SQL workflow 一样的 user_instances 校验)
    try:
        user_instances(user, tag_codes=["can_read"]).get(id=instance.id)
    except Exception:
        return JsonResponse({"status": 1, "msg": "你所在组未关联该实例！"})

    # 4. 定资源组 (DBA-bug 53 @ 2026-11-02: 不再静默按 group_id 升序取第一个)
    ## 关联: docs/changelogs/2026-11-02_sql-export-audit-group-pick-fix.md
    ## 根因: 老逻辑"按 group_id 升序取第一个配了导出审批流的组" -> 110 prod 实例
    ##       「ETC-本地查询」(关联 4 组, 3 组配了) 永远选中 prod 业务部 -> 审批流走错组。
    ## 改法: 走公共 resolve_export_group(); 多候选时前端必须显式选, 后端校验合法性
    ##       (防越权: 不能把工单塞进任意资源组绕过审批)。
    requested_group_id = (request.POST.get("group_id") or "").strip()
    try:
        chosen_group, _export_candidates = resolve_export_group(
            instance, requested_group_id,
        )
    except ExportGroupError as exc:
        return JsonResponse({"status": 1, "msg": str(exc)})
    group_id = chosen_group["group_id"]
    group_name = chosen_group["group_name"]

    # 5. 预检 (复用 OffLineDownLoad.pre_count_check, 跟 sqlexport_pre_check 一致)
    instance.sql_content = sql_content
    instance.selected_db_name = db_name
    try:
        check_result = OffLineDownLoad().pre_count_check(workflow=instance)
    except Exception as e:
        return JsonResponse({"status": 1, "msg": f"预检异常: {e}"})
    if check_result.error_count:
        err_msg = check_result.rows[0].errormessage if check_result.rows else "未知错误"
        return JsonResponse({"status": 1, "msg": f"预检失败: {err_msg}"})

    # 6. 写 SqlExportWorkflow (status=0 待审核) + 调 AuditV2.create_audit()
    ## v0.2 重大重构: 走 get_auditor(workflow=export).create_audit() 自动从 WorkflowAuditSetting
    ## 表按 (workflow_type=SQL_EXPORT, group_id) 查 audit_auth_groups
    try:
        with transaction.atomic():
            export = SqlExportWorkflow.objects.create(
                title=title,
                instance=instance,
                db_name=db_name,
                group_id=group_id,  ## CUSTOM-MODIFIED: v0.2 @ 2026-10-10
                group_name=group_name,  ## CUSTOM-MODIFIED: v0.2 @ 2026-10-10
                sql_content=sql_content,
                export_format=export_format,
                audit_auth_groups="",  # 初始空, AuditV2.create_audit() 写入
                max_rows=max_rows,
                status=0,  # 待审核
                user_name=user.username,
                user_display=(getattr(user, "display", "") or ""),
            )
    except Exception as e:
        return JsonResponse({"status": 1, "msg": f"工单创建失败: {e}"})

    # 7. AuditV2.create_audit() 自动获取审批组 + 写 WorkflowAudit
    from sql.utils.workflow_audit import get_auditor
    try:
        auditor = get_auditor(workflow=export, workflow_type=WorkflowType.SQL_EXPORT)
        auditor.create_audit()
    except Exception as e:
        # 失败回滚工单 (事务已 commit, 手工删)
        export.delete()
        return JsonResponse({"status": 1, "msg": f"创建审批流失败: {e}"})

    # 8. v0.2 auto_pass 路径: 如果 audit_auth_groups 为空 (sys_config 没配审批流), 立刻 status=2 + async_task
    ## 关联: docs/changelogs/2026-10-10_v0.2-audit-auditor-v2-integration.md
    ## 业务: AuditV2.create_audit() 不会触发 async_task, SQL_EXPORT 也没 is_auto_review 路径
    ##       业务方那个组的 sys_config WorkflowAuditSetting 没配 audit_auth_groups → auto_pass 走通
    ##       (audit_auth_group_in_db 返 "" 表示 auto_pass/auto_reject)
    export.refresh_from_db()
    if not export.audit_auth_groups:
        from django.utils import timezone
        from django_q.tasks import async_task as _async_task
        export.status = 2  # 审批通过
        export.audit_user = "auto_pass"
        export.approved_at = timezone.now()
        export.save(update_fields=["status", "audit_user", "approved_at", "sys_time"])
        # 同步改 WorkflowAudit 状态
        auditor.audit.current_status = WorkflowStatus.PASSED
        auditor.audit.save(update_fields=["current_status", "sys_time"])
        _async_task(
            "sql.utils.sql_export.do_sql_export",
            export_id=export.id,
            timeout=600,
            task_name=f"sqlexport-{export.id}",
        )

    return JsonResponse({
        "status": 0,
        "msg": "ok",
        "data": {
            "workflow_id": export.id,
            "audit_id": auditor.audit.audit_id,
            "title": export.title,
            "audit_auth_groups": export.audit_auth_groups,  # v0.2 加: 告知前端审批流
        },
    })
