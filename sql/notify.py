# -*- coding: UTF-8 -*-
import datetime
import importlib
import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from itertools import chain
from typing import Union, List

import requests
from django.conf import settings
from django.contrib.auth.models import Group

from common.config import SysConfig
from common.utils.const import WorkflowStatus, WorkflowType
from common.utils.sendmsg import MsgSender
from sql.models import (
    QueryPrivilegesApply,
    Users,
    SqlWorkflow,
    ResourceGroup,
    ArchiveConfig,
    WorkflowAudit,
    WorkflowAuditDetail,
    SqlWorkflowContent,
)
from sql.utils.resource_group import auth_group_users
from sql.utils.workflow_audit import Audit, AuditV2
from sql_api.serializers import (
    WorkflowContentSerializer,
    WorkflowAuditListSerializer,
    QueryPrivilegesApplySerializer,
    ArchiveConfigSerializer,
    InstanceSerializer,
)

logger = logging.getLogger("default")


class EventType(Enum):
    EXECUTE = "execute"
    AUDIT = "audit"
    M2SQL = "m2sql"
    ## CUSTOM-MODIFIED: 2026-12-28 上线批次事件（Phase 2） @ mavis
    ## 关联: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md §3.5
    RELEASE_BATCH = "release_batch"


## CUSTOM-MODIFIED: 2026-12-28 上线批次事件载荷 @ mavis
## 关联: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md §3.5
@dataclass
class ReleaseBatchEvent:
    """上线批次事件（通知载荷）。

    批次事件**没有工单审批流**，所以没有 ``WorkflowAudit``；
    群机器人通道只需要 ``group_id``，个人通道需要收件人 —— 这些字段都放在这里。
    """

    event: str = ""
    title: str = ""
    content: str = ""
    group_id: int = 0
    batch_id: int = 0
    batch_name: str = ""
    workflow_id: int = 0
    operator: str = ""
    operator_display: str = ""
    recipients: List[Users] = field(default_factory=list)
    cc_recipients: List[Users] = field(default_factory=list)


## CUSTOM-MODIFIED: 2026-12-28 上线批次事件的 audit 占位 @ mavis
## 既有 webhook 类通道发送时读 ``self.audit.group_id``；批次事件没有审批流，
## 用这个占位顶上（只提供渠道真正用到的字段），从而**不改任何既有通道的发送逻辑**。
@dataclass
class _ReleaseBatchAuditShim:
    group_id: int = 0
    current_audit: str = ""
    create_user: str = ""



@dataclass
class My2SqlResult:
    submitter: str
    success: bool
    file_path: str = ""
    error: str = ""


