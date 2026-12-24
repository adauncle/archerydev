# -*- coding: utf-8 -*-
"""慢查日志分析（Phase 3 —— 批量分析 + 进度页 + TOP N）单元测试。

## CUSTOM-MODIFIED: 2026-12-23 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-23_slowquery-phase3-batch-topn-progress.md

覆盖：

* 取数：排序键**白名单**（防注入）+ 批量聚合 SQL 形状（``GROUP BY checksum``）
* 分片：切片 / 配额 / **任务级 timeout 必须显式传**（否则用集群默认 60s ⇒ worker 被强杀）
* 状态派生：批次终态 success / partial / failed / running（**不落库**）
* 卡死兜底：心跳过期 ⇒ failed，且**幂等**
* worker 纪律：**不 raise**（一条失败不影响其余）+ 逐条落库
* 端点：批量触发 / TOP N / 批次进度 / 批次列表 / 批次详情 / 单条重试
"""

import datetime
import json

import pytest

from sql.extensions.slowquery_analyzer.models import (
    SlowQueryAnalysisBatch,
    SlowQueryAnalysisItem,
)
from sql.extensions.slowquery_analyzer.services import batch as batch_service
from sql.extensions.slowquery_analyzer.services import collector, shard


# ---------------------------------------------------------------- 取数：白名单与 SQL 形状

def test_normalize_sort_key_whitelist():
    """排序键**不在白名单** ⇒ 一律按默认键（执行总次数倒序）"""
    assert collector.normalize_sort_key("MySQLTotalExecutionCounts") == (
        "MySQLTotalExecutionCounts",
        "desc",
    )
    assert collector.normalize_sort_key("Rows_examined_sum") == (
        collector.DEFAULT_SORT_KEY,
        "desc",
    )
    assert collector.normalize_sort_key("__import__('os')") == (
        collector.DEFAULT_SORT_KEY,
        "desc",
    )
    assert collector.normalize_sort_key("", "asc") == (collector.DEFAULT_SORT_KEY, "asc")
    assert collector.normalize_sort_key("DBName", "ASC") == ("DBName", "asc")


def test_batch_aggregate_sql_groups_by_checksum():
    """批量聚合必须是 ``GROUP BY checksum``（一次查一批，不是逐条查）"""
    sql, params = collector.build_batch_aggregate_sql(
        "127.0.0.1:3306",
        datetime.datetime(2026, 12, 1),
        datetime.datetime(2026, 12, 2),
        db_name="appdb",
        checksums=["a", "b"],
    )
    assert "GROUP BY checksum" in sql
    assert "hostname_max = %s" in sql
    assert "ts_min BETWEEN %s AND %s" in sql
    assert "db_max = %s" in sql
    assert "checksum IN (%s,%s)" in sql
    assert params[0] == "127.0.0.1:3306"
    assert params[3] == "appdb"
    assert params[4:] == ["a", "b"]
    # 批量聚合也要带 row_cnt（与单条 collect_single 的 history_rows 同口径）
    assert "COUNT(*) AS row_cnt" in sql


def test_sort_terms_breaks_ties_by_checksum():
    """★ 并列打破：排序项必须是「主键 + checksum 升序」

    只按主键排 ⇒ 并列组里"谁进前 N"取决于 DB 执行计划 ⇒ TOP N 不可复现。
    """
    assert collector.sort_terms("MySQLTotalExecutionCounts", "desc") == [
        "-MySQLTotalExecutionCounts",
        "checksum",
    ]
    assert collector.sort_terms("QueryTimeAvg", "asc") == ["QueryTimeAvg", "checksum"]
    # 白名单外的键回落默认键（倒序），但次级键恒为 checksum
    assert collector.sort_terms("__import__('os')", "desc") == [
        "-MySQLTotalExecutionCounts",
        "checksum",
    ]


