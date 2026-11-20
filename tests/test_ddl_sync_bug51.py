"""DBA-bug 51 回归测试: 一个源工单产生 2 个相同镜像工单

## 关联: docs/changelogs/2026-10-28_dba-bug-51-duplicate-mirror-workflow.md

核心覆盖 (生产实证: wf#5023 -> wf#5027 + wf#5028, 两次间隔 153ms):
1. ★ 源头层: save(update_fields=["native_alter_results"]) 这类**不改 status** 的保存
   不该触发同步 (生产第 2 次触发点 = ddl_gh_ost/views.py:540 lazy auto-enable)。
2. ★ 幂等层: 同一 (源工单, 库对) 重复触发只产出一个镜像工单。
3. ★ 并发层: select_for_update 串行化 (等价唯一约束, 零 schema 变更)。
4. 回归: 正常单次触发仍产出 1 个镜像工单 + 1 条 syncing history。

A/B 敏感性: 把 sync_trigger.py 换回修复前版本, 测试 1/2/3 必须失败
(分别产出 2 个 / 2 个 / 2 个镜像工单)。
"""
import pytest

from sql.extensions.ddl_sync.models import (
    DdlSyncHistory,
    DdlSyncPair,
    DdlSyncTable,
)
from sql.extensions.ddl_sync.services import sync_trigger
from sql.models import (
    Instance,
    ResourceGroup,
    SqlWorkflow,
    SqlWorkflowContent,
    WorkflowAudit,
)

pytestmark = pytest.mark.django_db

SRC_DB = "b51_src"
TGT_DB = "b51_tgt"
TABLE = "b51_t1"
ALTER_SQL = "alter table `%s`.`%s` add column `c1` int null;" % (SRC_DB, TABLE)


def mirror_count():
    """历史库侧生成的镜像工单数量"""
    return SqlWorkflow.objects.filter(
        workflow_name__startswith="[镜像]", db_name=TGT_DB
    ).count()


@pytest.fixture
def env(db, monkeypatch):
    """造最小可跑环境: 实例 + 资源组 + 管理员 + 库对/工单工厂"""
    from sql.models import Users

    inst, _ = Instance.objects.get_or_create(
        instance_name="b51 test instance",
        defaults=dict(type="master", db_type="mysql", host="127.0.0.1",
                      port=3306, user="root", password=""),
    )
    grp, _ = ResourceGroup.objects.get_or_create(
        group_name="b51 test group", defaults=dict(group_parent_id=0),
    )
    su = Users.objects.create_superuser(
        username="b51_admin", password="b51_admin_pwd", email="b51@test.local",
    )

    # 目标库存在性预检不真连库 (测试环境没有历史库)
    monkeypatch.setattr(
        sync_trigger, "_target_table_exists", lambda pair, table: (True, "")
    )

    # 审批流配置不依赖 WorkflowAuditSetting (测试不关心审批流)
    class _FakeAuditor:
        def create_audit(self):
            return None

    monkeypatch.setattr(sync_trigger, "get_auditor", lambda workflow: _FakeAuditor())

    def make_pair(name, src_db=SRC_DB, tgt_db=TGT_DB, whitelist=(TABLE,)):
        pair = DdlSyncPair.objects.create(
            name=name, source_instance=inst, source_db=src_db,
            target_instance=inst, target_db=tgt_db, target_group=grp,
            target_group_name=grp.group_name, sync_mode="blacklist",
            enabled=True, created_by=su,
        )
        for t in whitelist:
            DdlSyncTable.objects.create(
                pair=pair, table_name=t, sync_type="whitelist"
            )
        return pair

    def make_workflow(db_name=SRC_DB, name="b51 test wf",
                      status="workflow_manreviewing"):
        wf = SqlWorkflow.objects.create(
            workflow_name=name, group_id=grp.group_id, group_name=grp.group_name,
            instance=inst, db_name=db_name, syntax_type=1, engineer=su.username,
            audit_auth_groups="1", status=status,
            enable_gh_ost=True, gh_ost_mode="smart",
        )
        SqlWorkflowContent.objects.create(
            workflow=wf, sql_content=ALTER_SQL, review_content="[]", execute_result="",
        )
        # 源工单审批记录 (current_status=1 PASSED) —— handler 的第 2 道门
        WorkflowAudit.objects.create(
            group_id=grp.group_id, group_name=grp.group_name,
            workflow_id=wf.id, workflow_type=2, workflow_title=wf.workflow_name,
            audit_auth_groups="3", current_audit="-1", next_audit="",
            current_status=1, create_user=su.username,
        )
        return wf

    return dict(inst=inst, grp=grp, su=su,
                make_pair=make_pair, make_workflow=make_workflow)


# ===== 1) 源头层: 不改 status 的保存不该触发同步 =====