@dataclass
class Notifier:
    workflow: Union[SqlWorkflow, ArchiveConfig, QueryPrivilegesApply, My2SqlResult] = (
        None
    )
    sys_config: SysConfig = None
    # init false, class property, 不是 instance property
    name: str = field(init=False, default="base")
    sys_config_key: str = field(init=False, default="")
    event_type: EventType = EventType.AUDIT
    audit: WorkflowAudit = None
    audit_detail: WorkflowAuditDetail = None
    ## CUSTOM-MODIFIED: 2026-12-28 上线批次事件载荷 @ mavis
    ## 关联: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md §3.5
    release_batch_event: ReleaseBatchEvent = None

    def __post_init__(self):
        ## CUSTOM-MODIFIED: 2026-12-28 支持上线批次事件 @ mavis
        ## 批次事件没有 workflow / audit ⇒ 走单独分支：workflow 指向事件载荷，
        ## audit 用一个只带 group_id 的占位顶上（既有通道只读这一个字段）。
        if self.release_batch_event is not None:
            self.workflow = self.release_batch_event
            if not self.audit:
                self.audit = _ReleaseBatchAuditShim(
                    group_id=self.release_batch_event.group_id,
                    create_user=self.release_batch_event.operator,
                )
        else:
            if not self.audit and not self.workflow:
                raise ValueError("需要提供 WorkflowAudit 或 workflow")
            if not self.workflow:
                self.workflow = self.audit.get_workflow()
            if not self.audit and not isinstance(self.workflow, My2SqlResult):
                self.audit = self.workflow.get_audit()
        # 防止 get_auditor 显式的传了个 None
        if not self.sys_config:
            self.sys_config = SysConfig()

    ## CUSTOM-MODIFIED: 2026-12-31 资源组 webhook 取值：只对批次事件容错 @ mavis
    ## 既有工单事件：**保持上游写法**（``ResourceGroup.objects.get``）—— 取不到就抛 DoesNotExist，
    ## 由 auto_notify 记一条 ERROR，既有通知通道的行为**一字未改**。
    ## 批次事件：容错（取不到就跳过发送）—— 批次事件的 group_id 可能为 0 或指向已删除的资源组。
    ## 关联: docs/changelogs/2026-12-31_workflow-exec-order-phase4-notify-compat.md
    def group_webhook(self, field_name: str) -> str:
        """取资源组上的 webhook（ding / feishu / qywx）。"""
        if self.release_batch_event is not None:
            group_id = getattr(self.audit, "group_id", 0) or 0
            if not group_id:
                return ""
            resource_group = ResourceGroup.objects.filter(group_id=group_id).first()
            return getattr(resource_group, field_name) if resource_group else ""
        return getattr(ResourceGroup.objects.get(group_id=self.audit.group_id), field_name)

    def render(self):
        raise NotImplementedError

    def send(self):
        raise NotImplementedError

    def should_run(self):
        if not self.sys_config_key:
            return True
        config_status = self.sys_config.get(self.sys_config_key)
        if config_status:
            return True

    def run(self):
        if not self.should_run():
            return
        self.render()
        self.send()


class GenericWebhookNotifier(Notifier):
    name: str = "generic_webhook"
    sys_config_key: str = "generic_webhook_url"
    request_data: dict = None

    def render(self):
        self.request_data = {}
        ## CUSTOM-MODIFIED: 2026-12-28 上线批次事件走同一个 webhook 通道 @ mavis
        ## 关联: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md §3.5
        if isinstance(self.workflow, ReleaseBatchEvent):
            self.request_data["release_batch"] = {
                "event": self.workflow.event,
                "batch_id": self.workflow.batch_id,
                "batch_name": self.workflow.batch_name,
                "workflow_id": self.workflow.workflow_id,
                "title": self.workflow.title,
                "content": self.workflow.content,
                "group_id": self.workflow.group_id,
                "operator": self.workflow.operator_display or self.workflow.operator,
            }
            return
        if isinstance(self.workflow, SqlWorkflow):
            workflow_content = SqlWorkflowContent.objects.get(workflow=self.workflow)
            self.request_data["workflow_content"] = WorkflowContentSerializer(
                workflow_content
            ).data
            instance = self.workflow.instance
            self.request_data["instance"] = InstanceSerializer(instance).data
        elif isinstance(self.workflow, ArchiveConfig):
            self.request_data["workflow_content"] = ArchiveConfigSerializer(
                self.workflow
            ).data
        elif isinstance(self.workflow, QueryPrivilegesApply):
            self.request_data["workflow_content"] = QueryPrivilegesApplySerializer(
                self.workflow
            ).data
        else:
            raise ValueError(f"workflow type `{type(self.workflow)}` not supported yet")

        self.request_data["audit"] = WorkflowAuditListSerializer(self.audit).data

    def send(self):
        url = self.sys_config.get(self.sys_config_key)
        requests.post(url, json=self.request_data)


@dataclass
class LegacyMessage:
    msg_title: str
    msg_content: str
    msg_to: List[Users] = field(default_factory=list)
    msg_cc: List[Users] = field(default_factory=list)


