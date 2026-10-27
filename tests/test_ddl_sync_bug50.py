"""DBA-bug 50 回归测试: 库对列表页计数扇出 + 同步范围表述 + 模板注释泄漏

## 关联: docs/changelogs/2026-10-27_dba-bug-50-pair-list-count-fanout-and-sync-scope-display.md

核心覆盖:
1. ★ 计数扇出: 老代码 annotate(Count("tables"), Count("history")) 会跨两张表 JOIN,
   产生笛卡尔积 -> 页面上的「同步表数」「历史数」被放大成"清单数 × 历史数"。
   本测试用 5 清单 × 2 历史 的数据, 老代码会显示 10 / 10, 正确值是 3 / 2。
2. 「同步范围」表述: 必须显示"白名单为准", 不能再显示失效的"黑名单 (默认)"。
3. 「同步模式」筛选下拉已移除 (sync_mode 已不参与判定)。
4. ★ 模板注释泄漏: Django 的 {# #} 注释**只支持单行**, 多行会被当普通文本原样
   渲染到页面上。本测试断言渲染结果里不含字面量 "{#" / "{%"。
"""
import re

import pytest
from django.contrib.auth import get_user_model
from django.db.models import Count
from django.test import Client
from django.urls import reverse

from sql.extensions.ddl_sync.models import (
    DdlSyncHistory,
    DdlSyncPair,
    DdlSyncTable,
)
from sql.models import Instance, ResourceGroup, SqlWorkflow

pytestmark = pytest.mark.django_db

WHITELIST_TABLES = ("w1", "w2", "w3")
BLACKLIST_TABLES = ("b1", "b2")
HISTORY_ROWS = 2


def strip_tags(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)).strip()


