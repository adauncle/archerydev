"""会话管理「事务信息 / 锁信息」两个 tab 展示逻辑修复 —— 单测。

## CUSTOM-MODIFIED: 2026-10-30 @ mavis
## 关联 changelog: docs/changelogs/2026-10-30_db-diagnostic-trx-lock-display-fix.md

覆盖:
1. 引擎层 get_long_transaction()
   - 不再用 p.COMMAND='Sleep' 过滤（正在执行语句的长事务不该被漏掉）
   - 过滤口径改成「事务已持续秒数」TIMESTAMPDIFF，不再用连接空闲秒数 p.time
   - JOIN 改成 LEFT JOIN（后台事务没有对应连接时不被丢掉）
   - info 拆成独立查询：主表数据不因 performance_schema 无权限而丢失，降级成 warning
2. 引擎层 held_locks()
   - 8.0 走 performance_schema.data_locks / 5.7 走 information_schema.INNODB_LOCKS
3. 视图层
   - _friendly_error()：1227 → GRANT PROCESS 提示；1142 → 提示补权限
   - trxandlocks()：返回 held_locks + stats
   - innodb_trx()：透传 warning
4. 模板层
   - 空态选项用 formatNoMatches（本仓库 bootstrap-table 版本没有 noMatchesFormatter）
   - status 判断在 responseHandler 里（onLoadSuccess 收到的是处理后的数据）
   - 事务表不再引用已废弃的 trx_idle_time 字段
"""

import io
import os
import re

import pytest
from unittest.mock import patch

from django.test import Client, SimpleTestCase

from sql.engines.mysql import MysqlEngine
from sql.engines.models import ResultSet
from sql.models import Instance, Users

pytestmark = pytest.mark.django_db


# ===========================================================================
# helpers
# ===========================================================================

TRX_COLUMN_LIST = [
    "trx_started", "trx_duration", "trx_state", "trx_operation_state",
    "trx_mysql_thread_id", "trx_tables_locked", "trx_rows_locked",
    "trx_rows_modified", "trx_is_read_only", "trx_isolation_level",
    "user", "host", "db", "command", "thread_time",
]


def _core_result_set():
    """一条长事务：正在执行语句（command=Query）"""
    rs = ResultSet()
    rs.column_list = list(TRX_COLUMN_LIST)
    rs.column_type = ["DATETIME"] * len(TRX_COLUMN_LIST)
    rs.rows = [
        (
            "2026-10-30 10:00:00", 120, "RUNNING", "UPDATE", 45385501,
            1, 2, 3, 0, "REPEATABLE-READ", "app_rw", "10.0.0.9", "app_db",
            "Query", 5,
        )
    ]
    return rs


def _info_result_set():
    rs = ResultSet()
    rs.column_list = ["pid", "info"]
    rs.column_type = ["BIGINT", "VARCHAR"]
    rs.rows = [(45385501, "UPDATE app_db SET cnt = cnt + 1 WHERE id = 7")]
    return rs