@dataclass
class LegacyRender(Notifier):
    messages: List[LegacyMessage] = field(default_factory=list)

    def render_audit(self):
        # 获取审核信息
        audit_id = self.audit.audit_id
        base_url = self.sys_config.get(
            "archery_base_url", "http://127.0.0.1:8000"
        ).rstrip("/")
        workflow_url = "{base_url}/workflow/{audit_id}".format(
            base_url=base_url, audit_id=self.audit.audit_id
        )
        workflow_id = self.audit.workflow_id
        workflow_type = self.audit.workflow_type
        status = self.audit.current_status
        workflow_title = self.audit.workflow_title
        workflow_from = self.audit.create_user_display
        group_name = self.audit.group_name
        # 获取当前审批和审批流程
        audit_handler = AuditV2(workflow=self.workflow, audit=self.audit)
        review_info = audit_handler.get_review_info()
        # workflow content, 即申请通过后要执行什么东西
        # 执行的 SQL 语句, 授权的范围
        if workflow_type == WorkflowType.QUERY:
            workflow_type_display = WorkflowType.QUERY.label
            workflow_detail = QueryPrivilegesApply.objects.get(apply_id=workflow_id)
            instance = workflow_detail.instance.instance_name
            db_name = workflow_detail.db_list
            workflow_content = ""
            if workflow_detail.priv_type == 1:
                workflow_content = f"""数据库清单：{workflow_detail.db_list}\n"""
            elif workflow_detail.priv_type == 2:
                workflow_content = f"""数据库：{workflow_detail.db_list}\n表清单：{workflow_detail.table_list}\n"""
            auth_ends_at = datetime.datetime.strftime(
                workflow_detail.valid_date, "%Y-%m-%d %H:%M:%S"
            )
            workflow_content += f"""授权截止时间：{auth_ends_at}\n结果集：{workflow_detail.limit_num}\n"""
        elif workflow_type == WorkflowType.SQL_REVIEW:
            workflow_type_display = WorkflowType.SQL_REVIEW.label
            workflow_detail = SqlWorkflow.objects.get(pk=workflow_id)
            instance = workflow_detail.instance.instance_name
            db_name = workflow_detail.db_name
            ## CUSTOM-MODIFIED: 历史工单没 SqlWorkflowContent 时跳过 SQL 内容。@ 2026-08-10 @ mavis
            _sql_content = ""
            _wf_content = getattr(workflow_detail, "sqlworkflowcontent", None)
            if _wf_content is not None:
                _sql_content = (_wf_content.sql_content or "")[0:500].replace("\r", "")
            workflow_content = re.sub(
                "[\r\n\f]{2,}",
                "\n",
                _sql_content,
            )
        elif workflow_type == WorkflowType.ARCHIVE:
            workflow_type_display = WorkflowType.ARCHIVE.label
            workflow_detail = ArchiveConfig.objects.get(pk=workflow_id)
            instance = workflow_detail.src_instance.instance_name
            db_name = workflow_detail.src_db_name
            workflow_content = """归档表：{}\n归档模式：{}\n归档条件：{}\n""".format(
                workflow_detail.src_table_name,
                workflow_detail.mode,
                workflow_detail.condition,
            )
        else:
            raise Exception("工单类型不正确")
        # 渲染提醒内容, 包括工单的所有信息, 申请人, 审批流等
        if status == WorkflowStatus.WAITING:  # 申请阶段
            msg_title = "[{}]新的工单申请#{}".format(workflow_type_display, audit_id)
            # 接收人，发送给该资源组内对应权限组所有的用户
            auth_group_names = Group.objects.get(id=self.audit.current_audit).name
            msg_to = auth_group_users([auth_group_names], self.audit.group_id)
            # 消息内容
            msg_content = """发起时间：{}
发起人：{}
组：{}
目标实例：{}
数据库：{}
审批流程：{}
当前审批：{}
工单名称：{}
工单地址：{}
工单详情预览：{}""".format(
                workflow_detail.create_time.strftime("%Y-%m-%d %H:%M:%S"),
                workflow_from,
                group_name,
                instance,
                db_name,
                review_info.readable_info,
                review_info.current_node.group.name,
                workflow_title,
                workflow_url,
                workflow_content,
            )
        elif status == WorkflowStatus.PASSED:  # 审核通过
            msg_title = "[{}]工单审核通过#{}".format(workflow_type_display, audit_id)
            # 接收人，仅发送给申请人
            msg_to = [Users.objects.get(username=self.audit.create_user)]
            # 消息内容
            msg_content = """发起时间：{}\n发起人：{}\n组：{}\n目标实例：{}\n数据库：{}\n审批流程：{}\n工单名称：{}\n工单地址：{}\n工单详情预览：{}\n""".format(
                workflow_detail.create_time.strftime("%Y-%m-%d %H:%M:%S"),
                workflow_from,
                group_name,
                instance,
                db_name,
                review_info.readable_info,
                workflow_title,
                workflow_url,
                workflow_content,
            )
        elif status == WorkflowStatus.REJECTED:  # 审核驳回
            msg_title = "[{}]工单被驳回#{}".format(workflow_type_display, audit_id)
            # 接收人，仅发送给申请人
            msg_to = [Users.objects.get(username=self.audit.create_user)]
            # 消息内容
            msg_content = """发起时间：{}\n目标实例：{}\n数据库：{}\n工单名称：{}\n工单地址：{}\n驳回原因：{}\n提醒：此工单被审核不通过，请按照驳回原因进行修改！""".format(
                workflow_detail.create_time.strftime("%Y-%m-%d %H:%M:%S"),
                instance,
                db_name,
                workflow_title,
                workflow_url,
                re.sub("[\r\n\f]{2,}", "\n", self.audit_detail.remark),
            )
        elif status == WorkflowStatus.ABORTED:  # 审核取消，通知所有审核人
            msg_title = "[{}]提交人主动终止工单#{}".format(
                workflow_type_display, audit_id
            )
            # 接收人，发送给该资源组内对应权限组所有的用户
            auth_group_names = [
                Group.objects.get(id=auth_group_id).name
                for auth_group_id in self.audit.audit_auth_groups.split(",")
            ]
            msg_to = auth_group_users(auth_group_names, self.audit.group_id)
            # 消息内容
            msg_content = """发起时间：{}\n发起人：{}\n组：{}\n目标实例：{}\n数据库：{}\n工单名称：{}\n工单地址：{}\n终止原因：{}""".format(
                workflow_detail.create_time.strftime("%Y-%m-%d %H:%M:%S"),
                workflow_from,
                group_name,
                instance,
                db_name,
                workflow_title,
                workflow_url,
                re.sub("[\r\n\f]{2,}", "\n", self.audit_detail.remark),
            )
        else:
            raise Exception("工单状态不正确")
        logger.info(f"通知Debug{msg_to}")
        self.messages.append(LegacyMessage(msg_title, msg_content, msg_to))

    def render_execute(self):
        base_url = self.sys_config.get(
            "archery_base_url", "http://127.0.0.1:8000"
        ).rstrip("/")
        audit_handler = AuditV2(workflow=self.workflow, audit=self.audit)
        review_info = audit_handler.get_review_info()
        audit_id = Audit.detail_by_workflow_id(self.workflow.id, 2).audit_id
        url = "{base_url}/workflow/{audit_id}".format(
            base_url=base_url, audit_id=audit_id
        )
        msg_title = (
            f"[{WorkflowType.SQL_REVIEW.label}]工单"
            f"{self.workflow.get_status_display()}#{audit_id}"
        )
        ## CUSTOM-MODIFIED: 历史工单没 SqlWorkflowContent 时跳过 SQL 内容。@ 2026-08-10 @ mavis
        _self_content = getattr(self.workflow, "sqlworkflowcontent", None)
        _self_sql = (_self_content.sql_content if _self_content else "") or ""
        preview = re.sub(
            "[\r\n\f]{2,}",
            "\n",
            _self_sql[0:500].replace("\r", ""),
        )
        msg_content = f"""发起时间：{self.workflow.create_time.strftime("%Y-%m-%d %H:%M:%S")}
发起人：{self.workflow.engineer_display}
组：{self.workflow.group_name}
目标实例：{self.workflow.instance.instance_name}
数据库：{self.workflow.db_name}
审批流程：{review_info.readable_info}
工单名称：{self.workflow.workflow_name}
工单地址：{url}
工单详情预览：{preview}"""
        # 邮件通知申请人，抄送DBA
        msg_to = Users.objects.filter(username=self.workflow.engineer)
        msg_cc = auth_group_users(
            auth_group_names=["DBA"], group_id=self.workflow.group_id
        )
        self.messages.append(LegacyMessage(msg_title, msg_content, msg_to, msg_cc))
        # DDL通知
        if (
            self.sys_config.get("ddl_notify_auth_group")
            and self.workflow.status == "workflow_finish"
        ):
            # 判断上线语句是否存在DDL，存在则通知相关人员
            if self.workflow.syntax_type == 1:
                # 消息内容通知
                msg_title = "[Archery]有新的DDL语句执行完成#{}".format(audit_id)
                msg_content = f"""发起人：{Users.objects.get(username=self.workflow.engineer).display}
变更组：{self.workflow.group_name}
变更实例：{self.workflow.instance.instance_name}
变更数据库：{self.workflow.db_name}
工单名称：{self.workflow.workflow_name}
工单地址：{url}
工单预览：{preview}"""
                # 获取通知成员ddl_notify_auth_group
                ddl_notify_auth_group = self.sys_config.get(
                    "ddl_notify_auth_group", ""
                ).split(",")
                msg_to = Users.objects.filter(groups__name__in=ddl_notify_auth_group)
                self.messages.append(LegacyMessage(msg_title, msg_content, msg_to))

    def render_m2sql(self):
        submitter_in_db = Users.objects.get(username=self.workflow.submitter)
        if self.workflow.success:
            title = "[Archery 通知]My2SQL执行结束"
            content = f"解析的SQL文件在{self.workflow.file_path}目录下，请前往查看"
        else:
            title = "[Archery 通知]My2SQL执行失败"
            content = self.workflow.error
        self.messages = [
            LegacyMessage(
                msg_to=[submitter_in_db],
                msg_title=title,
                msg_content=content,
            )
        ]

    ## CUSTOM-MODIFIED: 2026-12-28 上线批次事件渲染 @ mavis
    ## 关联: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md §3.5
    def render_release_batch(self):
        """上线批次事件 —— 标题 / 正文 / 收件人都在事件载荷里，直接拼成消息。"""
        event = self.release_batch_event
        self.messages = [
            LegacyMessage(
                msg_title=event.title,
                msg_content=event.content,
                msg_to=list(event.recipients),
                msg_cc=list(event.cc_recipients),
            )
        ]

    def render(self):
        """渲染消息, 存储到 self.messages"""
        if self.event_type == EventType.EXECUTE:
            self.render_execute()
        if self.event_type == EventType.AUDIT:
            self.render_audit()
        if self.event_type == EventType.M2SQL:
            self.render_m2sql()
        ## CUSTOM-MODIFIED: 2026-12-28 上线批次事件 @ mavis
        if self.event_type == EventType.RELEASE_BATCH:
            self.render_release_batch()


