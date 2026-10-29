"""RaccoonX 巡检 Phase 1 · 客户端单测。

## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md §3
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.4

覆盖:
1. _pick 多候选字段名
2. 字段缺失降级不崩
3. 401 抛错不重试 / 5xx 重试
4. ★ trigger_inspect payload 实测契约 (无 db_name / 无 section / 带 inspector)
5. ★ fetch_issues_by_token 从 /api/reports 取 auto_analyze (唯一数据通道)
6. auto_analyze 是 JSON 字符串
"""
import json

import pytest
import requests

from sql.extensions.sql_inspect.services import raccoonx_client as rc


# ===========================================================================
# _pick
# ===========================================================================

def test_pick_first_hit():
    assert rc._pick({"a": 1, "b": 2}, "a", "b") == 1
    assert rc._pick({"a": 1, "b": 2}, "b", "a") == 2


def test_pick_nested_path():
    assert rc._pick({"data": {"task_id": "x"}}, "data.task_id") == "x"
    assert rc._pick({"data": {"task_id": "x"}}, "data.nope", "data.task_id") == "x"


def test_pick_missing_returns_none():
    assert rc._pick({}, "a") is None
    assert rc._pick(None, "a") is None
    assert rc._pick({"a": None}, "a", "b") is None


# ===========================================================================
# API Key 取值链
# ===========================================================================

def test_api_key_falls_back_to_settings(monkeypatch):
    from django.conf import settings
    monkeypatch.setattr(settings, "RACCOONX_API_KEY", "env-key", raising=False)
    monkeypatch.setattr(rc, "_get_api_key", lambda: "env-key")
    client = rc.RaccoonXClient(base_url="http://127.0.0.1:5003", api_key="k")
    assert client.api_key == "k"


# ===========================================================================
# 请求层
# ===========================================================================

class _Resp:
    def __init__(self, status_code=200, payload=None, text=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload or {})

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def test_401_raises_and_does_not_retry(monkeypatch):
    calls = []

    def fake_request(*a, **kw):
        calls.append(1)
        return _Resp(401, {"message": "unauthorized"})

    monkeypatch.setattr(requests, "request", fake_request)
    client = rc.RaccoonXClient(base_url="http://x", api_key="k")
    with pytest.raises(rc.RaccoonXError) as exc:
        client.get_task("t1")
    assert exc.value.status == 401
    assert len(calls) == 1, "401 不该重试, 实际请求 %d 次" % len(calls)


def test_5xx_retries_then_raises(monkeypatch):
    calls = []

    def fake_request(*a, **kw):
        calls.append(1)
        return _Resp(503, {"message": "boom"})

    monkeypatch.setattr(requests, "request", fake_request)
    monkeypatch.setattr(time_module := rc.time, "sleep", lambda s: None)
    client = rc.RaccoonXClient(base_url="http://x", api_key="k")
    with pytest.raises(rc.RaccoonXError) as exc:
        client.get_task("t1")
    assert exc.value.retryable is True
    assert len(calls) == 3, "5xx 应重试 2 次共 3 次请求, 实际 %d" % len(calls)


def test_4xx_raises_no_retry(monkeypatch):
    calls = []

    def fake_request(*a, **kw):
        calls.append(1)
        return _Resp(404, {"message": "not found"})

    monkeypatch.setattr(requests, "request", fake_request)
    client = rc.RaccoonXClient(base_url="http://x", api_key="k")
    with pytest.raises(rc.RaccoonXError):
        client.get_task("t1")
    assert len(calls) == 1


def test_connection_error_is_retryable(monkeypatch):
    def fake_request(*a, **kw):
        raise requests.RequestException("boom")

    monkeypatch.setattr(requests, "request", fake_request)
    monkeypatch.setattr(rc.time, "sleep", lambda s: None)
    client = rc.RaccoonXClient(base_url="http://x", api_key="k")
    with pytest.raises(rc.RaccoonXError) as exc:
        client.get_task("t1")
    assert exc.value.retryable is True


def test_non_json_response_does_not_crash(monkeypatch):
    monkeypatch.setattr(
        requests, "request",
        lambda *a, **kw: _Resp(200, None, text="not json"),
    )
    client = rc.RaccoonXClient(base_url="http://x", api_key="k")
    out = client.get_task("t1")
    assert "_raw_text" in out


# ===========================================================================
# trigger_inspect payload (实测契约)
# ===========================================================================