@pytest.mark.django_db
def test_collect_batch_preserves_input_order(monkeypatch):
    """★ 批量取数必须**按入参 checksums 的顺序**返回（否则 TOP N 排名丢失）

    实测：``GROUP BY checksum`` 让 DB 按 checksum 字典序返回，
    与 TOP N 的排名顺序完全不同 ⇒ 直接返回会"集合对、顺序全错"。
    """

    class _FakeCursor:
        """模拟 DB：故意按 checksum 字典序返回（与入参顺序相反）

        列名从真实 SQL 里解析出来（而不是写死），避免 SQL 变了测试还"假绿"。
        """

        def __init__(self):
            self.names = []
            self.rows = []

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params):
            select_part = sql.split("SELECT ", 1)[1].split(" FROM ", 1)[0]
            self.names = []
            for part in select_part.split(", "):
                if " AS " in part:
                    self.names.append(part.rsplit(" AS ", 1)[1].strip().strip("`"))
                else:
                    self.names.append(part.strip())
            # DB 按 checksum 字典序返回（c2 在 c1 前面）
            for ck, row_cnt, ts_cnt in (("c2", 5, 5.0), ("c1", 3, 3.0)):
                row = []
                for name in self.names:
                    if name == "checksum":
                        row.append(ck)
                    elif name == "db_max":
                        row.append("appdb")
                    elif name == "row_cnt":
                        row.append(row_cnt)
                    elif name == "ts_cnt":
                        row.append(ts_cnt)
                    else:
                        row.append(0.0)
                self.rows.append(tuple(row))

        def fetchall(self):
            return self.rows

        @property
        def description(self):
            return [(n,) for n in self.names]

    class _FakeConn:
        def cursor(self):
            return _FakeCursor()

    class _FakeSlow:
        def __init__(self, checksum):
            self.checksum = checksum
            self.fingerprint = "select %s" % checksum
            self.sample = "select %s" % checksum

    class _FakeManager:
        def filter(self, checksum__in=None):
            return [_FakeSlow(c) for c in (checksum__in or [])]

    class _FakeSlowQuery:
        objects = _FakeManager()

    class _FakeInstance:
        host = "127.0.0.1"
        port = 3306

    monkeypatch.setattr(collector, "connection", _FakeConn())
    monkeypatch.setattr(collector, "SlowQuery", _FakeSlowQuery)

    out = collector.collect_batch(
        _FakeInstance(),
        ["c1", "c2"],
        datetime.datetime(2026, 12, 1),
        datetime.datetime(2026, 12, 2),
    )
    assert [r["checksum"] for r in out] == ["c1", "c2"]
    assert out[0]["metrics"]["ts_cnt"] == 3.0
    assert out[0]["history_rows"] == 3
    assert out[1]["history_rows"] == 5


# ---------------------------------------------------------------- 分片

def test_plan_shards():
    """切片：10 条/片 ⇒ 23 条 = 3 片"""
    class _Item:
        def __init__(self, i):
            self.id = i

    shards = batch_service.plan_shards([_Item(i) for i in range(23)], size=10)
    assert [len(s) for s in shards] == [10, 10, 3]
    assert shards[0][0] == 0 and shards[-1][-1] == 22


def test_check_item_limit():
    """单批次条数上限（勾选与 TOP N 两条入口都受此限）"""
    batch_service.check_item_limit(100)  # 不抛
    with pytest.raises(batch_service.BatchLimitError):
        batch_service.check_item_limit(101)


@pytest.mark.django_db
def test_enqueue_shards_always_passes_explicit_timeout(monkeypatch):
    """★ 任务级 timeout 必须显式传 —— 否则 django-q2 用集群默认 60s ⇒ worker 被强杀、整片丢失"""
    calls = []

    def fake_async_task(func, *args, **kwargs):
        calls.append((func, args, kwargs))

    monkeypatch.setattr(batch_service, "async_task", fake_async_task)

    batch = SlowQueryAnalysisBatch.objects.create(
        instance_name="dev_ins", db_name="appdb", engine_level="online", trigger_type="batch"
    )
    items = [
        SlowQueryAnalysisItem.objects.create(
            batch=batch, checksum="c%s" % i, instance_name="dev_ins", status="pending"
        )
        for i in range(3)
    ]
    count = batch_service.enqueue_shards(batch, items=items, size=2)
    assert count == 2
    assert len(calls) == 2
    for func, args, kwargs in calls:
        assert func == batch_service.SHARD_TASK_PATH
        assert kwargs.get("timeout") == batch_service.shard_timeout()
        assert kwargs.get("timeout") != 60 or batch_service.shard_timeout() == 60
        assert kwargs.get("ack_failure") is True
        assert kwargs.get("group") == "slowquery-analysis-%s" % batch.id
        # 参数必须可 JSON 序列化（int / int / list[int]）
        assert isinstance(args[0], int) and isinstance(args[1], int)
        assert isinstance(args[2], list)