class DingdingWebhookNotifier(LegacyRender):
    name = "dingding_webhook"
    sys_config_key: str = "ding"

    ## CUSTOM-MODIFIED: 2026-12-31 取资源组：只有批次事件容错，既有通道保持上游写法 @ mavis
    ## 既有工单事件仍走 ``ResourceGroup.objects.get``（取不到抛 DoesNotExist）；
    ## 批次事件的 group_id 可能为 0 或指向已删除的资源组 —— 此时跳过发送，不抛异常。
    ## 关联: docs/changelogs/2026-12-31_workflow-exec-order-phase4-notify-compat.md
    def send(self):
        dingding_webhook = self.group_webhook("ding_webhook")
        if not dingding_webhook:
            return
        msg_sender = MsgSender()
        for m in self.messages:
            msg_sender.send_ding(dingding_webhook, f"{m.msg_title}\n{m.msg_content}")


class DingdingPersonNotifier(LegacyRender):
    name = "ding_to_person"
    sys_config_key: str = "ding_to_person"

    ## CUSTOM-MODIFIED: 钉钉 OA 二次开发 —— DingdingPersonNotifier 优先读 GroupDingtalkAuditor
    ##                  关联 changelog: docs/changelogs/2026-07-23_v0.1.7-dingtalk-1on1-notify.md
    def send(self):
        from django.conf import settings
        msg_sender = MsgSender()
        use_oa_app = bool(getattr(settings, "DINGTALK_OA_APP_KEY", ""))
        for m in self.messages:
            # 1) 先按 GroupDingtalkAuditor 路由 (auth_group + resource_group) 拿到钉钉 userids
            ding_user_id_list = self._resolve_dingtalk_user_ids(m)
            if not ding_user_id_list:
                continue
            content = f"{m.msg_title}\n{m.msg_content}"
            # 2) 用 OA App 还是登录 App 推
            if use_oa_app:
                msg_sender.send_ding2user_via_oa(ding_user_id_list, content)
            else:
                msg_sender.send_ding2user(ding_user_id_list, content)

    def _resolve_dingtalk_user_ids(self, m):
        """把 Archery Users 解析成钉钉 userid 列表.

        优先级:
          1) GroupDingtalkAuditor: 按 (current_audit auth_group, resource_group) 查
             - 找到 dingtalk_user_ids (JSON 数组) -> 用
             - 找到 dingtalk_dept_id -> 拉部门下所有 userid (需 access_token)
             - dingtalk_cc_user_ids 一并加进结果
          2) fallback: Users.ding_user_id 字段
        """
        from sql.extensions.dingtalk_oa.models import GroupDingtalkAuditor
        import json as _json
        from common.utils.ding_api import get_oa_access_token, get_dept_user_ids

        result = set()
        resource_group_id = self.audit.group_id if self.audit else None
        # current_audit 可能是 "3" 或 "3,4" 多级，先按主当前节点匹配
        auth_group_ids = []
        if self.audit and self.audit.current_audit and self.audit.current_audit != "-1":
            auth_group_ids = [int(x) for x in str(self.audit.current_audit).split(",") if x]

        # 1) 查 GroupDingtalkAuditor
        for auth_gid in auth_group_ids:
            qs = GroupDingtalkAuditor.objects.filter(
                group_id=auth_gid,
                is_active=True,
            )
            # 优先精确匹配 resource_group，没匹配到再 fallback 到跨资源组通用
            ga = qs.filter(resource_group_id=resource_group_id).first()
            if not ga:
                ga = qs.filter(resource_group_id__isnull=True).first()
            if not ga:
                continue
            if ga.dingtalk_user_ids:
                try:
                    user_ids = _json.loads(ga.dingtalk_user_ids)
                    if isinstance(user_ids, list):
                        result.update(str(u) for u in user_ids if u)
                except Exception:
                    logger.warning(
                        f"GroupDingtalkAuditor({ga.id}).dingtalk_user_ids 解析失败: "
                        f"{ga.dingtalk_user_ids!r}"
                    )
            if ga.dingtalk_cc_user_ids:
                try:
                    cc_ids = _json.loads(ga.dingtalk_cc_user_ids)
                    if isinstance(cc_ids, list):
                        result.update(str(u) for u in cc_ids if u)
                except Exception:
                    logger.warning(
                        f"GroupDingtalkAuditor({ga.id}).dingtalk_cc_user_ids 解析失败"
                    )
            if ga.dingtalk_dept_id:
                # 拉部门下所有 userid
                token = get_oa_access_token()
                if token:
                    dept_user_ids = get_dept_user_ids(ga.dingtalk_dept_id, token)
                    result.update(dept_user_ids)
        if result:
            return list(result)

        # 2) fallback 到 Users.ding_user_id
        result = {
            user.ding_user_id
            for user in chain(m.msg_to, m.msg_cc)
            if user.ding_user_id
        }
        return list(result)