def _mk_engine():
    ins = Instance(
        instance_name="dd_ins", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    return MysqlEngine(instance=ins)


def _mk_instance(name="dd_inst"):
    return Instance.objects.create(
        instance_name=name, type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )


def _mk_superuser(username="dd_admin"):
    return Users.objects.create_superuser(
        username=username, password="pwd", email="%s@test.local" % username
    )


# ===========================================================================
# 1. 引擎层 —— get_long_transaction()
# ===========================================================================

class TestGetLongTransaction:
    def test_sql_does_not_filter_by_command_sleep(self):
        """回归锁点：上游的 p.COMMAND='Sleep' 把「正在执行语句」的长事务全排除了"""
        engine = _mk_engine()
        with patch.object(MysqlEngine, "query") as q:
            q.side_effect = [_core_result_set(), _info_result_set()]
            engine.get_long_transaction()
        core_sql = q.call_args_list[0].args[1]
        assert "COMMAND = 'Sleep'" not in core_sql
        assert "p.COMMAND" not in core_sql

    def test_sql_filters_by_transaction_duration_not_connection_idle(self):
        """回归锁点：p.time 是「连接处于当前状态的秒数」，不是「事务已持续多久」"""
        engine = _mk_engine()
        with patch.object(MysqlEngine, "query") as q:
            q.side_effect = [_core_result_set(), _info_result_set()]
            engine.get_long_transaction()
        core_sql = q.call_args_list[0].args[1]
        assert "TIMESTAMPDIFF(SECOND, trx.trx_started, NOW())" in core_sql
        assert "p.time >" not in core_sql

    def test_sql_uses_left_join_processlist(self):
        """后台事务没有对应 processlist 行时不该被丢掉"""
        engine = _mk_engine()
        with patch.object(MysqlEngine, "query") as q:
            q.side_effect = [_core_result_set(), _info_result_set()]
            engine.get_long_transaction()
        core_sql = q.call_args_list[0].args[1]
        assert "LEFT JOIN information_schema.PROCESSLIST" in core_sql
        assert "INNER JOIN information_schema.PROCESSLIST" not in core_sql

    def test_info_is_merged_from_separate_query(self):
        """info 拆成独立查询后仍要能挂回主表"""
        engine = _mk_engine()
        with patch.object(MysqlEngine, "query") as q:
            q.side_effect = [_core_result_set(), _info_result_set()]
            result = engine.get_long_transaction()
        row = result.to_dict()[0]
        assert row["info"] == "UPDATE app_db SET cnt = cnt + 1 WHERE id = 7"
        assert row["command"] == "Query"
        assert row["trx_duration"] == 120

    def test_info_query_failure_degrades_without_losing_rows(self):
        """performance_schema 无权限时，主表数据必须还在，只降级成 warning"""
        engine = _mk_engine()
        failed = ResultSet()
        failed.error = "(1142, \"SELECT command denied to user 'u'@'h' for table 'events_statements_history'\")"
        with patch.object(MysqlEngine, "query") as q:
            q.side_effect = [_core_result_set(), failed]
            result = engine.get_long_transaction()
        assert not result.error
        rows = result.to_dict()
        assert len(rows) == 1
        assert rows[0]["info"] == ""
        assert result.warning
        assert "performance_schema" in result.warning

    def test_core_query_failure_is_passed_through(self):
        """主查询失败（典型 1227 缺 PROCESS）→ 原样透出，交给视图层友好化"""
        engine = _mk_engine()
        failed = ResultSet()
        failed.error = "(1227, \"Access denied; you need PROCESS privilege\")"
        with patch.object(MysqlEngine, "query") as q:
            q.side_effect = [failed]
            result = engine.get_long_transaction()
        assert result.error
        assert "PROCESS" in result.error

    def test_no_long_transaction_no_extra_query(self):
        """没有长事务时不该再去查 performance_schema"""
        engine = _mk_engine()
        empty = ResultSet()
        empty.column_list = list(TRX_COLUMN_LIST)
        empty.column_type = ["DATETIME"] * len(TRX_COLUMN_LIST)
        empty.rows = []
        with patch.object(MysqlEngine, "query") as q:
            q.side_effect = [empty]
            result = engine.get_long_transaction()
        assert q.call_count == 1
        assert result.to_dict() == []
        assert not result.warning


# ===========================================================================
# 2. 引擎层 —— held_locks()
# ===========================================================================

class TestHeldLocks:
    def test_mysql8_uses_performance_schema_data_locks(self):
        engine = _mk_engine()
        engine._server_version = (8, 0, 1)
        with patch.object(MysqlEngine, "query") as q:
            q.return_value = ResultSet()
            engine.held_locks()
        sql = q.call_args.args[1]
        assert "performance_schema.`data_locks`" in sql
        assert "INNODB_LOCKS" not in sql

    def test_mysql57_uses_information_schema_innodb_locks(self):
        engine = _mk_engine()
        engine._server_version = (5, 7, 44)
        with patch.object(MysqlEngine, "query") as q:
            q.return_value = ResultSet()
            engine.held_locks()
        sql = q.call_args.args[1]
        assert "information_schema.`INNODB_LOCKS`" in sql
        assert "data_locks" not in sql

    def test_held_locks_joins_transaction_info(self):
        """持有的锁要能看出是谁占着的"""
        engine = _mk_engine()
        engine._server_version = (8, 0, 22)
        with patch.object(MysqlEngine, "query") as q:
            q.return_value = ResultSet()
            engine.held_locks()
        sql = q.call_args.args[1]
        assert "INNODB_TRX" in sql
        assert "ENGINE_TRANSACTION_ID" in sql


# ===========================================================================
# 3. 视图层
# ===========================================================================

class TestFriendlyError:
    def test_process_privilege_error_gives_grant_hint(self):
        from sql.db_diagnostic import _friendly_error

        msg = _friendly_error(
            "(1227, \"Access denied; you need (at least one of) the PROCESS privilege(s) for this operation\")"
        )
        assert "PROCESS" in msg
        assert "GRANT PROCESS" in msg

    def test_select_denied_error_mentions_needed_privileges(self):
        from sql.db_diagnostic import _friendly_error

        msg = _friendly_error(
            "(1142, \"SELECT command denied to user 'u'@'h' for table 'INNODB_TRX'\")"
        )
        assert "权限不足" in msg
        assert "performance_schema" in msg

    def test_unknown_error_passes_through(self):
        from sql.db_diagnostic import _friendly_error

        assert _friendly_error("Unknown table 'X'") == "Unknown table 'X'"

    def test_empty_error_has_default_text(self):
        from sql.db_diagnostic import _friendly_error

        assert _friendly_error("") != ""


class TestTrxandlocksView:
    def test_view_returns_held_locks_and_stats(self):
        """锁等待为空时也要返回「已持有的锁」，让页面有有效内容"""
        instance = _mk_instance("dd_lock_inst")
        superuser = _mk_superuser("dd_lock_admin")
        client = Client()
        client.force_login(superuser)

        waits = ResultSet()
        waits.column_list = ["等待的事务ID"]
        waits.rows = []
        held = ResultSet()
        held.column_list = ["锁的表", "锁类型"]
        held.rows = [("app_db.t1", "RECORD")]

        fake_engine = type("E", (), {})()
        fake_engine.trxandlocks = lambda: waits
        fake_engine.held_locks = lambda: held

        with patch("sql.db_diagnostic.get_engine", return_value=fake_engine):
            with patch("sql.db_diagnostic.user_instances") as ui:
                ui.return_value.get.return_value = instance
                resp = client.post(
                    "/db_diagnostic/trxandlocks/",
                    {"instance_name": instance.instance_name},
                )

        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == 0
        assert body["rows"] == []
        assert len(body["held_locks"]) == 1
        assert body["stats"]["wait_count"] == 0
        assert body["stats"]["held_lock_count"] == 1

    def test_view_degrades_when_held_locks_unavailable(self):
        """已持有锁查不到 → 降级 warning，不能让整个锁信息 tab 挂掉"""
        instance = _mk_instance("dd_lock_inst2")
        superuser = _mk_superuser("dd_lock_admin2")
        client = Client()
        client.force_login(superuser)

        waits = ResultSet()
        waits.column_list = ["等待的事务ID"]
        waits.rows = []

        failed = ResultSet()
        failed.error = "(1142, \"SELECT command denied to user 'u'@'h'\")"

        fake_engine = type("E", (), {})()
        fake_engine.trxandlocks = lambda: waits
        fake_engine.held_locks = lambda: failed

        with patch("sql.db_diagnostic.get_engine", return_value=fake_engine):
            with patch("sql.db_diagnostic.user_instances") as ui:
                ui.return_value.get.return_value = instance
                resp = client.post(
                    "/db_diagnostic/trxandlocks/",
                    {"instance_name": instance.instance_name},
                )

        body = resp.json()
        assert body["status"] == 0
        assert body["held_locks"] == []
        assert body["warning"]

    def test_view_reports_permission_error_friendlyly(self):
        instance = _mk_instance("dd_lock_inst3")
        superuser = _mk_superuser("dd_lock_admin3")
        client = Client()
        client.force_login(superuser)

        failed = ResultSet()
        failed.error = "(1227, \"Access denied; you need PROCESS privilege\")"

        fake_engine = type("E", (), {})()
        fake_engine.trxandlocks = lambda: failed

        with patch("sql.db_diagnostic.get_engine", return_value=fake_engine):
            with patch("sql.db_diagnostic.user_instances") as ui:
                ui.return_value.get.return_value = instance
                resp = client.post(
                    "/db_diagnostic/trxandlocks/",
                    {"instance_name": instance.instance_name},
                )

        body = resp.json()
        assert body["status"] == 1
        assert "GRANT PROCESS" in body["msg"]


class TestInnodbTrxView:
    def test_view_returns_rows_and_passes_warning(self):
        instance = _mk_instance("dd_trx_inst")
        superuser = _mk_superuser("dd_trx_admin")
        client = Client()
        client.force_login(superuser)

        rs = _core_result_set()
        rs.warning = "SQL 文本明细不可用：读取 performance_schema 失败"

        fake_engine = type("E", (), {})()
        fake_engine.get_long_transaction = lambda: rs

        with patch("sql.db_diagnostic.get_engine", return_value=fake_engine):
            with patch("sql.db_diagnostic.user_instances") as ui:
                ui.return_value.get.return_value = instance
                resp = client.post(
                    "/db_diagnostic/innodb_trx/",
                    {"instance_name": instance.instance_name},
                )

        body = resp.json()
        assert body["status"] == 0
        assert len(body["rows"]) == 1
        assert body["rows"][0]["command"] == "Query"
        assert body["warning"]

    def test_view_reports_permission_error_friendlyly(self):
        instance = _mk_instance("dd_trx_inst2")
        superuser = _mk_superuser("dd_trx_admin2")
        client = Client()
        client.force_login(superuser)

        failed = ResultSet()
        failed.error = "(1227, \"Access denied; you need PROCESS privilege\")"

        fake_engine = type("E", (), {})()
        fake_engine.get_long_transaction = lambda: failed

        with patch("sql.db_diagnostic.get_engine", return_value=fake_engine):
            with patch("sql.db_diagnostic.user_instances") as ui:
                ui.return_value.get.return_value = instance
                resp = client.post(
                    "/db_diagnostic/innodb_trx/",
                    {"instance_name": instance.instance_name},
                )

        body = resp.json()
        assert body["status"] == 1
        assert "PROCESS" in body["msg"]
        assert "GRANT" in body["msg"]


# ===========================================================================
# 4. 模板层
# ===========================================================================

TEMPLATE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "sql", "templates", "dbdiagnostic.html",
)