# ---------------------------------------------------------------- 状态派生与卡死兜底

@pytest.mark.django_db
def test_batch_status_derived():
    """批次终态是**派生**的：全部成功 / 有成功有失败 / 全失败 / 有未完成"""
    batch = SlowQueryAnalysisBatch.objects.create(
        instance_name="dev_ins", db_name="appdb", engine_level="online", trigger_type="batch"
    )
    for i in range(3):
        SlowQueryAnalysisItem.objects.create(
            batch=batch, checksum="c%s" % i, instance_name="dev_ins", status="pending"
        )
    assert batch.derive_status() == "running"

    batch.items.filter(checksum="c0").update(status="success")
    assert batch.derive_status() == "running"  # 还有 pending

    batch.items.filter(checksum="c1").update(status="success")
    batch.items.filter(checksum="c2").update(status="success")
    assert batch.derive_status() == "success"

    batch.items.filter(checksum="c2").update(status="failed")
    assert batch.derive_status() == "partial"

    # **全部**失败才是 failed（partial = 有成功也有失败）
    batch.items.filter(checksum="c0").update(status="failed")
    assert batch.derive_status() == "partial"  # c1 还是成功
    batch.items.filter(checksum="c1").update(status="failed")
    assert batch.derive_status() == "failed"


@pytest.mark.django_db
def test_mark_stale_items_is_idempotent():
    """卡死兜底：running + 心跳过期 ⇒ failed；**幂等**（读时修）"""
    batch = SlowQueryAnalysisBatch.objects.create(
        instance_name="dev_ins", db_name="appdb", engine_level="online", trigger_type="batch"
    )
    stale = SlowQueryAnalysisItem.objects.create(
        batch=batch,
        checksum="stale",
        instance_name="dev_ins",
        status="running",
        heartbeat_at=datetime.datetime.now() - datetime.timedelta(seconds=3600),
    )
    fresh = SlowQueryAnalysisItem.objects.create(
        batch=batch,
        checksum="fresh",
        instance_name="dev_ins",
        status="running",
        heartbeat_at=datetime.datetime.now(),
    )
    assert batch_service.mark_stale_items(batch, seconds=600) == 1
    stale.refresh_from_db()
    fresh.refresh_from_db()
    assert stale.status == "failed"
    assert "可重试" in stale.error_message
    assert fresh.status == "running"
    # 幂等：再跑一次不再改
    assert batch_service.mark_stale_items(batch, seconds=600) == 0


@pytest.mark.django_db
def test_check_instance_busy():
    """同实例并发批次上限 = 1"""
    batch = SlowQueryAnalysisBatch.objects.create(
        instance_name="dev_ins", db_name="appdb", engine_level="online", trigger_type="batch"
    )
    SlowQueryAnalysisItem.objects.create(
        batch=batch, checksum="c1", instance_name="dev_ins", status="pending"
    )
    with pytest.raises(batch_service.BatchLimitError):
        batch_service.check_instance_busy("dev_ins")

    batch.items.update(status="success")
    batch_service.check_item_limit(1)  # 不抛
    batch_service.check_instance_busy("dev_ins")  # 不抛


# ---------------------------------------------------------------- worker 纪律

