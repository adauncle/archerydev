# -*- coding: utf-8 -*-
"""上线批次 Phase 0 —— 数据模型与不变式单测。

## CUSTOM-MODIFIED: 2026-12-25 新增 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §3 / §3.5
## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md §2
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase0.md

覆盖：

* 三张表可建可查（批次 / 成员 / 留痕）；
* 批次状态**实时派生**：pending / executing / exception / finished / aborted；
* 进度（已完成 / 总数）与「下一个该执行」（跳过已完成与插队豁免）；
* 不变式 1：一个工单最多属于一个批次（DB 级唯一约束）；
* 不变式 3：已 executing / finish / exception 的成员顺序锁定；
* 不变式 4：``bypass=True`` 必须填原因；
* 不变式 5：前置成员只看同批次内 ``seq`` 更小的；
* ``seq`` **不加**唯一约束（整段重排的前提，见设计稿 §5.2）；
* 卡点全局开关落地（``CUSTOM_RELEASE_BATCH_GATE_ENABLED`` 默认 on）。
"""

import pytest
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, models, transaction

from sql.extensions.release_batch.models import (
    ReleaseBatch,
    ReleaseBatchItem,
    ReleaseBatchLog,
)
from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------- 夹具


@pytest.fixture
def env():
    """一套最小可用的对象图：实例 / 组 / 超管。"""
    inst = Instance.objects.create(
        instance_name="rb_test_mysql", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    grp = ResourceGroup.objects.create(group_name="rb_test_grp")
    su = Users.objects.create(username="rb_test_user", display="rb", is_superuser=True)
    return dict(inst=inst, grp=grp, su=su)


def _mk_wf(env, name, status="workflow_review_pass"):
    """造一个工单（带内容行）。"""
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=env["grp"].group_id, group_name=env["grp"].group_name,
        engineer=env["su"].username, engineer_display="rb",
        audit_auth_groups="", status=status,
        syntax_type=2, is_backup=0,
        instance=env["inst"], db_name="rb_test_db",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content="alter table t add index idx_a (a);", review_content="[]"
    )
    return wf


def _mk_batch(env, name="rb 上线批次", **kw):
    base = dict(
        name=name,
        demand_url="http://demand/1",
        group_id=env["grp"].group_id,
        created_by=env["su"].username,
        created_by_display=env["su"].display,
    )
    base.update(kw)
    return ReleaseBatch.objects.create(**base)


def _mk_item(batch, wf, seq, **kw):
    base = dict(batch=batch, workflow=wf, seq=seq)
    base.update(kw)
    return ReleaseBatchItem.objects.create(**base)


# ---------------------------------------------------------------- 基本读写


def test_tables_created(env):
    """三张表可建可查。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf_1")
    item = _mk_item(batch, wf, 1)
    log = ReleaseBatchLog.objects.create(
        batch=batch, operation_type="create", operation_info="新建批次",
        operator=env["su"].username, operator_display=env["su"].display,
    )
    assert ReleaseBatch.objects.filter(pk=batch.pk).exists()
    assert ReleaseBatchItem.objects.filter(pk=item.pk).exists()
    assert ReleaseBatchLog.objects.filter(pk=log.pk).exists()
    assert ReleaseBatch._meta.db_table == "release_batch"
    assert ReleaseBatchItem._meta.db_table == "release_batch_item"
    assert ReleaseBatchLog._meta.db_table == "release_batch_log"


def test_batch_has_no_status_column():
    """状态只存一处：批次表**不设** status 列（设计稿 §3.4）。"""
    field_names = {f.name for f in ReleaseBatch._meta.get_fields()}
    assert "status" not in field_names
    # aborted 用人工标志位表达
    assert "is_aborted" in field_names


# ---------------------------------------------------------------- 派生状态


def test_derive_status_pending(env):
    """没有任何成员进入 executing / queuing ⇒ pending。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1", status="workflow_review_pass"), 1)
    assert batch.derive_status() == "pending"
    assert batch.progress() == (0, 1)


def test_derive_status_executing(env):
    """存在 executing / queuing 成员 ⇒ executing。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1", status="workflow_executing"), 1)
    _mk_item(batch, _mk_wf(env, "wf_2", status="workflow_review_pass"), 2)
    assert batch.derive_status() == "executing"
    assert batch.progress() == (0, 2)


def test_derive_status_exception(env):
    """存在 exception / abort 成员 ⇒ exception。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1", status="workflow_exception"), 1)
    assert batch.derive_status() == "exception"


def test_derive_status_finished(env):
    """全部成员 workflow_finish ⇒ finished。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1", status="workflow_finish"), 1)
    _mk_item(batch, _mk_wf(env, "wf_2", status="workflow_finish"), 2)
    assert batch.derive_status() == "finished"
    assert batch.progress() == (2, 2)


def test_derive_status_aborted(env):
    """人工中止优先于一切派生状态。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1", status="workflow_finish"), 1)
    batch.is_aborted = True
    batch.abort_reason = "上线取消"
    batch.save(update_fields=["is_aborted", "abort_reason"])
    assert batch.derive_status() == "aborted"


def test_next_item_skips_finished_and_bypass(env):
    """「下一个该执行」= 第一个未完成且未插队豁免的成员。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1", status="workflow_finish"), 1)
    _mk_item(batch, _mk_wf(env, "wf_2", status="workflow_review_pass"), 2, bypass=True,
             bypass_reason="紧急插队")
    _mk_item(batch, _mk_wf(env, "wf_3", status="workflow_review_pass"), 3)
    nxt = batch.next_item()
    assert nxt is not None
    assert nxt.workflow.workflow_name == "wf_3"
    assert nxt.seq == 3


def test_next_item_none_when_all_done(env):
    """全部完成 ⇒ 没有下一个。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1", status="workflow_finish"), 1)
    assert batch.next_item() is None