class FeishuWebhookNotifier(LegacyRender):
    name = "feishu_webhook"
    sys_config_key: str = "feishu_webhook"

    ## CUSTOM-MODIFIED: 2026-12-31 取资源组：只有批次事件容错，既有通道保持上游写法 @ mavis
    ## 关联: docs/changelogs/2026-12-31_workflow-exec-order-phase4-notify-compat.md
    def send(self):
        feishu_webhook = self.group_webhook("feishu_webhook")
        if not feishu_webhook:
            return
        msg_sender = MsgSender()
        for m in self.messages:
            msg_sender.send_feishu_webhook(feishu_webhook, m.msg_title, m.msg_content)


class FeishuPersonNotifier(LegacyRender):
    name = "feishu_to_person"
    sys_config_key: str = "feishu"

    def send(self):
        msg_sender = MsgSender()
        for m in self.messages:
            open_id = [
                user.feishu_open_id
                for user in chain(m.msg_to, m.msg_cc)
                if user.feishu_open_id
            ]
            user_mail = [
                user.email
                for user in chain(m.msg_to, m.msg_cc)
                if not user.feishu_open_id
            ]
            msg_sender.send_feishu_user(m.msg_title, m.msg_content, open_id, user_mail)


class QywxWebhookNotifier(LegacyRender):
    name = "qywx_webhook"
    sys_config_key: str = "qywx_webhook"

    ## CUSTOM-MODIFIED: 2026-12-31 取资源组：只有批次事件容错，既有通道保持上游写法 @ mavis
    ## 关联: docs/changelogs/2026-12-31_workflow-exec-order-phase4-notify-compat.md
    def send(self):
        qywx_webhook = self.group_webhook("qywx_webhook")
        if not qywx_webhook:
            return
        msg_sender = MsgSender()
        for m in self.messages:
            msg_sender.send_qywx_webhook(
                qywx_webhook, f"{m.msg_title}\n{m.msg_content}"
            )


