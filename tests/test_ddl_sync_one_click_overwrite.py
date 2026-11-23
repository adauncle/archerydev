"""一键配覆盖模式闸口 + 增量模式回归测试

## 关联: docs/changelogs/2026-11-20_ddl-sync-one-click-overwrite-guard.md

核心覆盖:
1. ★ 覆盖模式 + 库对已有配置 + 没带 confirm_overwrite -> API 直接 400, **一行都不删**
2. 覆盖模式 + 带 confirm_overwrite -> 正常覆盖
3. ★ 增量模式 (mode=incremental) -> **不删现有**, 只 add 新的, 已存在的跳过
4. 增量模式: 同一张表既勾白又勾黑 -> 按黑名单 (跟 _should_sync 一致)
5. mode 非法 -> 400
6. 库对本来就没有配置时, 覆盖模式不需要 confirm (老调用方不受影响)
"""
import json

import pytest
from django.test import Client
from django.urls import reverse

from sql.extensions.ddl_sync.models import DdlSyncPair, DdlSyncTable
from sql.extensions.ddl_sync.services.one_click_setup import (
    MODE_INCREMENTAL,
    MODE_OVERWRITE,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def pair_and_client(db):
    from sql.models import Instance, ResourceGroup, Users

    inst, _ = Instance.objects.get_or_create(
        instance_name="occ test inst",
        defaults=dict(type="master", db_type="mysql", host="127.0.0.1",
                      port=3306, user="root", password=""),
    )
    grp, _ = ResourceGroup.objects.get_or_create(
        group_name="occ test group", defaults=dict(group_parent_id=0),
    )
    su = Users.objects.create_superuser(
        username="occ_admin", password="occ_pwd", email="occ@test.local",
    )
    pair = DdlSyncPair.objects.create(
        name="occ pair", source_instance=inst, source_db="occ_src",
        target_instance=inst, target_db="occ_tgt", target_group=grp,
        target_group_name=grp.group_name, sync_mode="blacklist",
        enabled=True, created_by=su,
    )
    client = Client()
    client.force_login(su)
    return pair, client


def _url(pair):
    return reverse("ddl_sync:one_click_setup", args=[pair.id])


def _post(client, pair, **extra):
    body = {"accept_whitelist": [], "accept_blacklist": []}
    body.update(extra)
    return client.post(_url(pair), data=json.dumps(body),
                       content_type="application/json")


# ===== 1. 覆盖模式闸口 =====

def test_overwrite_without_confirm_is_rejected(pair_and_client):
    """★ 误点保护: 已有配置 + 覆盖模式 + 没确认 -> 400, 且一行都不能删"""
    pair, client = pair_and_client
    DdlSyncTable.objects.create(
        pair=pair, table_name="keep_me", sync_type="whitelist")

    r = _post(client, pair, accept_whitelist=["new_t"])

    assert r.status_code == 400, "没带 confirm_overwrite 必须被拒"
    assert r.json()["ok"] is False
    # 关键: 现有配置一行都没动
    assert DdlSyncTable.objects.filter(pair=pair).count() == 1
    assert DdlSyncTable.objects.filter(
        pair=pair, table_name="keep_me", sync_type="whitelist").count() == 1


def test_reject_message_states_how_many_will_be_deleted(pair_and_client):
    """★ 拒绝消息里必须写清楚「将删除 N 条」和怎么绕过"""
    pair, client = pair_and_client
    for t in ("t1", "t2", "t3"):
        DdlSyncTable.objects.create(
            pair=pair, table_name=t, sync_type="whitelist")

    r = _post(client, pair, accept_whitelist=["new_t"])
    msg = r.json()["error"]
    assert "3" in msg, "消息里要写明将删除几条: %s" % msg
    assert "confirm_overwrite" in msg
    assert "incremental" in msg, "要告诉 DBA 还有增量这个选项"


def test_overwrite_with_confirm_works(pair_and_client):
    pair, client = pair_and_client
    DdlSyncTable.objects.create(
        pair=pair, table_name="old_t", sync_type="whitelist")

    r = _post(client, pair, accept_whitelist=["new_t"], confirm_overwrite=True)

    assert r.status_code == 200
    assert r.json()["ok"] is True
    names = list(DdlSyncTable.objects.filter(pair=pair).values_list(
        "table_name", flat=True))
    assert names == ["new_t"], "覆盖后应只剩新清单, 实际 %s" % names


def test_overwrite_without_existing_config_needs_no_confirm(pair_and_client):
    """库对本来没配置时, 覆盖模式不该要确认 (老调用方不受影响)"""
    pair, client = pair_and_client
    assert DdlSyncTable.objects.filter(pair=pair).count() == 0

    r = _post(client, pair, accept_whitelist=["t1"])

    assert r.status_code == 200
    assert DdlSyncTable.objects.filter(pair=pair).count() == 1


# ===== 2. 增量模式 =====

def test_incremental_does_not_delete_existing(pair_and_client):
    """★ 增量模式的核心保证: 现有配置一行都不删"""
    pair, client = pair_and_client
    for t in ("old1", "old2"):
        DdlSyncTable.objects.create(
            pair=pair, table_name=t, sync_type="whitelist")

    r = _post(client, pair, accept_whitelist=["new1"], mode=MODE_INCREMENTAL)

    assert r.status_code == 200
    assert r.json()["ok"] is True
    names = sorted(DdlSyncTable.objects.filter(pair=pair).values_list(
        "table_name", flat=True))
    assert names == ["new1", "old1", "old2"], "实际 %s" % names


def test_incremental_skips_existing(pair_and_client):
    """已存在的表不重复写入, 计入 skipped"""
    pair, client = pair_and_client
    DdlSyncTable.objects.create(
        pair=pair, table_name="dup", sync_type="whitelist")

    r = _post(client, pair, accept_whitelist=["dup", "fresh"],
              mode=MODE_INCREMENTAL)

    assert r.status_code == 200
    data = r.json()["data"]
    assert data["whitelist_count"] == 1, "只应新增 1 张"
    assert data["skipped_count"] == 1, "重复的应计为跳过"
    assert data["deleted_count"] == 0, "增量模式不能删任何东西"
    assert DdlSyncTable.objects.filter(pair=pair).count() == 2


def test_incremental_blacklist_wins(pair_and_client):
    """同一张表既勾白又勾黑 -> 按黑名单 (跟 _should_sync 判定顺序一致)"""
    pair, client = pair_and_client

    r = _post(client, pair,
              accept_whitelist=["both"], accept_blacklist=["both"],
              mode=MODE_INCREMENTAL)

    assert r.status_code == 200
    rows = list(DdlSyncTable.objects.filter(pair=pair).values_list(
        "table_name", "sync_type"))
    assert rows == [("both", "blacklist")], "实际 %s" % rows


def test_incremental_does_not_touch_existing_sync_type(pair_and_client):
    """增量模式不修改已有行的 sync_type (只 add)"""
    pair, client = pair_and_client
    DdlSyncTable.objects.create(
        pair=pair, table_name="t", sync_type="whitelist")

    _post(client, pair, accept_blacklist=["t"], mode=MODE_INCREMENTAL)

    rows = list(DdlSyncTable.objects.filter(pair=pair).values_list(
        "table_name", "sync_type"))
    # 原来在白名单里的 t 不会被挪走 (增量只 add), 但黑名单那条会被 add
    assert ("t", "whitelist") in rows
    assert ("t", "blacklist") in rows


# ===== 3. 参数校验 =====

def test_invalid_mode_is_rejected(pair_and_client):
    pair, client = pair_and_client
    r = _post(client, pair, accept_whitelist=["t"], mode="nonsense")
    assert r.status_code == 400
    assert r.json()["ok"] is False
    assert DdlSyncTable.objects.filter(pair=pair).count() == 0


def test_non_array_input_is_rejected(pair_and_client):
    pair, client = pair_and_client
    r = _post(client, pair, accept_whitelist="not-a-list")
    assert r.status_code == 400
    assert DdlSyncTable.objects.filter(pair=pair).count() == 0


def test_overwrite_is_default_mode(pair_and_client):
    """不传 mode 时默认还是覆盖 (向后兼容)"""
    pair, client = pair_and_client
    DdlSyncTable.objects.create(
        pair=pair, table_name="old", sync_type="whitelist")
    r = _post(client, pair, accept_whitelist=["new"], confirm_overwrite=True)
    assert r.json()["data"]["mode"] == MODE_OVERWRITE


# ===== 4. 服务层去重 =====

def test_duplicate_input_does_not_crash(pair_and_client):
    """重复勾选同一张表不该撞 unique_together"""
    pair, client = pair_and_client
    r = _post(client, pair, accept_whitelist=["dup", "dup", "dup"])
    assert r.status_code == 200
    assert DdlSyncTable.objects.filter(pair=pair).count() == 1