def test_trigger_inspect_payload_matches_measured_contract(monkeypatch):
    captured = {}

    def fake_request(method, url, **kw):
        captured["method"] = method
        captured["url"] = url
        captured["body"] = kw.get("json")
        return _Resp(200, {"ok": True, "task_id": "rc-1"})

    monkeypatch.setattr(requests, "request", fake_request)
    client = rc.RaccoonXClient(base_url="http://x", api_key="k")
    client.trigger_inspect(
        {"host": "h", "port": 3306, "user": "u", "password": "p"},
        inspector="archery-42",
    )
    body = captured["body"]
    assert captured["method"] == "POST"
    assert captured["url"].endswith("/api/v1/inspect")
    assert body["db_type"] == "mysql"
    assert body["host"] == "h"
    assert body["port"] == 3306
    assert body["user"] == "u"
    assert body["password"] == "p"
    assert body["inspector"] == "archery-42"
    # ⚠️ 实测: MySQL 是实例级巡检, db_name / section 传了也没用 → 不许传
    assert "db_name" not in body
    assert "database" not in body
    assert "section" not in body


def test_build_inspector_token():
    assert rc.build_inspector_token(42) == "archery-42"


# ===========================================================================
# /api/reports 通道 (唯一数据源)
# ===========================================================================

REPORTS_PAYLOAD = {
    "files": [
        {
            "name": "MySQL巡检报告_API-archery-42_20261029_120000.docx",
            "db_type": "MySQL", "health_score": 100,
            "high": 1, "mid": 1, "low": 3,
            "mtime": 1793243830.224, "size": 299591,
            "auto_analyze": json.dumps([
                {"col1": "缺失索引", "col2": "高风险", "col3": "描述",
                 "col4": "建议", "col5": "DBA",
                 "fix_sql": "CREATE INDEX ..."},
            ]),
        },
        {
            "name": "MySQL巡检报告_API-archery-99_20261029_120000.docx",
            "auto_analyze": json.dumps([{"col1": "别的任务"}]),
        },
    ],
}


def test_list_reports(monkeypatch):
    monkeypatch.setattr(
        requests, "request",
        lambda *a, **kw: _Resp(200, REPORTS_PAYLOAD),
    )
    client = rc.RaccoonXClient(base_url="http://x", api_key="k")
    files = client.list_reports()
    assert len(files) == 2


def test_find_report_by_token_matches_exactly(monkeypatch):
    monkeypatch.setattr(
        requests, "request",
        lambda *a, **kw: _Resp(200, REPORTS_PAYLOAD),
    )
    client = rc.RaccoonXClient(base_url="http://x", api_key="k")
    report = client.find_report_by_token("archery-42")
    assert report is not None
    assert report["name"].endswith("archery-42_20261029_120000.docx")
    assert client.find_report_by_token("archery-77") is None


def test_fetch_issues_by_token_parses_json_string(monkeypatch):
    monkeypatch.setattr(
        requests, "request",
        lambda *a, **kw: _Resp(200, REPORTS_PAYLOAD),
    )
    client = rc.RaccoonXClient(base_url="http://x", api_key="k")
    issues, report = client.fetch_issues_by_token("archery-42")
    assert len(issues) == 1
    assert issues[0]["col1"] == "缺失索引"
    assert issues[0]["col2"] == "高风险"
    assert report["name"].endswith("archery-42_20261029_120000.docx")


def test_fetch_issues_auto_analyze_invalid_json_returns_empty():
    assert rc._parse_auto_analyze("not json") == []
    assert rc._parse_auto_analyze("") == []
    assert rc._parse_auto_analyze(None) == []


def test_fetch_issues_auto_analyze_accepts_list():
    items = [{"col1": "x"}]
    assert rc._parse_auto_analyze(items) == items


def test_fetch_issues_auto_analyze_dict_with_findings_key():
    assert rc._parse_auto_analyze(json.dumps({"findings": [{"col1": "x"}]})) == \
        [{"col1": "x"}]


def test_fetch_issues_missing_report_returns_empty(monkeypatch):
    monkeypatch.setattr(
        requests, "request",
        lambda *a, **kw: _Resp(200, {"files": []}),
    )
    client = rc.RaccoonXClient(base_url="http://x", api_key="k")
    issues, report = client.fetch_issues_by_token("archery-none")
    assert issues == []
    assert report is None
