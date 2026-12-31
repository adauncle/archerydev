# -*- coding: utf-8 -*-
"""慢查日志「立即采集慢日志」的**卡死兜底**（僵尸任务回收）单元测试。

## CUSTOM-MODIFIED: 2026-12-31 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-31_slowquery-collect-stale-reaper.md

覆盖：

* 阈值口径：``stale_after()`` = 远端分析超时 + 10 分钟余量（正常任务不会被误判）；
* 读时修：``running`` 且已跑过阈值 ⇒ 置 ``failed`` + 写失败原因 + 补 ``finish_time``；
* **不误伤**：刚建的 ``running``、以及已终态（success/failed）的行**一律不动**；
* 幂等：同一批行连续处理两次，第二次处理 0 条；
* 作用域：给了 ``task_id`` 就只处理那一条；
* 端点自愈：``collect_status``（轮询）与 ``collect_tasks``（列表）两个读取入口都会自愈。
"""

import datetime

import pytest
from django.contrib.contenttypes.models import ContentType
from django.contrib.auth.models import Permission
from django.test import override_settings

from sql.extensions.slowquery_analyzer.models import SlowQueryCollectTask
from sql.extensions.slowquery_analyzer.services import collect as collect_service


COLLECT_CFG = {
    "CUSTOM_SLOWQUERY_COLLECT_ENABLED": True,
    "CUSTOM_SLOWQUERY_COLLECT_HOST": "172.20.2.205",
    "CUSTOM_SLOWQUERY_COLLECT_PORT": 22,
    "CUSTOM_SLOWQUERY_COLLECT_USER": "root",
    "CUSTOM_SLOWQUERY_COLLECT_KEY_PATH": "/tmp/fake_id_rsa",
    "CUSTOM_SLOWQUERY_COLLECT_PASSWORD": "",
    "CUSTOM_SLOWQUERY_COLLECT_SCRIPT_DIR": "/dbdata/scripts",
    "CUSTOM_SLOWQUERY_COLLECT_TIMEOUT": 1800,
    "CUSTOM_SLOWQUERY_COLLECT_CUT_TIMEOUT": 120,
}


def _perm():
    ct, _ = ContentType.objects.get_or_create(app_label="sql", model="permission")
    perm, _ = Permission.objects.get_or_create(
        codename="slowquery_collect",
        content_type=ct,
        defaults={"name": "手动触发慢查日志采集"},
    )
    return perm


@pytest.fixture
def collect_user(django_user_model):
    """**非超管**且带 ``sql.slowquery_collect`` 权限的用户（超管对权限短路 ⇒ 不能用超管测）。"""
    user = django_user_model.objects.create(
        username="collect_stale_user", display="采集员", is_active=True
    )
    user.user_permissions.add(_perm())
    yield user
    user.delete()


def _url(name, args=None):
    from django.urls import NoReverseMatch, reverse

    try:
        return reverse("slowquery_analyzer:" + name, args=args or [])
    except NoReverseMatch:  # pragma: no cover - 环境未启用
        pytest.skip("慢查分析 app 未启用（CUSTOM_SLOWQUERY_ANALYZER_ENABLED=False）")


def _make_task(status="running", age_seconds=0, **kwargs):
    """建一条任务，并把 ``create_time`` 往前推（僵尸判定的基准时间）。

    ★ ``create_time`` 是 ``auto_now_add`` ⇒ 只能用 ``.update()`` 改，``save()`` 会被覆盖。
    """
    task = SlowQueryCollectTask.objects.create(status=status, **kwargs)
    if age_seconds:
        stamp = datetime.datetime.now() - datetime.timedelta(seconds=age_seconds)
        SlowQueryCollectTask.objects.filter(id=task.id).update(create_time=stamp)
        task.refresh_from_db()
    return task


# ---------------------------------------------------------------- 阈值口径

def test_stale_after_is_timeout_plus_margin():
    """阈值 = 远端分析超时 + 10 分钟余量。"""
    with override_settings(**COLLECT_CFG):
        assert collect_service.stale_after() == 1800 + 600