def _template_text():
    with io.open(TEMPLATE_PATH, "r", encoding="utf-8") as f:
        return f.read()


def _extract_function(text, name):
    """取出模板里某个 JS 函数的函数体（按 8 空格缩进的收尾括号定位）

    支持无参 `function name() {` 和带参 `function name(args) {` 两种写法。
    """
    import re

    m = re.search(r"function\s+%s\s*\(" % re.escape(name), text)
    if not m:
        raise ValueError("function not found: %s" % name)
    start = text.index("{", m.end() - 1)
    end = text.index("\n        }", start)
    return text[start:end]


class TestTemplate:
    def test_uses_format_no_matches_not_no_matches_formatter(self):
        """本仓库 bootstrap-table 版本只有 formatNoMatches"""
        text = _template_text()
        assert "formatNoMatches" in text
        assert "noMatchesFormatter" not in text

    def test_status_check_is_inside_response_handler(self):
        """onLoadSuccess 收到的是 responseHandler 的输出，status 判断必须放在前者"""
        text = _template_text()
        assert "responseHandler" in text
        assert "res.status !== 0" in text
        # 本次改的两个 tab 里，上游的 alert 弹窗已被提示条取代
        # （「进程状态」「Top表空间」两个 tab 不在本次改动范围，仍保留原样）
        for fn in ("get_trx_list", "get_trxandlocks_list"):
            body = _extract_function(text, fn)
            assert "responseHandler" in body, fn
            assert "res.status !== 0" in body, fn
            assert 'alert("数据加载失败！"' not in body, fn

    def test_trx_table_no_longer_uses_removed_field(self):
        """trx_idle_time 字段已改成 trx_duration，模板不能还引用旧字段"""
        text = _template_text()
        assert "trx_idle_time" not in text
        assert "trx_duration" in text

    def test_has_tip_containers(self):
        text = _template_text()
        assert 'id="trx-tip"' in text
        assert 'id="trxandlocks-tip"' in text

    def test_has_held_locks_subtable(self):
        text = _template_text()
        assert 'id="held-locks-list"' in text
        assert 'id="held-locks-block"' in text
        assert "render_held_locks" in text

    def test_lock_table_sort_name_bug_removed(self):
        """sortName:'total_size' 是从 Top表空间 复制到锁等待表的残留字段

        注意：Top表空间那张表里 total_size 是真实列名，不能一刀切删掉，
        所以这里只断言「锁等待表」这个函数里没有。
        """
        text = _template_text()
        assert "sortName: 'total_size'" not in _extract_function(text, "get_trxandlocks_list")
        # Top表空间 的同名配置是合法的，保留
        assert "sortName: 'total_size'" in _extract_function(text, "get_space_list")

    def test_truncate_text_fallback_defined(self):
        """回归锁点：服务器上的 db_info.js 没有 truncateText / formatSqlText

        formatter 里调用不存在的函数 → bootstrap-table 的 initRow 抛异常
        → 整张表渲染不出来 → 页面只显示「没有找到数据」。
        这个坑让上游「事务信息」tab 无论有没有数据都是空的。
        模板必须自带兜底定义。
        """
        text = _template_text()
        assert "typeof window.truncateText === 'undefined'" in text
        assert "typeof window.formatSqlText === 'undefined'" in text
        assert "window.truncateText = function" in text
        assert "window.formatSqlText = function" in text

    def test_format_sql_text_fallback_survives_bad_sql(self):
        """sql-formatter 解析不了 SQL 时不能抛异常把整张表带崩"""
        text = _template_text()
        assert "window.sqlFormatter && typeof window.sqlFormatter.format === 'function'" in text
        assert "catch (e)" in text

    def test_held_locks_table_gets_data(self):
        """回归锁点：只给 columns 不给 data，表格初始化时是空的

        表现是「当前没有已持有的锁」，看起来像真的没锁 —— 实际是数据没喂进去。
        """
        text = _template_text()
        body = _extract_function(text, "render_held_locks")
        assert "data: held" in body

    def test_error_state_empty_text_differs_from_real_empty(self):
        """回归锁点：红色「查询失败」下面不能还写「当前没有长事务」"""
        text = _template_text()
        assert "ddTrxEmptyText" in text
        assert "ddLockEmptyText" in text
        assert "（查询失败，未取到数据 —— 详见上方红色提示）" in text
        # 两个 tab 的空态文案都由变量带，formatNoMatches 不再写死
        for fn in ("get_trx_list", "get_trxandlocks_list"):
            body = _extract_function(text, fn)
            assert "ddTrxEmptyText" in body or "ddLockEmptyText" in body, fn


class TestProcesslistNoneGuard:
    """附带修复：command_type 缺失时上游直接 500"""

    def test_processlist_with_none_command_type_does_not_raise(self):
        engine = _mk_engine()
        with patch.object(MysqlEngine, "query") as q:
            q.return_value = ResultSet()
            r = engine.processlist(command_type=None)
        assert isinstance(r, ResultSet)
        sql = q.call_args.args[1]
        assert "'None'" not in sql