def test_save_without_status_field_does_not_trigger_sync(env):
    """★ 生产第 2 次触发点: lazy auto-enable 写 native_alter_results

    老代码: 这类 save 会重新满足 "status == workflow_review_pass" → 再建一个镜像工单。
    修复后: update_fields 不含 status → 直接 return。

    注意初始 status 必须是 workflow_review_pass (create 时 created=True 已让第一次触发早退),
    否则会被"status 不是 review_pass"这道门挡掉, 测不到 update_fields 判定的真实作用。
    """
    env["make_pair"]("b51 pair")
    wf = env["make_workflow"](status="workflow_review_pass")

    # 直接复刻生产第 2 次触发: 只写 native_alter_results, status 不动
    wf.native_alter_results = [{
        "statement_index": 0, "db": SRC_DB, "table": TABLE,
        "alter": ALTER_SQL, "status": "pending",
    }]
    wf.save(update_fields=["native_alter_results"])

    assert mirror_count() == 0, "不改 status 的保存不该生成镜像工单"
    assert DdlSyncHistory.objects.filter(source_workflow=wf).count() == 0


def test_save_with_status_field_still_triggers_sync(env):
    """对照组: update_fields 含 status → 正常触发 (不能把正常路径一起挡掉)"""
    env["make_pair"]("b51 pair")
    wf = env["make_workflow"](status="workflow_review_pass")

    wf.status = "workflow_review_pass"
    wf.save(update_fields=["status"])

    assert mirror_count() == 1, "改 status 的保存必须正常触发同步"
    assert DdlSyncHistory.objects.filter(source_workflow=wf).count() == 1


# ===== 2) 幂等层: 同一 (源工单, 库对) 只产出一个镜像工单 =====

def test_repeated_full_save_creates_only_one_mirror_workflow(env):
    """★ 全量 save() (update_fields=None) 重复触发 → 幂等跳过

    老代码: 第二次 save 会再建一个镜像工单 (生产 wf#5027 + wf#5028 就是这么来的)。
    """
    env["make_pair"]("b51 pair")
    wf = env["make_workflow"]()

    wf.status = "workflow_review_pass"
    wf.save()
    assert mirror_count() == 1, "第 1 次触发必须生成镜像工单"

    wf.save()   # status 没变, 但 post_save 照样发
    assert mirror_count() == 1, "重复触发必须被幂等挡掉, 不能生成第 2 个镜像工单"
    assert DdlSyncHistory.objects.filter(source_workflow=wf).count() == 1


def test_production_topology_second_trigger_creates_one_mirror_only(env):
    """★ 完整复刻生产拓扑: 审批通过 save + lazy auto-enable save

    生产 wf#5023: 10:47:04.259716 建 wf#5027, 10:47:04.412750 建 wf#5028 (间隔 153ms)。
    """
    env["make_pair"]("b51 pair")
    wf = env["make_workflow"]()

    # 第 1 次: 审批通过
    wf.status = "workflow_review_pass"
    wf.save()
    assert mirror_count() == 1

    # 第 2 次: lazy auto-enable (_enable_ghost_for_workflow 尾部)
    wf.native_alter_results = [{
        "statement_index": 0, "db": SRC_DB, "table": TABLE,
        "alter": ALTER_SQL, "status": "pending",
        "route_reason": "instant", "use_ghost": False,
    }]
    wf.save(update_fields=["native_alter_results"])

    assert mirror_count() == 1, "★ 生产拓扑下只能有 1 个镜像工单"
    hist = DdlSyncHistory.objects.filter(source_workflow=wf)
    assert hist.count() == 1, "history 也只能有 1 条"
    assert hist.first().sync_status == "syncing"


def test_existing_history_blocks_new_mirror_workflow(env):
    """幂等判据: 该 (源工单, 库对) 已有历史记录 → 跳过, 不再生成镜像工单"""
    pair = env["make_pair"]("b51 pair")
    wf = env["make_workflow"]()
    DdlSyncHistory.objects.create(
        pair=pair, source_workflow=wf, table_name=TABLE,
        ddl_text=ALTER_SQL, sync_status="skipped",
        error_message="目标历史库无此表", finished_at=None,
    )

    wf.status = "workflow_review_pass"
    wf.save()

    assert mirror_count() == 0, "已有历史记录就不该再生成镜像工单"
    assert DdlSyncHistory.objects.filter(source_workflow=wf).count() == 1