@pytest.mark.django_db
def test_run_shard_does_not_raise_and_continues(monkeypatch):
    """★ worker **不 raise**：一条失败写 failed，其余照常成功（纪律 1 + 纪律 2）"""
    batch = SlowQueryAnalysisBatch.objects.create(
        instance_name="dev_ins",
        db_name="appdb",
        engine_level="static",
        trigger_type="batch",
    )
    ids = []
    for i in range(3):
        item = SlowQueryAnalysisItem.objects.create(
            batch=batch,
            checksum="c%s" % i,
            instance_name="dev_ins",
            status="pending",
            sql_sample="select 1",
            metrics={"ts_cnt": 1},
        )
        ids.append(item.id)

    def fake_analyze(data, **kwargs):
        if data["sample"] == "boom":
            raise RuntimeError("模拟异常")
        return {
            "suggestions": [],
            "report_md": "# 报告",
            "analysis_scope": "static_only",
            "engine_used": "static",
            "level": "P1",
            "duration_ms": 5,
            "online_status": "not_run",
            "online_message": "",
            "explain": None,
        }

    monkeypatch.setattr(shard.engine, "analyze", fake_analyze)
    SlowQueryAnalysisItem.objects.filter(id=ids[1]).update(sql_sample="boom")

    # 不抛
    shard.run_shard(batch.id, 0, ids)

    ok = SlowQueryAnalysisItem.objects.get(id=ids[0])
    bad = SlowQueryAnalysisItem.objects.get(id=ids[1])
    after = SlowQueryAnalysisItem.objects.get(id=ids[2])
    assert ok.status == "success"
    assert bad.status == "failed"
    assert "模拟异常" in bad.error_message
    assert after.status == "success"
    # 逐条落库（纪律 2）：失败的条目也有心跳
    assert bad.heartbeat_at is not None


# ---------------------------------------------------------------- 批次结束时间（2026-12-24 prod 真跑发现）


def _fake_analyze(data, **kwargs):
    return {
        "suggestions": [],
        "report_md": "# 报告",
        "analysis_scope": "static_only",
        "engine_used": "static",
        "level": "P1",
        "duration_ms": 5,
        "online_status": "not_run",
        "online_message": "",
        "explain": None,
    }


@pytest.mark.django_db
def test_run_shard_writes_batch_finish_time_when_batch_terminated(monkeypatch):
    """★ 批量链路的 ``finish_time`` 必须被写（原来只有单条入口写 ⇒ 批量恒为空）"""
    batch = SlowQueryAnalysisBatch.objects.create(
        instance_name="dev_ins",
        db_name="appdb",
        engine_level="static",
        trigger_type="batch",
    )
    item = SlowQueryAnalysisItem.objects.create(
        batch=batch,
        checksum="c0",
        instance_name="dev_ins",
        status="pending",
        sql_sample="select 1",
        metrics={"ts_cnt": 1},
    )
    monkeypatch.setattr(shard.engine, "analyze", _fake_analyze)

    assert batch.finish_time is None
    shard.run_shard(batch.id, 0, [item.id])

    batch.refresh_from_db()
    assert batch.finish_time is not None
    # 终态仍由条目派生（不写 status）
    assert batch.derive_status() == "success"


@pytest.mark.django_db
def test_run_shard_finish_time_is_idempotent(monkeypatch):
    """已有 finish_time **不覆盖**（多片并发时先到先写）"""
    fixed = datetime.datetime(2026, 12, 24, 9, 0, 0)
    batch = SlowQueryAnalysisBatch.objects.create(
        instance_name="dev_ins",
        db_name="appdb",
        engine_level="static",
        trigger_type="batch",
        finish_time=fixed,
    )
    item = SlowQueryAnalysisItem.objects.create(
        batch=batch,
        checksum="c0",
        instance_name="dev_ins",
        status="pending",
        sql_sample="select 1",
        metrics={"ts_cnt": 1},
    )
    monkeypatch.setattr(shard.engine, "analyze", _fake_analyze)

    shard.run_shard(batch.id, 0, [item.id])

    batch.refresh_from_db()
    assert batch.finish_time == fixed


