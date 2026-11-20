"""DdlSync 审计日志 detail schema 回归测试 —— 库对详情页不能 500

## 关联: docs/changelogs/2026-11-20_ddl-sync-audit-log-detail-schema.md

核心覆盖:
1. ★ bulk_import 审计日志的 detail_json **缺 table_names 键**时, 库对详情页必须 200 而不是 500。
   根因: 模板 _audit_log_detail.html 用
   `{% with tables=detail.tables|default:detail.table_names %}`, 而 Django 的 `{% with %}`
   解析 filter 参数时**不带 ignore_failures** (不像 `{% if %}` / `{{ }}` 缺 key 只当空串),
   缺键直接抛 VariableDoesNotExist -> 整个详情页 500。
2. 归一化只补缺的, 不覆盖已有的 table_names。
3. imported_count 缺时回落到老的 count 键。
4. detail_json 完全为空 / 不是 dict 时也不能炸页面。
5. 其它 action (create / one_click / add_table) 不受影响。
"""
import json

import pytest
from django.test import Client
from django.urls import reverse

from sql.extensions.ddl_sync.models import (
    DdlSyncAuditLog,
    DdlSyncPair,
    DdlSyncTable,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def pair_and_client(db):
    from sql.models import Instance, ResourceGroup, Users

    inst, _ = Instance.objects.get_or_create(
        instance_name="audit schema test instance",
        defaults=dict(type="master", db_type="mysql", host="127.0.0.1",
                      port=3306, user="root", password=""),
    )
    grp, _ = ResourceGroup.objects.get_or_create(
        group_name="audit schema test group", defaults=dict(group_parent_id=0),
    )
    su = Users.objects.create_superuser(
        username="audit_schema_admin", password="audit_schema_pwd",
        email="audit_schema@test.local",
    )
    pair = DdlSyncPair.objects.create(
        name="audit schema test pair", source_instance=inst, source_db="asrc",
        target_instance=inst, target_db="atgt", target_group=grp,
        target_group_name=grp.group_name, sync_mode="blacklist",
        enabled=True, created_by=su,
    )
    DdlSyncTable.objects.create(
        pair=pair, table_name="t_whitelist", sync_type="whitelist")
    client = Client()
    client.force_login(su)
    return pair, client, su


def _detail_url(pair):
    return reverse("ddl_sync:pair_detail", args=[pair.id])


def _make_log(pair, action, detail):
    return DdlSyncAuditLog.objects.create(
        pair=pair, action=action, operator=None, operator_display="",
        detail_json=json.dumps(detail, ensure_ascii=False),
    )


# ===== 1) 核心: 缺 table_names 不能 500 =====

def test_bulk_import_log_without_table_names_does_not_crash_detail_page(pair_and_client):
    """★ 老 schema (只写 tables, 不写 table_names) 的 bulk_import 日志 -> 详情页必须 200"""
    pair, client, _ = pair_and_client
    _make_log(pair, "bulk_import", {
        "sync_type": "whitelist", "count": 3, "tables": ["t1", "t2", "t3"],
    })
    r = client.get(_detail_url(pair))
    assert r.status_code == 200, (
        "库对详情页 500 了 —— bulk_import 日志缺 table_names 键, "
        "模板 {% with %} 解析 detail.table_names 直接抛 VariableDoesNotExist"
    )


def test_bulk_import_log_without_table_names_shows_table_list(pair_and_client):
    """归一化后, 表名要能正常渲染出来 (不只是不 500)"""
    pair, client, _ = pair_and_client
    _make_log(pair, "bulk_import", {
        "sync_type": "whitelist", "count": 3, "tables": ["t1", "t2", "t3"],
    })
    body = client.get(_detail_url(pair)).content.decode("utf-8")
    assert "t1" in body and "t2" in body and "t3" in body, "表名列表没渲染出来"


def test_bulk_import_log_with_empty_detail_does_not_crash(pair_and_client):
    """detail_json 是空 dict —— 连 tables 都没有, 也不能炸页面"""
    pair, client, _ = pair_and_client
    _make_log(pair, "bulk_import", {})
    r = client.get(_detail_url(pair))
    assert r.status_code == 200


def test_bulk_import_log_with_empty_string_detail_does_not_crash(pair_and_client):
    """detail_json 是空串 —— 走 _raw 分支, 也不能炸页面"""
    pair, client, _ = pair_and_client
    DdlSyncAuditLog.objects.create(
        pair=pair, action="bulk_import", operator=None, operator_display="",
        detail_json="",
    )
    r = client.get(_detail_url(pair))
    assert r.status_code == 200


def test_bulk_import_log_with_broken_json_does_not_crash(pair_and_client):
    """detail_json 是坏 JSON —— 走 _raw 兜底, 也不能炸页面"""
    pair, client, _ = pair_and_client
    DdlSyncAuditLog.objects.create(
        pair=pair, action="bulk_import", operator=None, operator_display="",
        detail_json="{not json",
    )
    r = client.get(_detail_url(pair))
    assert r.status_code == 200


# ===== 2) 归一化语义: 只补缺, 不覆盖 =====

def test_normalization_does_not_overwrite_existing_table_names(pair_and_client):
    """已有 table_names 时保持原值 (不被归一化覆盖)

    注意: 模板的取值优先级是 `detail.tables|default:detail.table_names` ——
    tables 非空时**优先用 tables**, table_names 只是 tables 为空时的兜底。
    所以两个都在时, 页面渲染的是 tables 里的值。
    """
    pair, client, _ = pair_and_client
    _make_log(pair, "bulk_import", {
        "sync_type": "whitelist",
        "tables": ["from_tables"],
        "table_names": ["from_table_names"],
    })
    body = client.get(_detail_url(pair)).content.decode("utf-8")
    assert "from_tables" in body, "模板应优先渲染 detail.tables 里的值"
    assert "from_table_names" not in body, "template 的 default 兜底不该抢在 tables 前面"


def test_imported_count_falls_back_to_count(pair_and_client):
    """老 schema 的 count 键要能当 imported_count 用"""
    pair, client, _ = pair_and_client
    _make_log(pair, "bulk_import", {
        "sync_type": "whitelist", "count": 7, "tables": ["x"] * 7,
    })
    body = client.get(_detail_url(pair)).content.decode("utf-8")
    assert "7" in body, "count 没被当成 imported_count 渲染出来"


def test_canonical_schema_still_works(pair_and_client):
    """正式 schema (tables + table_names 都写) 不受影响"""
    pair, client, _ = pair_and_client
    _make_log(pair, "bulk_import", {
        "sync_type": "whitelist", "imported_count": 2, "skipped_count": 1,
        "duration_ms": 13, "tables": ["a", "b"], "table_names": ["a", "b"],
    })
    r = client.get(_detail_url(pair))
    assert r.status_code == 200
    body = r.content.decode("utf-8")
    assert "a" in body and "b" in body


# ===== 3) 其它 action 不受影响 =====

@pytest.mark.parametrize("action,detail", [
    ("create", {"name": "p", "sync_mode": "blacklist", "enabled": True}),
    ("enable", {"from": False, "to": True}),
    ("one_click", {"tables": {"whitelist": ["w1"], "blacklist": ["b1"]},
                   "whitelist_count": 1, "blacklist_count": 1, "duration_ms": 5}),
    ("add_table", {"table_name": "t1", "sync_type": "whitelist"}),
    ("delete_table", {"table_name": "t1", "sync_type": "whitelist"}),
    ("transform_change", {"table_name": "t1", "old_rule": {}, "new_rule": {"a": 1}}),
])
def test_other_actions_render_normally(pair_and_client, action, detail):
    """9 类 action 里其余的 detail schema 都不受影响"""
    pair, client, _ = pair_and_client
    _make_log(pair, action, detail)
    r = client.get(_detail_url(pair))
    assert r.status_code == 200, "%s 的 detail schema 渲染炸了" % action


def test_one_click_action_without_tables_key_does_not_crash(pair_and_client):
    """one_click 缺 tables 键 -> 模板 {% if detail.tables %} 是安全的, 不能炸"""
    pair, client, _ = pair_and_client
    _make_log(pair, "one_click", {"whitelist_count": 0, "duration_ms": 1})
    r = client.get(_detail_url(pair))
    assert r.status_code == 200


# ===== 4) enable / disable 同类问题 (兜底键 operate_from / operate_to) =====

@pytest.mark.parametrize("action", ["enable", "disable"])
def test_enable_disable_log_without_operate_keys_does_not_crash(pair_and_client, action):
    """★ 只写 from/to (老 D35 schema) 的 enable/disable 日志 -> 详情页必须 200

    模板 {{ detail.from|default:detail.operate_from }} 的兜底值是**提前解析**的,
    缺 operate_from / operate_to 就抛 VariableDoesNotExist -> 整个页面 500。
    """
    pair, client, _ = pair_and_client
    _make_log(pair, action, {"from": False, "to": True})
    r = client.get(_detail_url(pair))
    assert r.status_code == 200, (
        "库对详情页 500 了 —— %s 日志缺 operate_from / operate_to 键, "
        "模板 default 的兜底值提前解析直接抛 VariableDoesNotExist" % action
    )


def test_enable_log_shows_boolean_transition(pair_and_client):
    """归一化后 from/to 的布尔值要能正常渲染出来"""
    pair, client, _ = pair_and_client
    _make_log(pair, "enable", {"from": False, "to": True})
    body = client.get(_detail_url(pair)).content.decode("utf-8")
    assert "False" in body and "True" in body, "布尔值没渲染出来"


def test_normalization_does_not_overwrite_existing_operate_keys(pair_and_client):
    """已有 operate_from/operate_to 时保持原值

    注意: 模板 `{{ detail.from|default:detail.operate_from }}` 里, from/to 是布尔,
    **False 也是假值** -> default 过滤会走兜底值。所以这里 from/to 都取 False,
    才能观察到兜底键 operate_from/operate_to 真的被用上了。
    """
    pair, client, _ = pair_and_client
    _make_log(pair, "enable", {
        "from": False, "to": False,
        "operate_from": "OP_FROM", "operate_to": "OP_TO",
    })
    body = client.get(_detail_url(pair)).content.decode("utf-8")
    assert "OP_FROM" in body, "已有的 operate_from 被覆盖了"
    assert "OP_TO" in body, "已有的 operate_to 被覆盖了"