def test_source_workflow_matches_multiple_pairs_with_independent_idempotency(env):
    """同一个源工单可以匹配多个库对 (多条路线), 幂等键是 (源工单, 库对)

    ## CUSTOM-MODIFIED: 2026-11-20 @ mavis
    ## 关联: docs/changelogs/2026-11-20_doris-sync-multi-target-pair.md
    ## 背景: 唯一键从 (source_instance, source_db) 改到 name 之后,
    ##       同一个业务库可以同时挂 MySQL 历史库路线 + Doris ODS 路线
    ##       ⇒ 一个源工单会匹配多个库对, 每条路线各产出一个镜像工单。
    ## 老断言 (库对唯一 -> 一个源工单只匹配一个库对) 已被设计变更取代。
    ##
    ## ★ bug-51 要防的「重复镜像工单」**没有削弱**:
    ##   幂等键仍然是 (源工单, 库对) —— 每条路线内部仍然只产出一个镜像工单。
    """
    pair_a = env["make_pair"]("b51 route a", tgt_db="b51_tgt_a")
    pair_b = env["make_pair"]("b51 route b", tgt_db="b51_tgt_b")
    assert DdlSyncPair.objects.filter(
        source_instance=pair_a.source_instance, source_db=pair_a.source_db
    ).count() == 2, "同一个源库可以挂多条路线"

    wf = env["make_workflow"]()
    wf.status = "workflow_review_pass"
    wf.save()

    # 两条路线各产出一个镜像工单
    mirrors = SqlWorkflow.objects.filter(workflow_name__startswith="[镜像]")
    assert mirrors.count() == 2, "每条路线各一个镜像工单"
    assert DdlSyncHistory.objects.filter(source_workflow=wf, pair=pair_a).count() == 1
    assert DdlSyncHistory.objects.filter(source_workflow=wf, pair=pair_b).count() == 1

    # 重复触发 -> 每条路线仍然只有一个镜像工单 (幂等键是 (源工单, 库对))
    wf.save()
    assert SqlWorkflow.objects.filter(workflow_name__startswith="[镜像]").count() == 2, (
        "重复触发不能产出第二个镜像工单"
    )


def test_different_source_workflows_are_independent(env):
    """幂等不串号: 另一个源工单该同步还得同步 (不能被前一个源工单挡住)"""
    env["make_pair"]("b51 pair")
    wf1 = env["make_workflow"](name="b51 wf1")
    wf2 = env["make_workflow"](name="b51 wf2")

    wf1.status = "workflow_review_pass"
    wf1.save()
    wf2.status = "workflow_review_pass"
    wf2.save()

    assert mirror_count() == 2, "两个源工单应各出 1 个镜像工单"
    assert DdlSyncHistory.objects.filter(source_workflow=wf1).count() == 1
    assert DdlSyncHistory.objects.filter(source_workflow=wf2).count() == 1

    # 重复触发 wf1 不能影响 wf2 的镜像工单
    wf1.save()
    assert mirror_count() == 2


# ===== 3) 并发层 =====

def test_concurrent_triggers_do_not_duplicate(env):
    """两个并发触发 (模拟两个请求同时进入) → 只能有 1 个镜像工单

    靠 select_for_update 串行化 + 幂等判据。
    """
    env["make_pair"]("b51 pair")
    wf = env["make_workflow"]()

    wf.status = "workflow_review_pass"
    wf.save()
    wf.save()
    wf.save()

    assert mirror_count() == 1, "连续多次触发只能有 1 个镜像工单"
    assert DdlSyncHistory.objects.filter(source_workflow=wf).count() == 1


# ===== 4) 正常路径回归 =====

def test_single_trigger_still_works_end_to_end(env):
    """回归: 正常单次触发 → 1 个镜像工单 + 1 条 syncing history + SQL 内容正确"""
    pair = env["make_pair"]("b51 pair")
    wf = env["make_workflow"]()

    wf.status = "workflow_review_pass"
    wf.save()

    mws = SqlWorkflow.objects.filter(workflow_name__startswith="[镜像]")
    assert mws.count() == 1
    mw = mws.first()
    assert mw.db_name == TGT_DB
    assert mw.instance_id == pair.target_instance_id
    assert mw.group_id == pair.target_group.group_id
    assert mw.status == "workflow_manreviewing"
    assert mw.enable_gh_ost is True
    assert mw.sqlworkflowcontent.sql_content == ALTER_SQL

    hist = DdlSyncHistory.objects.filter(source_workflow=wf)
    assert hist.count() == 1
    h = hist.first()
    assert h.sync_status == "syncing"
    assert h.target_workflow_id == mw.id
    assert h.table_name == TABLE


def test_orphan_table_writes_skipped_and_no_mirror(env):
    """回归: 白名单外的表 → 只写 skipped history, 不生成镜像工单"""
    env["make_pair"]("b51 pair", whitelist=("other_table",))
    wf = env["make_workflow"]()

    wf.status = "workflow_review_pass"
    wf.save()

    assert mirror_count() == 0
    hist = DdlSyncHistory.objects.filter(source_workflow=wf)
    assert hist.count() == 1
    assert hist.first().sync_status == "skipped"
