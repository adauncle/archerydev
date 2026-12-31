# -*- coding: utf-8 -*-
"""上线批次 Phase 4 —— 通知通道的资源组取值：既有通道保持上游写法，批次事件才容错。

## CUSTOM-MODIFIED: 2026-12-31 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-31_workflow-exec-order-phase4-notify-compat.md

## 为什么要有这组用例

110 prod 发布前的只读预检发现：``sql/notify.py`` 里三个 webhook 通道
（钉钉群 / 飞书群 / 企微群）取资源组的方式被改成了容错写法，
**顺带改了既有通知通道的行为**（资源组被删时从「抛异常记 ERROR」变成「静默跳过」）。
经确认不接受这个改变 ⇒ 既有工单事件必须**逐字保持上游写法**
（``ResourceGroup.objects.get``，取不到抛 ``DoesNotExist``），
**只有批次事件**走容错写法（取不到就跳过发送）。

本组用例用两条断言把这件事钉死：

1. **走的哪个 API**（``get`` vs ``filter().first()``）—— 防止以后又被改回去；
2. **语义**（抛不抛异常 / 发不发送）—— 防止"测不出差异"的假通过。
"""

import pytest

from sql.models import ResourceGroup

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# 夹具与替身
# ---------------------------------------------------------------------------


class _FakeAudit:
    """只带 ``group_id`` 的 audit 占位（既有事件路径只读这一个字段）。"""

    def __init__(self, group_id):
        self.group_id = group_id


class _FakeSysConfig:
    def get(self, key, default=None):
        return True


class _FakeObjects:
    """记录 ResourceGroup.objects 被怎么调的（用来断言走的哪条 API）。"""

    def __init__(self, result=None):
        self.calls = []
        self.result = result

    def get(self, **kwargs):
        self.calls.append(("get", kwargs))
        if self.result is None:
            raise ResourceGroup.DoesNotExist("fake: no such resource group")
        return self.result

    def filter(self, **kwargs):
        self.calls.append(("filter", kwargs))
        return self

    def first(self):
        self.calls.append(("first", {}))
        return self.result


class _FakeResourceGroupModel:
    """替身：只提供 notify.py 用到的 ``objects``。"""

    def __init__(self, objects):
        self.objects = objects
        self.DoesNotExist = ResourceGroup.DoesNotExist


class _FakeMsgSender:
    """记录实际发出的消息（断言"发没发"）。"""

    calls = []

    def send_ding(self, webhook, content):
        self.calls.append(("ding", webhook, content))

    def send_feishu_webhook(self, webhook, title, content):
        self.calls.append(("feishu", webhook, title, content))

    def send_qywx_webhook(self, webhook, content):
        self.calls.append(("qywx", webhook, content))


@pytest.fixture
def sent(monkeypatch):
    """把 MsgSender 换成记账的替身；返回调用记录列表。"""
    from sql import notify as notify_mod

    _FakeMsgSender.calls = []
    monkeypatch.setattr(notify_mod, "MsgSender", _FakeMsgSender)
    return _FakeMsgSender.calls


def _notifier(cls, group_id, batch_event=None):
    """造一个 webhook 通道 notifier（不依赖真实工单数据）。"""
    from sql.notify import LegacyMessage

    if batch_event is not None:
        notifier = cls(
            workflow=None,
            audit=None,
            sys_config=_FakeSysConfig(),
            event_type=notify_mod_event_release_batch(),
            release_batch_event=batch_event,
        )
    else:
        notifier = cls(
            workflow=object(),
            audit=_FakeAudit(group_id),
            sys_config=_FakeSysConfig(),
        )
    notifier.messages = [LegacyMessage(msg_title="标题", msg_content="正文")]
    return notifier


def notify_mod_event_release_batch():
    from sql.notify import EventType

    return EventType.RELEASE_BATCH


def _batch_event(group_id):
    from sql.notify import ReleaseBatchEvent

    return ReleaseBatchEvent(
        event="reordered", title="标题", content="正文", group_id=group_id
    )