@pytest.mark.django_db
def test_run_shard_does_not_write_finish_time_while_items_pending(monkeypatch):
    """还有条目没跑完 ⇒ **不是终态** ⇒ 不写 finish_time"""
    batch = SlowQueryAnalysisBatch.objects.create(
        instance_name="dev_ins",
        db_name="appdb",
        engine_level="static",
        trigger_type="batch",
    )
    done = SlowQueryAnalysisItem.objects.create(
        batch=batch,
        checksum="c0",
        instance_name="dev_ins",
        status="pending",
        sql_sample="select 1",
        metrics={"ts_cnt": 1},
    )
    pending = SlowQueryAnalysisItem.objects.create(
        batch=batch,
        checksum="c1",
        instance_name="dev_ins",
        status="pending",
        sql_sample="select 2",
        metrics={"ts_cnt": 1},
    )
    monkeypatch.setattr(shard.engine, "analyze", _fake_analyze)

    # 只处理第 1 条，第 2 条还 pending
    shard.run_shard(batch.id, 0, [done.id])

    batch.refresh_from_db()
    assert batch.finish_time is None
    assert SlowQueryAnalysisItem.objects.get(id=pending.id).status == "pending"


@pytest.mark.django_db
def test_mark_batch_finished_survives_save_error(monkeypatch):
    """写 finish_time 失败**不能影响条目结果**（worker 纪律 1：不 raise）"""

    class _Boom(Exception):
        pass

    batch = SlowQueryAnalysisBatch.objects.create(
        instance_name="dev_ins",
        db_name="appdb",
        engine_level="static",
        trigger_type="batch",
    )
    item = SlowQueryAnalysisItem.objects.create(
        batch=batch,
        checksum="c0",
        instance_name="dev_ins",
        status="pending",
        sql_sample="select 1",
        metrics={"ts_cnt": 1},
    )
    monkeypatch.setattr(shard.engine, "analyze", _fake_analyze)

    def boom(*args, **kwargs):
        raise _Boom("模拟写库失败")

    monkeypatch.setattr(
        SlowQueryAnalysisBatch.objects.__class__, "save", boom, raising=False
    )
    # 不抛
    shard.run_shard(batch.id, 0, [item.id])

    assert SlowQueryAnalysisItem.objects.get(id=item.id).status == "success"


# ---------------------------------------------------------------- 端点


@pytest.mark.django_db
def test_start_batch_endpoint_creates_items(client, super_user, db_instance, monkeypatch):
    """批量触发：建批次 + 建条目 + 入队"""
    from sql.extensions.slowquery_analyzer import views as sq_views

    client.force_login(super_user)
    monkeypatch.setattr(sq_views.collector, "collect_batch", lambda *a, **k: [
        {
            "checksum": "ck1",
            "fingerprint": "select 1",
            "sample": "select 1",
            "db_name": "appdb",
            "start_time": datetime.datetime(2026, 12, 1),
            "end_time": datetime.datetime(2026, 12, 2),
            "metrics": {"ts_cnt": 1},
        }
    ])
    tasks = []
    monkeypatch.setattr(
        sq_views.batch_service, "async_task",
        lambda func, *args, **kwargs: tasks.append((func, args, kwargs)),
    )

    resp = client.post(
        "/slowquery/analysis/start/",
        {
            "instance_name": db_instance.instance_name,
            "SQLIds": "ck1",
            "engine_level": "static",
            "StartTime": "2026-12-01",
            "EndTime": "2026-12-01",
        },
        HTTP_HOST="127.0.0.1",
    )
    body = json.loads(resp.content.decode())
    assert body["status"] == 0, body
    batch = SlowQueryAnalysisBatch.objects.get(id=body["data"]["batch_id"])
    assert batch.trigger_type == "batch"
    assert batch.items.count() == 1
    assert tasks and tasks[0][0] == batch_service.SHARD_TASK_PATH


