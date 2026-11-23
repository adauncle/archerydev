"""compute_diff 的 Doris 分支回归测试 —— 差集必须按 ods_<简称>_<表名>_<后缀> 算

## 关联: docs/changelogs/2026-11-20_ddl-sync-compute-diff-doris.md

核心覆盖:
1. ★ Doris 目标库时, 建议白名单 = 源表在 Doris **有对应表**的 (不是空集!)
2. ★ 建议黑名单 = 源表在 Doris **无对应表**的 (不是全集)
3. orphans 只算**本库简称前缀下**的表 (不把别的业务库的表倒进来)
4. 简称没配 / 一张都没命中 -> 给出 hint (Doris 简称配错要能被看见)
5. source_count / target_count 是真实张数 (前端不再靠反推)
6. MySQL 路线行为**逐条不变** (回归保护)
"""
import pytest

from sql.extensions.ddl_sync.models import DdlSyncPair
from sql.extensions.ddl_sync.services import compute_diff as CD

pytestmark = pytest.mark.django_db


# 模拟生产的 ods 库 (334 张表横跨 12 个业务库, 这里取 3 组够用)
DORIS_TABLES = [
    # accard 组 (hly_accesscard)
    "ods_accard_accesscard_account_df",
    "ods_accard_accesscard_groupuser_df",
    "ods_accard_accesscard_black_detail_di",
    # bill 组 (hly_billing)
    "ods_bill_invoice_account_df",
    "ods_bill_invoice_apply_di",
    # user 组 (hly_usercenter) —— 别的业务库, 不该出现在本库对的 orphans 里
    "ods_user_usercenter_profile_df",
    # 不带前缀的怪表
    "some_other_table",
]

SOURCE_TABLES = [
    "accesscard_account",
    "accesscard_groupuser",
    "accesscard_black_detail",
    "accesscard_no_doris_table",
    "invoice_account",
    "invoice_apply",
    "invoice_no_doris_table",
]


@pytest.fixture
def doris_pair(db):
    from sql.models import Instance, ResourceGroup, Users

    mysql_inst, _ = Instance.objects.get_or_create(
        instance_name="cd_doris test mysql",
        defaults=dict(type="master", db_type="mysql", host="127.0.0.1",
                      port=3306, user="root", password=""),
    )
    doris_inst, _ = Instance.objects.get_or_create(
        instance_name="cd_doris test doris",
        defaults=dict(type="master", db_type="doris", host="127.0.0.1",
                      port=9030, user="root", password=""),
    )
    grp, _ = ResourceGroup.objects.get_or_create(
        group_name="cd_doris test group", defaults=dict(group_parent_id=0),
    )
    su = Users.objects.create_superuser(
        username="cd_doris_admin", password="cd_doris_pwd", email="cd@test.local",
    )
    pair = DdlSyncPair.objects.create(
        name="cd_doris pair", source_instance=mysql_inst, source_db="cd_src",
        target_instance=doris_inst, target_db="ods", target_group=grp,
        target_group_name=grp.group_name, sync_mode="blacklist",
        enabled=True, created_by=su,
        target_table_prefix="accard", target_table_suffixes="df,di",
    )
    return pair


def _patch_fetch(monkeypatch, source_tables, target_tables):
    def fake(instance, db_name):
        return list(source_tables if db_name == "cd_src" else target_tables)
    monkeypatch.setattr(CD, "_fetch_tables", fake)


# ===== 1. Doris 差集方向 =====

def test_doris_whitelist_is_not_empty(monkeypatch, doris_pair):
    """★ 老代码这里恒为 0 张 (Doris 表名 != 源表名)"""
    _patch_fetch(monkeypatch, SOURCE_TABLES, DORIS_TABLES)
    d = CD.compute_diff(doris_pair)
    assert d["whitelist"] == [
        "accesscard_account",
        "accesscard_black_detail",
        "accesscard_groupuser",
    ], "有 Doris 对应表的源表必须进建议白名单, 实际 %s" % d["whitelist"]


def test_doris_blacklist_is_only_tables_without_counterpart(monkeypatch, doris_pair):
    """★ 老代码这里恒为全集 (全部源表)

    注意: 本库对简称是 accard, 所以候选表名是 ods_accard_<表名>_<后缀>。
    ods_bill_* 那组虽然存在, 但**不属于本库对** —— 这正好验证了前缀隔离:
    只有本库简称下的表才算命中。
    """
    _patch_fetch(monkeypatch, SOURCE_TABLES, DORIS_TABLES)
    d = CD.compute_diff(doris_pair)
    assert d["blacklist"] == [
        "accesscard_no_doris_table",
        "invoice_account",
        "invoice_apply",
        "invoice_no_doris_table",
    ], "只有本库简称下没对应表的才该进黑名单, 实际 %s" % d["blacklist"]