# ---------------------------------------------------------------------------
# 1. 走的哪条 API —— 既有事件必须走上游的 get()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "cls_name,field",
    [
        ("DingdingWebhookNotifier", "ding_webhook"),
        ("FeishuWebhookNotifier", "feishu_webhook"),
        ("QywxWebhookNotifier", "qywx_webhook"),
    ],
)
def test_existing_event_uses_upstream_get(monkeypatch, sent, cls_name, field):
    """既有工单事件 ⇒ 走 ``ResourceGroup.objects.get``（上游写法，不是 filter/first）。"""
    from sql import notify as notify_mod

    cls = getattr(notify_mod, cls_name)
    fake_objects = _FakeObjects(result=type("RG", (), {field: "http://hook"})())
    monkeypatch.setattr(notify_mod, "ResourceGroup", _FakeResourceGroupModel(fake_objects))

    notifier = _notifier(cls, group_id=77)
    notifier.send()

    assert [c[0] for c in fake_objects.calls] == ["get"], fake_objects.calls
    assert fake_objects.calls[0][1] == {"group_id": 77}


@pytest.mark.parametrize(
    "cls_name",
    [
        "DingdingWebhookNotifier",
        "FeishuWebhookNotifier",
        "QywxWebhookNotifier",
    ],
)
def test_batch_event_uses_tolerant_lookup(monkeypatch, sent, cls_name):
    """批次事件 ⇒ 走容错写法（filter().first()），取不到就跳过。"""
    from sql import notify as notify_mod

    cls = getattr(notify_mod, cls_name)
    fake_objects = _FakeObjects(result=None)
    monkeypatch.setattr(notify_mod, "ResourceGroup", _FakeResourceGroupModel(fake_objects))

    notifier = _notifier(cls, group_id=0, batch_event=_batch_event(77))
    notifier.send()

    assert [c[0] for c in fake_objects.calls] == ["filter", "first"], fake_objects.calls


# ---------------------------------------------------------------------------
# 2. 语义 —— 既有事件抛异常、批次事件静默跳过
# ---------------------------------------------------------------------------


def test_existing_event_missing_group_still_raises():
    """既有工单事件 + 资源组已被删 ⇒ 仍抛 DoesNotExist（auto_notify 会记一条 ERROR）。"""
    from sql.notify import DingdingWebhookNotifier

    notifier = _notifier(DingdingWebhookNotifier, group_id=987654321)
    with pytest.raises(ResourceGroup.DoesNotExist):
        notifier.send()


def test_batch_event_missing_group_is_silent(sent):
    """批次事件 + 资源组已被删 ⇒ 静默跳过（不抛异常、不发送）。"""
    from sql.notify import DingdingWebhookNotifier

    notifier = _notifier(
        DingdingWebhookNotifier, group_id=0, batch_event=_batch_event(987654321)
    )
    notifier.send()  # 不抛异常即为通过
    assert sent == []


def test_batch_event_without_group_id_is_silent(sent):
    """批次事件 + group_id 为 0 ⇒ 静默跳过（连查库都不查）。"""
    from sql.notify import DingdingWebhookNotifier

    notifier = _notifier(DingdingWebhookNotifier, group_id=0, batch_event=_batch_event(0))
    notifier.send()
    assert sent == []


# ---------------------------------------------------------------------------
# 3. 正常路径 —— 两种事件都照常发送
# ---------------------------------------------------------------------------


def test_existing_event_sends_when_group_exists(sent):
    """既有工单事件 + 资源组存在 ⇒ 照常发送（回归保护）。"""
    from sql.notify import DingdingWebhookNotifier

    grp = ResourceGroup.objects.create(
        group_name="rb_notify_grp", ding_webhook="http://ding-hook"
    )
    notifier = _notifier(DingdingWebhookNotifier, group_id=grp.group_id)
    notifier.send()
    assert sent == [("ding", "http://ding-hook", "标题\n正文")]


def test_batch_event_sends_when_group_exists(sent):
    """批次事件 + 资源组存在 ⇒ 照常发送（容错写法没把正常场景弄坏）。"""
    from sql.notify import DingdingWebhookNotifier

    grp = ResourceGroup.objects.create(
        group_name="rb_notify_grp2", ding_webhook="http://ding-hook2"
    )
    notifier = _notifier(
        DingdingWebhookNotifier, group_id=0, batch_event=_batch_event(grp.group_id)
    )
    notifier.send()
    assert sent == [("ding", "http://ding-hook2", "标题\n正文")]


def test_existing_event_empty_webhook_skips(sent):
    """既有工单事件 + 资源组存在但 webhook 为空 ⇒ 不发也不抛（上游原行为）。"""
    from sql.notify import DingdingWebhookNotifier

    grp = ResourceGroup.objects.create(group_name="rb_notify_grp3", ding_webhook="")
    notifier = _notifier(DingdingWebhookNotifier, group_id=grp.group_id)
    notifier.send()
    assert sent == []