def row_cells(html, pair_id):
    """抓列表页某个库对那一行的所有 <td> 文本"""
    for chunk in html.split("<tr>"):
        if "/ddl_sync/pair/%s/" % pair_id in chunk:
            return [strip_tags(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", chunk, re.S)]
    return []


@pytest.fixture
def pair_and_client(db):
    """造一个库对: 3 白 + 2 黑 + 2 条历史 (老代码会算成 5x2=10)

    测试库是空的 (--no-migrations 建库), 基础对象都要自己造。
    """
    from sql.models import Users

    inst, _ = Instance.objects.get_or_create(
        instance_name="b50 test instance",
        defaults=dict(type="master", db_type="mysql", host="127.0.0.1",
                      port=3306, user="root", password=""),
    )
    grp, _ = ResourceGroup.objects.get_or_create(
        group_name="b50 test group", defaults=dict(group_parent_id=0),
    )
    su = Users.objects.create_superuser(
        username="b50_admin", password="b50_admin_pwd", email="b50@test.local",
    )
    pair = DdlSyncPair.objects.create(
        name="b50 test pair", source_instance=inst, source_db="b50_src",
        target_instance=inst, target_db="b50_tgt", target_group=grp,
        target_group_name=grp.group_name, sync_mode="blacklist",
        enabled=True, created_by=su,
    )
    for t in WHITELIST_TABLES:
        DdlSyncTable.objects.create(pair=pair, table_name=t, sync_type="whitelist")
    for t in BLACKLIST_TABLES:
        DdlSyncTable.objects.create(pair=pair, table_name=t, sync_type="blacklist")
    wf = SqlWorkflow.objects.create(
        workflow_name="b50 test wf", group_id=grp.group_id, group_name=grp.group_name,
        instance=inst, db_name="b50_src", syntax_type=1, engineer=su.username,
        audit_auth_groups="1", status="workflow_review_pass",
    )
    for i in range(HISTORY_ROWS):
        DdlSyncHistory.objects.create(
            pair=pair, source_workflow=wf, table_name=WHITELIST_TABLES[i],
            ddl_text="ALTER TABLE `%s` ADD COLUMN `c%d` INT NULL;" % (WHITELIST_TABLES[i], i),
            sync_status="synced",
        )
    client = Client()
    client.force_login(su)
    return pair, client


# ===== 1) 计数扇出 (核心) =====

def test_old_orm_pattern_fans_out(pair_and_client):
    """坐实老写法会扇出 (5 清单 x 2 历史 = 10) —— 数据确实能触发这个 bug"""
    pair, _ = pair_and_client
    total = len(WHITELIST_TABLES) + len(BLACKLIST_TABLES)
    old = DdlSyncPair.objects.annotate(
        table_count=Count("tables"), history_count=Count("history"),
    ).get(id=pair.id)
    assert old.table_count == total * HISTORY_ROWS, "老写法必须表现为笛卡尔积, 否则测试数据无效"
    assert old.history_count == total * HISTORY_ROWS, "老写法必须表现为笛卡尔积, 否则测试数据无效"


def test_pair_list_counts_are_not_fanned_out(pair_and_client):
    """★ 同步表数 = 白名单数(3), 历史数 = 2 —— 不能是扇出的 10"""
    pair, client = pair_and_client
    r = client.get(reverse("ddl_sync:pair_list"))
    assert r.status_code == 200
    cells = row_cells(r.content.decode("utf-8"), pair.id)
    assert len(cells) >= 8, "没抓到库对那一行: %s" % cells
    assert cells[6] == str(len(WHITELIST_TABLES)), "同步表数应为白名单数, 实际 %s" % cells[6]
    assert cells[7] == str(HISTORY_ROWS), "历史数应为 %s, 实际 %s" % (HISTORY_ROWS, cells[7])


def test_pair_list_shows_sync_scope_composition(pair_and_client):
    """「同步范围」列要说明白: 白名单为准 + 清单总数 + 排除数"""
    pair, client = pair_and_client
    r = client.get(reverse("ddl_sync:pair_list"))
    plain = strip_tags(r.content.decode("utf-8"))
    assert "白名单为准" in plain
    assert "黑名单 (默认)" not in plain, "失效的旧表述不能出现"
    assert "清单 %s" % (len(WHITELIST_TABLES) + len(BLACKLIST_TABLES)) in plain
    assert "排除 %s" % len(BLACKLIST_TABLES) in plain


def test_pair_list_sync_mode_filter_removed(pair_and_client):
    """sync_mode 已不参与判定, 筛选下拉必须移除 (否则筛「白名单」得 0 条)"""
    _, client = pair_and_client
    html = client.get(reverse("ddl_sync:pair_list")).content.decode("utf-8")
    assert 'name="sync_mode"' not in html
    assert "同步模式:" not in strip_tags(html)


# ===== 2) 详情页 =====

def test_pair_detail_has_no_sync_scope_alert(pair_and_client):
    """产品负责人拍板: 「同步范围说明」alert 不需要展示"""
    pair, client = pair_and_client
    html = client.get(reverse("ddl_sync:pair_detail", args=(pair.id,))).content.decode("utf-8")
    assert "同步范围说明" not in strip_tags(html)
    assert "effective_whitelist_count" not in html


def test_pair_detail_sync_scope_wording_is_correct(pair_and_client):
    """详情页那句「业务库全同步, 显式排除」在新语义下是反的, 必须改掉"""
    pair, client = pair_and_client
    plain = strip_tags(
        client.get(reverse("ddl_sync:pair_detail", args=(pair.id,))).content.decode("utf-8")
    )
    assert "白名单为准" in plain
    assert "白名单里的表会同步" in plain
    assert "业务库全同步" not in plain
    assert "黑名单 (默认)" not in plain


# ===== 3) 模板注释泄漏 =====

def test_pages_do_not_leak_template_comments(pair_and_client):
    """★ Django 的 {# #} 只支持单行, 多行注释会原样渲染到页面上"""
    pair, client = pair_and_client
    for url in (
        reverse("ddl_sync:pair_list"),
        reverse("ddl_sync:pair_detail", args=(pair.id,)),
    ):
        html = client.get(url).content.decode("utf-8")
        assert "{#" not in html, "%s 泄漏了模板注释" % url
        assert "{%" not in html, "%s 泄漏了模板标签" % url


# ===== 4) 筛选功能回归 =====

def test_keyword_filter_still_works(pair_and_client):
    pair, client = pair_and_client
    r = client.get(reverse("ddl_sync:pair_list"), {"keyword": pair.source_db})
    assert r.status_code == 200
    assert pair.source_db in strip_tags(r.content.decode("utf-8"))


def test_enabled_filter_still_works(pair_and_client):
    _, client = pair_and_client
    assert client.get(reverse("ddl_sync:pair_list"), {"enabled": "true"}).status_code == 200
    assert client.get(reverse("ddl_sync:pair_list"), {"enabled": "false"}).status_code == 200