@pytest.mark.django_db
def test_start_topn_rejects_over_limit(client, super_user, db_instance):
    """TOP N 的 N 不能超过单批次上限"""
    client.force_login(super_user)
    resp = client.post(
        "/slowquery/analysis/start_topn/",
        {
            "instance_name": db_instance.instance_name,
            "N": "500",
            "engine_level": "static",
            "StartTime": "2026-12-01",
            "EndTime": "2026-12-01",
        },
        HTTP_HOST="127.0.0.1",
    )
    body = json.loads(resp.content.decode())
    assert body["status"] == 1
    assert "100" in body["msg"]


@pytest.mark.django_db
def test_batch_status_endpoint_returns_progress(client, super_user):
    """进度端点：批次汇总 + 条目状态"""
    client.force_login(super_user)
    batch = SlowQueryAnalysisBatch.objects.create(
        instance_name="dev_ins", db_name="appdb", engine_level="online", trigger_type="batch"
    )
    SlowQueryAnalysisItem.objects.create(
        batch=batch, checksum="c1", instance_name="dev_ins", status="success", level="P0"
    )
    resp = client.get(
        "/slowquery/analysis/batch_status/%s/" % batch.id, HTTP_HOST="127.0.0.1"
    )
    body = json.loads(resp.content.decode())
    assert body["status"] == 0, body
    data = body["data"]
    assert data["total"] == 1
    assert data["success"] == 1
    assert data["percent"] == 100
    assert data["status"] == "success"
    assert data["items"][0]["checksum"] == "c1"


@pytest.mark.django_db
def test_retry_endpoint_resets_item(client, super_user, monkeypatch):
    """单条重试：状态回 pending + 重新入队"""
    from sql.extensions.slowquery_analyzer import views as sq_views

    client.force_login(super_user)
    batch = SlowQueryAnalysisBatch.objects.create(
        instance_name="dev_ins", db_name="appdb", engine_level="online", trigger_type="batch"
    )
    item = SlowQueryAnalysisItem.objects.create(
        batch=batch,
        checksum="c1",
        instance_name="dev_ins",
        status="failed",
        error_message="分析失败：xxx",
    )
    tasks = []
    monkeypatch.setattr(
        sq_views.batch_service, "async_task",
        lambda func, *args, **kwargs: tasks.append((func, args, kwargs)),
    )
    resp = client.post("/slowquery/analysis/retry/%s/" % item.id, HTTP_HOST="127.0.0.1")
    body = json.loads(resp.content.decode())
    assert body["status"] == 0, body
    item.refresh_from_db()
    assert item.status == "pending"
    assert item.error_message == ""
    assert tasks and tasks[0][1][2] == [item.id]


@pytest.mark.django_db
def test_batches_endpoint_lists(client, super_user):
    """批次列表端点"""
    client.force_login(super_user)
    SlowQueryAnalysisBatch.objects.create(
        instance_name="dev_ins", db_name="appdb", engine_level="online", trigger_type="batch"
    )
    resp = client.get("/slowquery/analysis/batches/", HTTP_HOST="127.0.0.1")
    body = json.loads(resp.content.decode())
    assert body["status"] == 0, body
    assert body["data"]["total"] >= 1
    assert body["data"]["rows"][0]["instance_name"] == "dev_ins"


@pytest.mark.django_db
def test_batches_endpoint_reads_pagination_from_post(client, super_user):
    """★ 批次列表的分页参数必须**POST / GET 都认**

    bootstrap-table 的 ``method:'post'`` 会把 queryParams 的参数放进 **POST body**，
    只读 ``request.GET`` 的话永远拿不到 page/size ⇒ 永远返回第 1 页。
    """
    client.force_login(super_user)
    for i in range(5):
        SlowQueryAnalysisBatch.objects.create(
            instance_name="dev_ins",
            db_name="appdb",
            engine_level="online",
            trigger_type="batch",
        )

    resp = client.post(
        "/slowquery/analysis/batches/",
        {"page": "2", "size": "2"},
        HTTP_HOST="127.0.0.1",
    )
    body = json.loads(resp.content.decode())
    assert body["status"] == 0, body
    data = body["data"]
    assert data["total"] == 5
    assert data["page"] == 2
    assert data["size"] == 2
    assert len(data["rows"]) == 2