# ---------------------------------------------------------------- 不变式


def test_workflow_unique_across_batches(env):
    """不变式 1：一个工单最多属于一个批次（DB 级唯一约束）。"""
    batch_a = _mk_batch(env, name="批次 A")
    batch_b = _mk_batch(env, name="批次 B")
    wf = _mk_wf(env, "wf_1")
    _mk_item(batch_a, wf, 1)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            _mk_item(batch_b, wf, 1)


def test_is_locked(env):
    """不变式 3：已 executing / finish / exception 的成员顺序锁定。"""
    batch = _mk_batch(env)
    done = _mk_item(batch, _mk_wf(env, "wf_done", status="workflow_finish"), 1)
    running = _mk_item(batch, _mk_wf(env, "wf_run", status="workflow_executing"), 2)
    failed = _mk_item(batch, _mk_wf(env, "wf_fail", status="workflow_exception"), 3)
    fresh = _mk_item(batch, _mk_wf(env, "wf_new", status="workflow_review_pass"), 4)
    assert done.is_locked() is True
    assert running.is_locked() is True
    assert failed.is_locked() is True
    assert fresh.is_locked() is False


def test_bypass_requires_reason(env):
    """不变式 4：bypass=True 必须填原因；撤销插队不受限。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "wf_1")
    with pytest.raises(ValidationError):
        ReleaseBatchItem(batch=batch, workflow=wf, seq=1, bypass=True).save()
    # 填了原因即可
    item = ReleaseBatchItem(
        batch=batch, workflow=wf, seq=1, bypass=True, bypass_reason="紧急上线"
    )
    item.save()
    assert item.pk
    # 撤销插队（bypass=False）不需要原因
    item.bypass = False
    item.save()
    assert item.bypass is False


def test_predecessors_only_smaller_seq(env):
    """不变式 5：前置成员只看同批次内 seq 更小的。"""
    batch = _mk_batch(env)
    other = _mk_batch(env, name="另一个批次")
    i1 = _mk_item(batch, _mk_wf(env, "wf_1"), 1)
    i2 = _mk_item(batch, _mk_wf(env, "wf_2"), 2)
    i3 = _mk_item(batch, _mk_wf(env, "wf_3"), 3)
    _mk_item(other, _mk_wf(env, "wf_other"), 1)
    preds = list(i3.predecessors())
    assert [p.pk for p in preds] == [i1.pk, i2.pk]
    assert list(i1.predecessors()) == []


def test_seq_has_no_unique_constraint(env):
    """``seq`` 不加唯一约束 —— 整段重排（Phase 2）的前提（设计稿 §5.2）。"""
    batch = _mk_batch(env)
    _mk_item(batch, _mk_wf(env, "wf_1"), 2)
    _mk_item(batch, _mk_wf(env, "wf_2"), 2)  # 同批次相同 seq 允许存在
    assert batch.items.filter(seq=2).count() == 2


# ---------------------------------------------------------------- 开关 / 留痕


def test_gate_switch_registered_and_default_on():
    """卡点全局开关落地，默认 on（生产救火通道，设计稿 §4.4）。"""
    assert hasattr(settings, "CUSTOM_RELEASE_BATCH_GATE_ENABLED")
    assert isinstance(settings.CUSTOM_RELEASE_BATCH_GATE_ENABLED, bool)
    assert settings.CUSTOM_RELEASE_BATCH_GATE_ENABLED is True


def test_log_operation_types_cover_design(env):
    """留痕的操作类型覆盖设计稿 §3.2 列出的 8 种 + Phase 7 的「删除批次」。"""
    types = {c[0] for c in ReleaseBatchLog._meta.get_field("operation_type").choices}
    assert types == {
        "create", "add_item", "remove_item", "reorder",
        "bypass", "unbatch", "abort", "policy_change",
        # CUSTOM-MODIFIED: 2026-12-29 Phase 7 新增 @ mavis
        # 关联: docs/changelogs/2026-12-29_release-batch-delete.md
        "delete",
    }


def test_log_batch_is_nullable_and_has_name_snapshot(env):
    """★ 留痕要在「删除批次」之后活下来 ⇒ FK 改 SET_NULL + 批次名快照字段。

    关联: docs/changelogs/2026-12-29_release-batch-delete.md §2.3
    """
    field = ReleaseBatchLog._meta.get_field("batch")
    assert field.null is True
    assert field.remote_field.on_delete is models.SET_NULL
    assert ReleaseBatchLog._meta.get_field("batch_name").max_length == 100


def test_policy_choices(env):
    """卡点强度三档，默认 strict。"""
    batch = _mk_batch(env)
    assert batch.policy == "strict"
    policies = {c[0] for c in ReleaseBatch._meta.get_field("policy").choices}
    assert policies == {"strict", "permissive", "warn"}


def test_workflow_fk_has_no_db_constraint(env):
    """★ 指向工单的外键**不建数据库级约束**（MySQL 5.7 的 bigint→int 不兼容）。

    关联: docs/changelogs/2026-12-31_workflow-exec-order-phase4-mysql57-fk.md
    """
    field = ReleaseBatchItem._meta.get_field("workflow")
    assert field.db_constraint is False
    # ORM 关系本身必须还在（只是不要数据库级约束）
    assert field.remote_field is not None
    assert field.remote_field.model.__name__ == "SqlWorkflow"
    assert field.remote_field.on_delete is models.CASCADE