def test_doris_whitelist_and_blacklist_partition_source(monkeypatch, doris_pair):
    _patch_fetch(monkeypatch, SOURCE_TABLES, DORIS_TABLES)
    d = CD.compute_diff(doris_pair)
    assert sorted(d["whitelist"] + d["blacklist"]) == sorted(SOURCE_TABLES)
    assert not (set(d["whitelist"]) & set(d["blacklist"]))


# ===== 2. orphans 只算本库前缀 =====

def test_doris_orphans_only_own_prefix(monkeypatch, doris_pair):
    """别的业务库的表 (ods_user_*) 不该进本库对的孤儿列表"""
    _patch_fetch(monkeypatch, SOURCE_TABLES, DORIS_TABLES)
    d = CD.compute_diff(doris_pair)
    assert d["orphans"] == [], "本库前缀下没有无主表, 实际 %s" % d["orphans"]
    assert not any(t.startswith("ods_user_") for t in d["orphans"])
    assert not any(t.startswith("ods_bill_") for t in d["orphans"])


def test_doris_orphans_lists_unclaimed_own_prefix_tables(monkeypatch, doris_pair):
    """本库前缀下、有 Doris 表但源库没有对应源表的 -> 真孤儿"""
    _patch_fetch(monkeypatch, ["accesscard_account"], DORIS_TABLES)
    d = CD.compute_diff(doris_pair)
    assert d["orphans"] == [
        "ods_accard_accesscard_black_detail_di",
        "ods_accard_accesscard_groupuser_df",
    ], "实际 %s" % d["orphans"]


# ===== 3. 计数与 hint =====

def test_counts_are_real_numbers(monkeypatch, doris_pair):
    _patch_fetch(monkeypatch, SOURCE_TABLES, DORIS_TABLES)
    d = CD.compute_diff(doris_pair)
    assert d["source_count"] == len(SOURCE_TABLES)
    assert d["target_count"] == len(DORIS_TABLES)


def test_hint_when_prefix_not_configured(monkeypatch, doris_pair):
    """Doris 库对没配简称 -> 必须提示, 否则 DBA 看到空建议一头雾水"""
    doris_pair.target_table_prefix = ""
    _patch_fetch(monkeypatch, SOURCE_TABLES, DORIS_TABLES)
    d = CD.compute_diff(doris_pair)
    assert d["hint"], "没配简称时必须有提示"
    assert "简称" in d["hint"]


def test_hint_when_nothing_matched(monkeypatch, doris_pair):
    """简称配错 (一张都没命中) -> 必须提示"""
    doris_pair.target_table_prefix = "wrong_prefix"
    _patch_fetch(monkeypatch, SOURCE_TABLES, DORIS_TABLES)
    d = CD.compute_diff(doris_pair)
    assert d["whitelist"] == []
    assert d["hint"], "一张都没命中时必须有提示"
    assert "wrong_prefix" in d["hint"], "提示里要写出现在配的是什么"


def test_no_hint_when_all_good(monkeypatch, doris_pair):
    _patch_fetch(monkeypatch, SOURCE_TABLES, DORIS_TABLES)
    d = CD.compute_diff(doris_pair)
    assert d["hint"] == ""


# ===== 4. MySQL 路线行为不变 (回归保护) =====

def test_mysql_pair_behavior_unchanged(db, monkeypatch):
    """MySQL->MySQL 路线必须还是「表名相等」的交集/差集"""
    from sql.models import Instance, ResourceGroup, Users

    inst, _ = Instance.objects.get_or_create(
        instance_name="cd_mysql test inst",
        defaults=dict(type="master", db_type="mysql", host="127.0.0.1",
                      port=3306, user="root", password=""),
    )
    grp, _ = ResourceGroup.objects.get_or_create(
        group_name="cd_mysql test group", defaults=dict(group_parent_id=0),
    )
    su = Users.objects.create_superuser(
        username="cd_mysql_admin", password="cd_mysql_pwd", email="cdm@test.local",
    )
    pair = DdlSyncPair.objects.create(
        name="cd_mysql pair", source_instance=inst, source_db="cd_src",
        target_instance=inst, target_db="cd_tgt", target_group=grp,
        target_group_name=grp.group_name, sync_mode="blacklist",
        enabled=True, created_by=su,
    )
    src = ["t1", "t2", "t3"]
    tgt = ["t2", "t3", "t4"]
    _patch_fetch(monkeypatch, src, tgt)
    d = CD.compute_diff(pair)
    assert d["whitelist"] == ["t2", "t3"]
    assert d["blacklist"] == ["t1"]
    assert d["orphans"] == ["t4"]
    assert d["source_count"] == 3
    assert d["target_count"] == 3
    assert d["hint"] == ""