class QywxToUserNotifier(LegacyRender):
    name = "qywx_to_user"
    sys_config_key: str = "wx"

    def send(self):
        msg_sender = MsgSender()
        for m in self.messages:
            msg_to_wx_user = [
                user.wx_user_id if user.wx_user_id else user.username
                for user in chain(m.msg_to, m.msg_cc)
            ]
            msg_sender.send_wx2user(f"{m.msg_title}\n{m.msg_content}", msg_to_wx_user)


class MailNotifier(LegacyRender):
    name = "mail"
    sys_config_key = "mail"

    def send(self):
        msg_sender = MsgSender()
        for m in self.messages:
            msg_to_email = [user.email for user in m.msg_to if user.email]
            msg_cc_email = [user.email for user in m.msg_cc if user.email]
            msg_sender.send_email(
                m.msg_title, m.msg_content, msg_to_email, list_cc_addr=msg_cc_email
            )


def auto_notify(
    sys_config: SysConfig,
    workflow: Union[
        SqlWorkflow, ArchiveConfig, QueryPrivilegesApply, My2SqlResult
    ] = None,
    audit: WorkflowAudit = None,
    audit_detail: WorkflowAuditDetail = None,
    event_type: EventType = EventType.AUDIT,
    ## CUSTOM-MODIFIED: 2026-12-28 上线批次事件载荷 @ mavis
    ## 关联: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md §3.5
    release_batch_event: ReleaseBatchEvent = None,
):
    """
    加载所有的 notifier, 调用 notifier 的 render 和 send 方法
    内部方法, 有数据库查询, 为了方便测试, 请勿使用 async_task 调用, 防止 patch 后调用失败
    """
    for notifier in settings.ENABLED_NOTIFIERS:
        file, _class = notifier.split(":")
        try:
            notify_module = importlib.import_module(file)
            notifier = getattr(notify_module, _class)
        except (ImportError, AttributeError) as e:
            logger.error(f"failed to import notifier {notifier}, {str(e)}")
            continue
        try:
            notifier = notifier(
                workflow=workflow,
                audit=audit,
                audit_detail=audit_detail,
                event_type=event_type,
                sys_config=sys_config,
                release_batch_event=release_batch_event,
            )
            notifier.run()
        except Exception as e:  # NOQA 捕获一些错误, 让其他的 notifier 可以正常运行
            logger.error(f"failed to notify using `{notifier}`: {str(e)}")