@pytest.mark.django_db
def test_batches_endpoint_filters_instance_name_from_post(client, super_user):
    """实例过滤同样要认 POST 参数（否则过滤永远不生效）"""
    client.force_login(super_user)
    SlowQueryAnalysisBatch.objects.create(
        instance_name="ins_a", db_name="appdb", engine_level="online", trigger_type="batch"
    )
    SlowQueryAnalysisBatch.objects.create(
        instance_name="ins_b", db_name="appdb", engine_level="online", trigger_type="batch"
    )
    resp = client.post(
        "/slowquery/analysis/batches/",
        {"instance_name": "ins_a"},
        HTTP_HOST="127.0.0.1",
    )
    body = json.loads(resp.content.decode())
    rows = body["data"]["rows"]
    assert body["data"]["total"] == 1
    assert rows[0]["instance_name"] == "ins_a"


@pytest.mark.django_db
def test_start_batch_accepts_bracket_array_param(client, super_user, db_instance, monkeypatch):
    """★ 批量触发必须认 ``SQLIds[]``（jQuery 数组的默认序列化形态）

    jQuery 的 ``$.ajax`` 在 ``data`` 里放数组时，默认序列化成
    ``SQLIds[]=a&SQLIds[]=b``（**键名带方括号**）
    ⇒ 只认 ``SQLIds`` 的话，浏览器点「一键分析」会被后端判成"没勾选"。

    （单元测试里曾经直接 POST ``SQLIds=ck1`` 单值，所以一直没暴露这个坑。）
    """
    from sql.extensions.slowquery_analyzer import views as sq_views

    client.force_login(super_user)
    monkeypatch.setattr(sq_views.collector, "collect_batch", lambda *a, **k: [
        {
            "checksum": ck,
            "fingerprint": "select 1",
            "sample": "select 1",
            "db_name": "appdb",
            "start_time": datetime.datetime(2026, 12, 1),
            "end_time": datetime.datetime(2026, 12, 2),
            "metrics": {"ts_cnt": 1},
        }
        for ck in ("ck1", "ck2")
    ])
    tasks = []
    monkeypatch.setattr(
        sq_views.batch_service, "async_task",
        lambda func, *args, **kwargs: tasks.append((func, args, kwargs)),
    )

    resp = client.post(
        "/slowquery/analysis/start/",
        {
            "instance_name": db_instance.instance_name,
            "SQLIds[]": ["ck1", "ck2"],
            "engine_level": "static",
            "StartTime": "2026-12-01",
            "EndTime": "2026-12-01",
        },
        HTTP_HOST="127.0.0.1",
    )
    body = json.loads(resp.content.decode())
    assert body["status"] == 0, body
    batch = SlowQueryAnalysisBatch.objects.get(id=body["data"]["batch_id"])
    assert batch.items.count() == 2


@pytest.mark.django_db
def test_parse_checksums_accepts_all_three_shapes(client, super_user):
    """checksum 列表的三种形态都要认：逗号串 / 单值 / 方括号数组"""
    from sql.extensions.slowquery_analyzer.views import _parse_checksums

    def _post(data):
        req = client.post("/slowquery/analysis/batches/", data, HTTP_HOST="127.0.0.1").wsgi_request
        return _parse_checksums(req)

    assert _post({"SQLIds": "a,b,c"}) == ["a", "b", "c"]
    assert _post({"SQLIds": "a"}) == ["a"]
    assert _post({"SQLId": "x,y"}) == ["x", "y"]
    assert _post({"SQLIds[]": ["m", "n"]}) == ["m", "n"]
    assert _post({}) == []


@pytest.mark.django_db
def test_progress_page_renders(client, super_user):
    """进度页能渲染"""
    client.force_login(super_user)
    batch = SlowQueryAnalysisBatch.objects.create(
        instance_name="dev_ins", db_name="appdb", engine_level="online", trigger_type="batch"
    )
    resp = client.get("/slowquery/analysis/progress/%s/" % batch.id, HTTP_HOST="127.0.0.1")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "慢查分析" in html
    assert str(batch.id) in html
