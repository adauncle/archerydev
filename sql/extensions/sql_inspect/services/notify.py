"""巡检通知 —— 钉钉 (群 webhook + 个人工作通知)。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1.5 (B5) @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase15-capability-gap-fill.md §2 决策 4

## 为什么用上游的 MsgSender 而不是 dingtalk_oa driver

设计稿 §3.11 写的是「复用 sql/extensions/dingtalk_oa/ 的 driver」, 但查证发现
`DingtalkOaDriver` 是**工单审批流 driver** (`start(workflow, audit, flow)` 发起 OA 审批实例),
与「巡检完成通知」形态不匹配, 硬套会引入审批语义。

→ 改用上游既有的通用通道:
  - 群通知: `MsgSender.send_ding(ResourceGroup.ding_webhook, content)`
    每个资源组本来就配了 webhook, **零新增配置**; 没配就跳过 (天然安全)。
  - 个人通知: `MsgSender().send_ding2user_via_oa(userid_list, content)`
    userid 取 `Users.ding_user_id` 字段 (不用同步接口, 那是给「手动同步」用的)。

## 什么时候发

| source | 发群通知 | 发个人通知 |
|---|---|---|
| manual (页面上手动点的) | ❌ | ❌ |
| batch (按资源组批量体检) | ✅ | 仅高风险时 |
| schedule (定时巡检) | ✅ | 仅高风险时 |

手动触发不发 —— 用户人就在页面上看着, 再推一条是噪音。
个人通知只在**有高风险**时发 —— 没人想每天收一条「一切正常」。
"""

import logging

from django.conf import settings

logger = logging.getLogger("default")


def _enabled():
    return bool(getattr(settings, "CUSTOM_SQL_INSPECT_NOTIFY_ENABLED", True))


def _base_url():
    """站点地址 (通知里要带详情页链接)。没配就不带链接, 不硬拼。"""
    return (getattr(settings, "CUSTOM_SQL_INSPECT_BASE_URL", "") or "").rstrip("/")


def _resource_group_of(instance):
    """取实例所属资源组 (拿它的 ding_webhook)。

    ⚠️ 上游 Instance 与 ResourceGroup 是 **ManyToManyField** (sql/models.py:250),
       Instance 上**没有 group_id 属性** —— 原来用 getattr(instance,'group_id')
       恒返回 None, 导致批量/定时巡检的钉钉群通知一直发不出去,
       而且日志打的是"资源组没配 webhook" —— 极具误导性。
       (2026-10-29 修, 见 changelog
        docs/changelogs/2026-10-29_sql-inspect-batch-group-m2m-fix.md)

    一个实例可以属于多个资源组 → 取**第一个配了钉钉 webhook 的组**;
    都没配 webhook 就退回第一个组, 由调用方按"没 webhook"处理。
    """
    try:
        groups = list(
            instance.resource_group.filter(is_deleted=0).order_by("group_id")
        )
        for grp in groups:
            if grp.ding_webhook:
                return grp
        return groups[0] if groups else None
    except Exception:  # noqa: BLE001
        logger.warning("取资源组失败 instance=%s", getattr(instance, "id", "?"),
                       exc_info=True)
        return None


def build_message(task):
    """拼通知正文 (纯文本, 钉钉 text 消息)。"""
    from .result_parser import _metadata_db_name  # noqa: F401  (保持 import 路径一致)

    instance = task.instance
    adv_count = task.index_advices.count() if task.index_advices.exists() else 0
    lines = [
        "🔍 数据库巡检完成",
        "实例: %s (%s:%s)" % (
            instance.instance_name, instance.host, instance.port,
        ),
        "健康分: %s (高 %s / 中 %s / 低 %s)" % (
            task.health_score if task.health_score is not None else "-",
            task.risk_high, task.risk_medium, task.risk_low,
        ),
        "索引建议: %s 条" % adv_count,
        "耗时: %s 秒" % (task.duration_seconds if task.duration_seconds is not None else "-"),
    ]
    if task.source == "schedule":
        lines.append("来源: 定时巡检")
    elif task.source == "batch":
        lines.append("来源: 批量体检")

    base = _base_url()
    if base:
        lines.append("详情: %s/sql_inspect/detail/%s/" % (base, task.id))

    if task.risk_high:
        lines.append("")
        lines.append("⚠️ 本次巡检有 %s 个高风险项, 请及时处理" % task.risk_high)
    return "\n".join(lines)


def _send_group(message, task):
    """群通知。"""
    try:
        from common.utils.sendmsg import MsgSender

        group = _resource_group_of(task.instance)
        webhook = getattr(group, "ding_webhook", "") if group else ""
        if not webhook:
            logger.info("资源组没配钉钉 webhook, 跳过群通知 task=%s", task.id)
            return False
        MsgSender.send_ding(webhook, message)
        logger.info("巡检群通知已发 task=%s group=%s", task.id,
                    getattr(group, "group_name", "?"))
        return True
    except Exception as exc:  # noqa: BLE001
        # 通知失败**绝不**影响巡检结果落地
        logger.warning("巡检群通知失败 task=%s: %s", task.id, exc)
        return False


def _send_person(message, task):
    """个人通知 (仅高风险时)。"""
    try:
        from common.utils.sendmsg import MsgSender

        user = task.created_by
        userid = (getattr(user, "ding_user_id", "") or "").strip()
        if not userid:
            logger.info("用户 %s 没有 ding_user_id, 跳过个人通知", user.username)
            return False
        MsgSender().send_ding2user_via_oa([userid], message)
        logger.info("巡检个人通知已发 task=%s user=%s", task.id, user.username)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("巡检个人通知失败 task=%s: %s", task.id, exc)
        return False


def notify_inspect_done(task):
    """巡检完成后调用。

    Returns:
        dict —— {"group": bool, "person": bool}
    """
    if not _enabled():
        return {"group": False, "person": False}
    # 手动触发不发通知 (人就在页面上看着)
    if task.source == "manual":
        logger.debug("手动触发的任务不推通知 task=%s", task.id)
        return {"group": False, "person": False}
    if task.status != "success":
        return {"group": False, "person": False}

    try:
        message = build_message(task)
    except Exception as exc:  # noqa: BLE001
        logger.warning("拼巡检通知失败 task=%s: %s", task.id, exc)
        return {"group": False, "person": False}

    group_ok = False
    person_ok = False
    # ⚠️ 通知失败**绝不**能影响巡检结果落地 —— 这里再包一层,
    #    即使 _send_group / _send_person 内部逻辑被改坏也不会把异常抛出去。
    try:
        group_ok = _send_group(message, task)
    except Exception as exc:  # noqa: BLE001
        logger.warning("巡检群通知异常 task=%s: %s", task.id, exc)
    if task.risk_high:
        try:
            person_ok = _send_person(message, task)
        except Exception as exc:  # noqa: BLE001
            logger.warning("巡检个人通知异常 task=%s: %s", task.id, exc)
    return {"group": group_ok, "person": person_ok}