def notify_for_execute(workflow: SqlWorkflow, sys_config: SysConfig = None):
    if not sys_config:
        sys_config = SysConfig()
    auto_notify(workflow=workflow, sys_config=sys_config, event_type=EventType.EXECUTE)


def notify_for_audit(
    workflow_audit: WorkflowAudit, workflow_audit_detail: WorkflowAuditDetail = None
):
    """
    工作流消息通知适配器, 供 async_task 调用, 方便后续的 mock
    直接传 model 对象, 注意函数内部不要做数据库相关的查询, 以免测试不好mock
    :param workflow_audit:
    :param workflow_audit_detail:
    :return:
    """
    sys_config = SysConfig()
    auto_notify(
        workflow=None,
        audit=workflow_audit,
        audit_detail=workflow_audit_detail,
        sys_config=sys_config,
        event_type=EventType.AUDIT,
    )


def notify_for_my2sql(task):
    """
    my2sql执行结束的通知
    :param task:
    :return:
    """
    if task.success:
        result = My2SqlResult(
            success=True, submitter=task.kwargs["user"], file_path=task.result[1]
        )
    else:
        result = My2SqlResult(
            success=False, submitter=task.kwargs["user"], error=task.result
        )
    # 发送
    sys_config = SysConfig()
    auto_notify(workflow=result, sys_config=sys_config, event_type=EventType.M2SQL)


