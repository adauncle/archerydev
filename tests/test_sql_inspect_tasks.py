"""RaccoonX 巡检 Phase 1 · 异步链路单测。

## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.6

覆盖:
1. 触发失败 → task 变 failed + 错误原因可读 (不卡 running)
2. 触发成功 → raccoonx_task_id 落库 + 排下一次轮询
3. 轮询到终态 → 解析落库 (finding + 健康分)
4. ★ 轮询超上限 → failed (不永久卡 running)
5. ★ 任务已终态时再轮询 → 直接 return (幂等)
6. RaccoonX 返回失败态 → failed
"""
import pytest

from sql.extensions.sql_inspect import tasks as t
from sql.extensions.sql_inspect.models import InspectFinding, InspectTask
from sql.models import Instance, Users

pytestmark = pytest.mark.django_db


@pytest.fixture
def env(monkeypatch):
    inst = Instance.objects.create(
        instance_name="si_task_inst", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    su = Users.objects.create_superuser(
        username="si_task_admin", password="pwd", email="sit@test.local",
    )
    task = InspectTask.objects.create(
        instance=inst, db_name="d", status="queued", created_by=su,
        inspector_token="archery-%s" % "TBD",
    )
    task.inspector_token = "archery-%s" % task.id
    task.save(update_fields=["inspector_token"])

    # 挡掉真实 HTTP 与真实连接
    monkeypatch.setattr(t, "get_inspect_creds", lambda inst: {
        "host": "127.0.0.1", "port": 3306, "user": "u", "password": "p",
    })
    monkeypatch.setattr(t.time, "sleep", lambda s: None)
    return inst, su, task


def _patch_client(monkeypatch, trigger_resp=None, get_resp=None,
                  issues=None, report=None):
    class _FakeClient:
        def __init__(self, *a, **kw):
            pass

        def trigger_inspect(self, creds, inspector="", mode="async"):
            if trigger_resp is None:
                raise t.RaccoonXError("boom")
            return trigger_resp

        def get_task(self, rc_id):
            if get_resp is None:
                raise t.RaccoonXError("query boom")
            return get_resp

        def fetch_issues_by_token(self, token):
            return (issues or [], report)

    monkeypatch.setattr(t, "RaccoonXClient", _FakeClient)


# ===========================================================================
# 1) 触发失败
# ===========================================================================

def test_run_inspect_failure_marks_task_failed(env, monkeypatch):
    inst, su, task = env
    _patch_client(monkeypatch, trigger_resp=None)
    t.run_inspect(task.id)
    task.refresh_from_db()
    assert task.status == "failed", "触发失败必须变 failed, 不能卡 running"
    assert "触发巡检失败" in task.error_message
    assert task.finished_at is not None


def test_run_inspect_without_task_id_does_nothing(env, monkeypatch):
    _patch_client(monkeypatch, trigger_resp={"task_id": "x"})
    t.run_inspect(999999)  # 不该抛异常


def test_run_inspect_success_sets_running_and_schedules_poll(env, monkeypatch):
    inst, su, task = env
    _patch_client(monkeypatch, trigger_resp={"ok": True, "task_id": "rc-77"})
    scheduled = []
    monkeypatch.setattr(t, "schedule_poll", lambda tid, c=0: scheduled.append(tid))
    t.run_inspect(task.id)
    task.refresh_from_db()
    assert task.status == "running"
    assert task.raccoonx_task_id == "rc-77"
    assert scheduled == [task.id], "应排下一次轮询"


def test_run_inspect_missing_task_id_marks_failed(env, monkeypatch):
    inst, su, task = env
    _patch_client(monkeypatch, trigger_resp={"ok": True})  # 没 task_id
    t.run_inspect(task.id)
    task.refresh_from_db()
    assert task.status == "failed"
    assert "task_id" in task.error_message


def test_run_inspect_skips_terminal_task(env, monkeypatch):
    inst, su, task = env
    task.status = "success"
    task.save(update_fields=["status"])
    called = []
    monkeypatch.setattr(t, "RaccoonXClient",
                        lambda *a, **kw: called.append(1))
    t.run_inspect(task.id)
    assert called == [], "终态任务不该再触发"


# ===========================================================================
# 2) 轮询
# ===========================================================================

def test_poll_inspect_on_terminal_task_returns_immediately(env, monkeypatch):
    """★ 幂等: 已终态的任务再被轮询 → 直接 return, 不发 HTTP"""
    inst, su, task = env
    task.status = "success"
    task.save(update_fields=["status"])
    called = []
    monkeypatch.setattr(t, "RaccoonXClient",
                        lambda *a, **kw: called.append(1))
    t.poll_inspect(task.id, 0)
    assert called == [], "终态任务不该再查 RaccoonX"


def test_poll_inspect_timeout_marks_failed(env, monkeypatch):
    """★ 超上限 → failed, 不能永久卡 running"""
    inst, su, task = env
    task.raccoonx_task_id = "rc-1"
    task.status = "running"
    task.save(update_fields=["raccoonx_task_id", "status"])
    _patch_client(monkeypatch, get_resp=None)  # 查询一直失败
    monkeypatch.setattr(t.settings, "CUSTOM_SQL_INSPECT_MAX_POLL", 2)
    t.poll_inspect(task.id, 1)
    task.refresh_from_db()
    assert task.status == "failed"
    assert "超时" in task.error_message


def test_poll_inspect_failed_status_marks_failed(env, monkeypatch):
    inst, su, task = env
    task.raccoonx_task_id = "rc-1"
    task.status = "running"
    task.save(update_fields=["raccoonx_task_id", "status"])
    _patch_client(monkeypatch,
                  get_resp={"status": "failed", "error": "扫描失败"})
    t.poll_inspect(task.id, 0)
    task.refresh_from_db()
    assert task.status == "failed"
    assert "扫描失败" in task.error_message


def test_poll_inspect_success_finalizes(env, monkeypatch):
    """★ 终态 → 解析落库: finding + 健康分 + 计数"""
    inst, su, task = env
    task.raccoonx_task_id = "rc-1"
    task.status = "running"
    task.save(update_fields=["raccoonx_task_id", "status"])
    issues = [
        {"col1": "缺失索引", "col2": "高风险", "col3": "描述",
         "col4": "建议", "col5": "DBA", "fix_sql": "CREATE INDEX ..."},
        {"col1": "基线项", "col2": "LOW", "col3": "描述2"},
    ]
    report = {"name": "MySQL巡检报告_API-archery-1_20261029.docx"}
    _patch_client(monkeypatch,
                  get_resp={"status": "success", "result": {}},
                  issues=issues, report=report)
    # 自算索引建议会真连库 → 挡掉
    monkeypatch.setattr(t, "generate_index_advice", lambda task: (0, 0))
    t.poll_inspect(task.id, 0)
    task.refresh_from_db()
    assert task.status == "success", task.error_message
    assert task.findings.count() == 2
    assert task.risk_high == 1
    assert task.risk_low == 1
    assert task.health_score == 91, "1 高 + 1 低 → 100-(8+1)=91"
    assert task.report_url == report["name"]
    assert task.finished_at is not None
    assert task.duration_seconds is not None


def test_poll_inspect_still_running_reschedules(env, monkeypatch):
    inst, su, task = env
    task.raccoonx_task_id = "rc-1"
    task.status = "running"
    task.save(update_fields=["raccoonx_task_id", "status"])
    _patch_client(monkeypatch, get_resp={"status": "running"})
    scheduled = []
    monkeypatch.setattr(t, "schedule_poll",
                        lambda tid, c=0: scheduled.append((tid, c)))
    t.poll_inspect(task.id, 3)
    task.refresh_from_db()
    assert task.status == "running"
    assert scheduled == [(task.id, 4)]


def test_poll_inspect_missing_task_is_noop(env, monkeypatch):
    called = []
    monkeypatch.setattr(t, "RaccoonXClient", lambda *a, **kw: called.append(1))
    t.poll_inspect(999999, 0)
    assert called == []