def test_stale_after_falls_back_when_config_missing():
    """配置缺失时用默认 1800 + 600，不抛异常。"""
    with override_settings(CUSTOM_SLOWQUERY_COLLECT_TIMEOUT=0):
        assert collect_service.stale_after() == 1800 + 600


# ---------------------------------------------------------------- 读时修

@pytest.mark.django_db
def test_stale_running_task_is_marked_failed():
    """★ running 且已跑过阈值 ⇒ 置 failed + 写失败原因 + 补 finish_time。"""
    task = _make_task(status="running", age_seconds=7200, host="172.20.2.205")
    with override_settings(**COLLECT_CFG):
        count = collect_service.mark_stale_tasks()
    assert count == 1
    task.refresh_from_db()
    assert task.status == "failed"
    assert "中断" in task.error_message
    assert task.finish_time is not None


@pytest.mark.django_db
def test_fresh_running_task_is_not_touched():
    """★ 刚建的 running ⇒ 绝不能动（正常任务最长 ~32 分钟，阈值 40 分钟）。"""
    task = _make_task(status="running", age_seconds=600)
    with override_settings(**COLLECT_CFG):
        count = collect_service.mark_stale_tasks()
    assert count == 0
    task.refresh_from_db()
    assert task.status == "running"
    assert task.finish_time is None


@pytest.mark.django_db
def test_finished_tasks_are_not_touched():
    """已终态（success / failed）的行**不碰**，哪怕心跳很旧。"""
    ok = _make_task(status="success", age_seconds=86400)
    bad = _make_task(status="failed", age_seconds=86400)
    with override_settings(**COLLECT_CFG):
        count = collect_service.mark_stale_tasks()
    assert count == 0
    ok.refresh_from_db()
    bad.refresh_from_db()
    assert ok.status == "success"
    assert bad.status == "failed"


@pytest.mark.django_db
def test_mark_stale_tasks_is_idempotent():
    """★ 幂等：同一批行处理两次，第二次 0 条（重复点页面不会反复改）。"""
    _make_task(status="running", age_seconds=7200)
    with override_settings(**COLLECT_CFG):
        assert collect_service.mark_stale_tasks() == 1
        assert collect_service.mark_stale_tasks() == 0


@pytest.mark.django_db
def test_mark_stale_tasks_scoped_by_task_id():
    """给了 ``task_id`` ⇒ 只处理那一条，不误伤别的。"""
    target = _make_task(status="running", age_seconds=7200)
    other = _make_task(status="running", age_seconds=7200)
    with override_settings(**COLLECT_CFG):
        count = collect_service.mark_stale_tasks(task_id=target.id)
    assert count == 1
    target.refresh_from_db()
    other.refresh_from_db()
    assert target.status == "failed"
    assert other.status == "running"


@pytest.mark.django_db
def test_mark_stale_tasks_accepts_seconds_override():
    """阈值可覆盖（测试用），便于构造边界。"""
    task = _make_task(status="running", age_seconds=120)
    assert collect_service.mark_stale_tasks(seconds=60) == 1
    task.refresh_from_db()
    assert task.status == "failed"


# ---------------------------------------------------------------- 端点自愈

@pytest.mark.django_db
def test_collect_status_endpoint_self_heals(client, collect_user):
    """★ 轮询端点读到僵尸任务 ⇒ 返回 failed（不是永远 running）。"""
    task = _make_task(status="running", age_seconds=7200)
    client.force_login(collect_user)
    with override_settings(**COLLECT_CFG):
        resp = client.get(_url("collect_status", [task.id]))
    body = resp.json()
    assert body["status"] == 0
    assert body["data"]["status"] == "failed"
    assert "中断" in body["data"]["error_message"]
    task.refresh_from_db()
    assert task.status == "failed"


@pytest.mark.django_db
def test_collect_tasks_endpoint_self_heals(client, collect_user):
    """★ 列表端点读到僵尸任务 ⇒ 列表里显示 failed，不再是 running。"""
    stale = _make_task(status="running", age_seconds=7200)
    client.force_login(collect_user)
    with override_settings(**COLLECT_CFG):
        resp = client.get(_url("collect_tasks"))
    body = resp.json()
    assert body["status"] == 0
    row = [r for r in body["data"]["rows"] if r["id"] == stale.id][0]
    assert row["status"] == "failed"