## CUSTOM-MODIFIED: 2026-12-28 上线批次通知开关 + 发送入口 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §5.4
## 关联变更: docs/changelogs/2026-12-28_workflow-exec-order-phase2.md §3.6

#: 上线批次通知开关的配置项（独立项，不塞进 notify_phase_control —— 理由见 changelog §3.6）
RELEASE_BATCH_NOTIFY_CONFIG_KEY = "release_batch_notify_enabled"


def release_batch_notify_enabled(sys_config: SysConfig = None):
    """上线批次通知开关 —— **默认开**。

    配置项未设置（不存在 / 空串）⇒ 视为开。
    配置项为 ``false`` ⇒ 关。
    """
    if not sys_config:
        sys_config = SysConfig()
    value = sys_config.get(RELEASE_BATCH_NOTIFY_CONFIG_KEY, True)
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off")
    return bool(value)


def notify_for_release_batch(event: ReleaseBatchEvent, sys_config: SysConfig = None):
    """上线批次事件通知 —— **复用既有通道，不新建通道**。

    顺序被调整 / 工单被卡 / 定时到点被卡 三类事件都走这里。
    开关关闭时直接返回（静默）。
    """
    if event is None:
        return
    if not sys_config:
        sys_config = SysConfig()
    if not release_batch_notify_enabled(sys_config):
        return
    auto_notify(
        workflow=None,
        release_batch_event=event,
        sys_config=sys_config,
        event_type=EventType.RELEASE_BATCH,
    )
