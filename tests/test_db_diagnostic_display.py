"""会话管理「事务信息 / 锁信息」两个 tab 展示逻辑 —— 单测。

## CUSTOM-MODIFIED: 2026-10-30 @ mavis
## 关联 changelog:
##   docs/changelogs/2026-10-30_db-diagnostic-trx-lock-display-fix.md（第一轮：恒空表修复）
##   docs/changelogs/2026-10-30_db-diagnostic-trx-align-dba-daily-view.md（第二轮：对齐 DBA 日常口径）

覆盖:
1. 引擎层 get_long_transaction()
   - 不再用 p.COMMAND='Sleep' 过滤（正在执行语句的长事务不该被漏掉）
   - 过滤口径改成「事务已持续秒数」TIMESTAMPDIFF，不再用连接空闲秒数 p.time
   - JOIN 改成 LEFT JOIN（后台事务没有对应连接时不被丢掉）
   - 语句明细拆成独立查询：主表数据不因 performance_schema 无权限而丢失，降级成 warning
   - 【第二轮】不再过滤 trx_state（LOCK WAIT 的被阻塞事务必须看得见）
   - 【第二轮】默认不限时长（min_duration=0），按事务已持续时长降序，LIMIT 兜底
   - 【第二轮】补齐 DBA 日常口径字段：trx_weight / trx_concurrency_tickets /
     trx_query / kill_cmd / event_name / rows_examined / thread_os_id / timer_wait
   - 【第二轮】TIMER_WAIT 皮秒→秒换算，且必须是 float（Decimal 会变字符串，前端排序会错）
2. 引擎层 _innodb_trx_columns()
   - 运行时探测 INNODB_TRX 实际列（不靠版本号猜），探测失败退回最小列集
3. 引擎层 held_locks()
   - 8.0 走 performance_schema.data_locks / 5.7 走 information_schema.INNODB_LOCKS
4. 视图层
   - _friendly_error()：1227 → GRANT PROCESS 提示；1142 → 提示补权限
   - trxandlocks()：返回 held_locks + stats
   - innodb_trx()：透传 warning + 回传实际口径 scope + 支持 min_duration/limit
5. 模板层
   - 空态选项用 formatNoMatches（本仓库 bootstrap-table 版本没有 noMatchesFormatter）
   - status 判断在 responseHandler 里（onLoadSuccess 收到的是处理后的数据）
   - 事务表不再引用已废弃的 trx_idle_time 字段
   - 【第二轮】新列齐了、LOCK WAIT 标红、口径文案来自服务端 scope
   - 【第二轮】详情里的 SQL 文本必须自己转义（detailFormatter 拿的是原始行对象）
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
    "trx_id", "trx_mysql_thread_id", "trx_started", "trx_duration", "trx_state",
    "trx_operation_state", "trx_wait_started", "trx_query", "trx_weight",
    "trx_concurrency_tickets", "trx_tables_locked", "trx_rows_locked",
    "trx_rows_modified", "trx_is_read_only", "trx_isolation_level",
    "kill_cmd", "user", "host", "db", "command", "thread_time",
]

TRX_OPTIONAL_COLUMNS = [
    "trx_operation_state", "trx_wait_started", "trx_weight",
    "trx_concurrency_tickets",
]


def _probe_result_set(columns=None):
    """INNODB_TRX 列清单探测的结果"""
    cols = list(TRX_COLUMN_LIST) if columns is None else list(columns)
    rs = ResultSet()
    rs.column_list = ["COLUMN_NAME"]
    rs.column_type = ["VARCHAR"]
    rs.rows = [(c,) for c in cols]
    return rs


def _core_result_set(trx_state="RUNNING"):
    """一条事务：正在执行语句（command=Query）"""
    rs = ResultSet()
    rs.column_list = list(TRX_COLUMN_LIST)
    rs.column_type = ["BIGINT"] * len(TRX_COLUMN_LIST)
    rs.rows = [
        (
            35633234, 45385501, "2026-10-30 10:00:00", 120, trx_state,
            None, None, "UPDATE app_db SET cnt = cnt + 1 WHERE id = 7",
            2, 0, 1, 2, 3, 0, "REPEATABLE-READ",
            "kill 45385501 ;", "app_rw", "10.0.0.9", "app_db",
            "Query", 5,
        )
    ]
    return rs


def _detail_result_set():
    """performance_schema 侧的语句明细

    timer_wait_sec 故意用字符串模拟 Decimal 被序列化的样子 ——
    引擎必须转成 float，否则前端按字符串排序会把 140 秒排到 9 秒前面。
    """
    rs = ResultSet()
    rs.column_list = [
        "pid", "thread_os_id", "event_name", "rows_examined", "rows_affected",
        "timer_wait_raw", "timer_wait_sec", "sql_text",
    ]
    rs.column_type = ["BIGINT"] * len(rs.column_list)
    rs.rows = [
        (
            45385501, 7412, "statement/sql/update", 128, 1,
            140936970243000, "140.936970243",
            "UPDATE app_db SET cnt = cnt + 1 WHERE id = 7",
        )
    ]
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
    """引擎层口径锁点

    注意：get_long_transaction() 现在会发三条 SQL ——
      1) INNODB_TRX 列清单探测（information_schema.COLUMNS）
      2) 主查询（只碰 information_schema）
      3) 语句明细补充查询（performance_schema，失败只降级）
    """

    def _run(self, side_effect, **kwargs):
        engine = _mk_engine()
        with patch.object(MysqlEngine, "query") as q:
            q.side_effect = side_effect
            result = engine.get_long_transaction(**kwargs)
        return engine, q, result

    def _core_sql(self, q):
        return q.call_args_list[1].args[1]

    def test_sql_does_not_filter_by_command_sleep(self):
        """回归锁点：上游的 p.COMMAND='Sleep' 把「正在执行语句」的长事务全排除了"""
        _, q, _ = self._run([_probe_result_set(), _core_result_set(), _detail_result_set()])
        core_sql = self._core_sql(q)
        assert "COMMAND = 'Sleep'" not in core_sql
        assert "p.COMMAND" not in core_sql

    def test_sql_filters_by_transaction_duration_not_connection_idle(self):
        """回归锁点：p.time 是「连接处于当前状态的秒数」，不是「事务已持续多久」"""
        _, q, _ = self._run([_probe_result_set(), _core_result_set(), _detail_result_set()])
        core_sql = self._core_sql(q)
        assert "TIMESTAMPDIFF(SECOND, trx.trx_started, NOW())" in core_sql
        assert "p.time >" not in core_sql

    def test_sql_uses_left_join_processlist(self):
        """后台事务没有对应 processlist 行时不该被丢掉"""
        _, q, _ = self._run([_probe_result_set(), _core_result_set(), _detail_result_set()])
        core_sql = self._core_sql(q)
        assert "LEFT JOIN information_schema.PROCESSLIST" in core_sql
        assert "INNER JOIN information_schema.PROCESSLIST" not in core_sql

    # ---------------- 第二轮：对齐 DBA 日常口径 ----------------

    def test_does_not_filter_trx_state(self):
        """回归锁点：上一版 WHERE trx_state='RUNNING' 把 LOCK WAIT（被阻塞）挡掉了

        被锁阻塞的事务恰恰是救火第一批要看的对象，藏起来等于让 DBA 去猜。
        """
        _, q, _ = self._run([_probe_result_set(), _core_result_set(), _detail_result_set()])
        core_sql = self._core_sql(q)
        assert "trx_state = 'RUNNING'" not in core_sql
        assert "trx_state =" not in core_sql

    def test_lock_wait_row_is_returned(self):
        """LOCK WAIT 的事务必须在结果里"""
        _, _, result = self._run(
            [_probe_result_set(), _core_result_set("LOCK WAIT"), _detail_result_set()]
        )
        rows = result.to_dict()
        assert rows[0]["trx_state"] == "LOCK WAIT"

    def test_default_has_no_duration_threshold(self):
        """默认全量（不限时长），与 DBA 日常查事务的口径一致"""
        _, q, _ = self._run([_probe_result_set(), _core_result_set(), _detail_result_set()])
        core_sql = self._core_sql(q)
        assert ">= 0" in core_sql

    def test_min_duration_param_is_applied(self):
        _, q, _ = self._run(
            [_probe_result_set(), _core_result_set(), _detail_result_set()],
            thread_time=10,
        )
        assert ">= 10" in self._core_sql(q)

    def test_limit_is_applied(self):
        """事务数量极多的实例要有上限兜底"""
        _, q, _ = self._run(
            [_probe_result_set(), _core_result_set(), _detail_result_set()], limit=100
        )
        assert "LIMIT 100" in self._core_sql(q)

    def test_core_query_has_dba_daily_columns(self):
        """DBA 日常语句里要用的字段一个都不能少"""
        _, q, _ = self._run([_probe_result_set(), _core_result_set(), _detail_result_set()])
        core_sql = self._core_sql(q)
        for frag in (
            "trx.trx_weight",
            "trx.trx_concurrency_tickets",
            "trx.trx_operation_state",
            "trx.trx_query",
            "CONCAT('kill ', trx.trx_mysql_thread_id, ' ;') AS kill_cmd",
        ):
            assert frag in core_sql, frag

    def test_performance_schema_never_in_core_query(self):
        """回归锁点：performance_schema 进主查询的 JOIN，无权限时整表报废

        无 performance_schema 权限时，JOIN 本身就会报 1142（不是返回 NULL），
        主查询本来能出的数据会一起陪葬 —— 必须拆成独立查询。
        """
        _, q, _ = self._run([_probe_result_set(), _core_result_set(), _detail_result_set()])
        core_sql = self._core_sql(q)
        assert "performance_schema" not in core_sql.lower()

    def test_detail_query_is_separate_and_uses_events_statements_current(self):
        _, q, _ = self._run([_probe_result_set(), _core_result_set(), _detail_result_set()])
        detail_sql = q.call_args_list[2].args[1]
        assert "performance_schema.events_statements_current" in detail_sql
        assert "performance_schema.threads" in detail_sql
        assert "THREAD_OS_ID" in detail_sql
        assert "EVENT_NAME" in detail_sql
        assert "ROWS_EXAMINED" in detail_sql

    def test_timer_wait_is_converted_from_picoseconds(self):
        """TIMER_WAIT 单位是皮秒（1e12 = 1 秒），不换算会显示成 1.4e14"""
        _, q, _ = self._run([_probe_result_set(), _core_result_set(), _detail_result_set()])
        detail_sql = q.call_args_list[2].args[1]
        assert "1000000000000" in detail_sql

    def test_timer_wait_is_float_not_string(self):
        """Decimal 会被 JSON 序列化成字符串，前端按字符串排序会错"""
        _, _, result = self._run(
            [_probe_result_set(), _core_result_set(), _detail_result_set()]
        )
        row = result.to_dict()[0]
        assert isinstance(row["timer_wait_sec"], float)
        assert row["timer_wait_sec"] == pytest.approx(140.936970243)

    def test_detail_is_merged_into_rows(self):
        _, _, result = self._run(
            [_probe_result_set(), _core_result_set(), _detail_result_set()]
        )
        row = result.to_dict()[0]
        assert row["sql_text"] == "UPDATE app_db SET cnt = cnt + 1 WHERE id = 7"
        assert row["event_name"] == "statement/sql/update"
        assert row["rows_examined"] == 128
        assert row["thread_os_id"] == 7412
        assert row["timer_wait_raw"] == 140936970243000

    def test_info_alias_is_kept(self):
        """兼容旧列名：info == sql_text（上一版的模板/外部消费方还用 info）"""
        _, _, result = self._run(
            [_probe_result_set(), _core_result_set(), _detail_result_set()]
        )
        row = result.to_dict()[0]
        assert row["info"] == row["sql_text"]

    def test_detail_query_failure_degrades_without_losing_rows(self):
        """performance_schema 无权限时，主表数据必须还在，只降级成 warning"""
        failed = ResultSet()
        failed.error = (
            "(1142, \"SELECT command denied to user 'u'@'h' for table "
            "'events_statements_current'\")"
        )
        _, _, result = self._run([_probe_result_set(), _core_result_set(), failed])
        assert not result.error
        rows = result.to_dict()
        assert len(rows) == 1
        assert rows[0]["sql_text"] == ""
        assert rows[0]["timer_wait_sec"] is None
        assert result.warning
        assert "performance_schema" in result.warning

    def test_core_query_failure_is_passed_through(self):
        """主查询失败（典型 1227 缺 PROCESS）→ 原样透出，交给视图层友好化"""
        failed = ResultSet()
        failed.error = "(1227, \"Access denied; you need PROCESS privilege\")"
        engine, q, result = self._run([_probe_result_set(), failed])
        assert result.error
        assert "PROCESS" in result.error

    def test_no_transaction_no_extra_detail_query(self):
        """没有事务时不该再去查 performance_schema"""
        empty = ResultSet()
        empty.column_list = list(TRX_COLUMN_LIST)
        empty.column_type = ["BIGINT"] * len(TRX_COLUMN_LIST)
        empty.rows = []
        engine, q, result = self._run([_probe_result_set(), empty])
        assert q.call_count == 2
        assert result.to_dict() == []
        assert not result.warning


# ===========================================================================
# 1c. 「事务信息」tab —— 批量终止会话
# ===========================================================================

class TestTrxBatchKill:
    """勾选框 + 「终止事务」按钮

    关键设计：后端零改动 —— INNODB_TRX.trx_mysql_thread_id 就是 MySQL 的连接线程 id
    （processlist.id），上游 kill 实现拼的就是 "kill <processlist.id>;"，
    所以直接复用「进程状态」那套 create_kill_session / kill_session 端点。
    """

    def test_engine_kill_command_works_with_trx_thread_id(self):
        """事务的 trx_mysql_thread_id 喂给现有 kill 实现，必须能拼出 kill 语句"""
        engine = _mk_engine()
        rs = ResultSet()
        rs.column_list = ["concat('kill ', id, ';')"]
        rs.column_type = ["VARCHAR"]
        rs.rows = [("kill 45385501;",)]
        with patch.object(MysqlEngine, "query") as q:
            q.return_value = rs
            sql = engine.get_kill_command([45385501])
        assert sql == "kill 45385501;"
        used_sql = q.call_args.args[1]
        assert "information_schema.processlist" in used_sql
        assert "45385501" in used_sql

    def test_trx_table_has_checkbox_column(self):
        """每行最前面要有勾选框"""
        text = _template_text()
        body = _extract_function(text, "get_trx_list")
        assert "checkbox: true" in body
        # 勾选框必须是第一列：排在第一个数据列（trx_duration）之前
        cols_at = body.index("columns: [{")
        cb_at = body.index("checkbox: true", cols_at)
        first_data_col = body.index("field: 'trx_duration'", cols_at)
        assert cb_at < first_data_col, "勾选框列不是第一列"

    def test_trx_table_unique_id_fixed(self):
        """回归锁点：事务行没有 id 字段，uniqueId 写 "id" 会让勾选状态串行

        getRowUniqueId() 对所有行都返回 undefined → 勾选状态共用一个 key →
        勾一行可能整表都被勾上。
        """
        text = _template_text()
        body = _extract_function(text, "get_trx_list")
        assert 'uniqueId: "trx_mysql_thread_id"' in body
        assert 'uniqueId: "id"' not in body

    def test_trx_toolbar_has_kill_button(self):
        text = _template_text()
        assert 'id="kill_trx"' in text
        assert "终止事务" in text

    def test_kill_reuses_existing_endpoints(self):
        """必须复用现有端点，不新造后端接口"""
        text = _template_text()
        assert "/db_diagnostic/create_kill_session/" in text
        assert "/db_diagnostic/kill_session/" in text

    def test_kill_collects_trx_thread_id(self):
        text = _template_text()
        assert "dd_trx_selected_ids" in text
        assert "trx_mysql_thread_id" in text

    def test_kill_has_confirmation_modal(self):
        """两段式确认：先看要执行的 kill 语句，再点确定"""
        text = _template_text()
        assert 'id="killComfirmTrx"' in text
        assert 'id="kill_sql_trx"' in text
        assert "kill_trx_session()" in text

    def test_modal_explains_kill_semantics(self):
        """弹窗里必须写清「终止事务 = 杀连接 + 未提交事务被回滚」"""
        text = _template_text()
        i = text.index('id="killComfirmTrx"')
        block = text[i:i + 2200]
        assert "KILL" in block
        assert "回滚" in block

    def test_empty_kill_sql_is_not_shown_as_blank_confirm(self):
        """拼不出 kill 语句时不能弹空确认框（上游进程状态有这个坑）"""
        text = _template_text()
        assert "未找到要终止的连接" in text

    def test_view_create_kill_session_accepts_trx_thread_id(self):
        """视图层：create_kill_session 收到事务线程号要能正常返回 kill 语句"""
        instance = _mk_instance("dd_trxkill_inst")
        superuser = _mk_superuser("dd_trxkill_admin")
        client = Client()
        client.force_login(superuser)

        fake_engine = type("E", (), {})()
        fake_engine.get_kill_command = lambda ids: "".join(
            "kill %d;" % i for i in ids
        )

        with patch("sql.db_diagnostic.get_engine", return_value=fake_engine):
            with patch("sql.db_diagnostic.user_instances") as ui:
                ui.return_value.get.return_value = instance
                resp = client.post(
                    "/db_diagnostic/create_kill_session/",
                    {
                        "instance_name": instance.instance_name,
                        "ThreadIDs": "[45385501]",
                    },
                )

        body = resp.json()
        assert body["status"] == 0
        assert body["data"] == "kill 45385501;"

    def test_view_kill_session_executes_for_trx_thread_id(self):
        """视图层：kill_session 收到事务线程号要真的去调 engine.kill()"""
        instance = _mk_instance("dd_trxkill_inst2")
        superuser = _mk_superuser("dd_trxkill_admin2")
        client = Client()
        client.force_login(superuser)

        killed = {}

        def fake_kill(ids):
            killed["ids"] = ids
            return ResultSet()

        fake_engine = type("E", (), {})()
        fake_engine.kill = fake_kill

        with patch("sql.db_diagnostic.get_engine", return_value=fake_engine):
            with patch("sql.db_diagnostic.user_instances") as ui:
                ui.return_value.get.return_value = instance
                resp = client.post(
                    "/db_diagnostic/kill_session/",
                    {
                        "instance_name": instance.instance_name,
                        "ThreadIDs": "[45385501]",
                    },
                )

        assert resp.json()["status"] == 0
        assert killed["ids"] == [45385501]

    def test_kill_button_uses_process_kill_permission(self):
        """权限沿用 sql.process_kill，不新增权限点"""
        import sql.db_diagnostic as dd

        src = io.open(dd.__file__, encoding="utf-8").read()
        assert 'permission_required("sql.process_kill"' in src
        # 没有新增 kill 端点
        assert "kill_trx_session" not in src


# ===========================================================================
# 1b. 引擎层 —— INNODB_TRX 列清单探测
# ===========================================================================

class TestInnodbTrxColumnProbe:
    """版本差异不靠猜，运行时探测实际列"""

    def test_probe_result_is_used_to_build_select_list(self):
        engine = _mk_engine()
        probe = _probe_result_set(
            ["trx_id", "trx_mysql_thread_id", "trx_started", "trx_state",
             "trx_query", "trx_tables_locked", "trx_rows_locked",
             "trx_rows_modified", "trx_is_read_only", "trx_isolation_level"]
        )
        with patch.object(MysqlEngine, "query") as q:
            q.side_effect = [probe, _core_result_set(), _detail_result_set()]
            engine.get_long_transaction()
        core_sql = q.call_args_list[1].args[1]
        # 探测没返回这些列 → 主查询里就不能出现，否则 1054 Unknown column
        assert "trx.trx_weight" not in core_sql
        assert "trx.trx_operation_state" not in core_sql

    def test_probe_failure_falls_back_to_minimal_columns(self):
        """探测失败 → 退回最小列集，宁可少列也不能让整条查询报 1054"""
        engine = _mk_engine()
        failed = ResultSet()
        failed.error = "(1142, \"SELECT command denied\")"
        with patch.object(MysqlEngine, "query") as q:
            q.side_effect = [failed, _core_result_set(), _detail_result_set()]
            engine.get_long_transaction()
        core_sql = q.call_args_list[1].args[1]
        assert "trx.trx_weight" not in core_sql
        assert "trx.trx_state" in core_sql

    def test_probe_is_cached_per_engine(self):
        """同一个引擎实例不重复探测"""
        engine = _mk_engine()
        with patch.object(MysqlEngine, "query") as q:
            q.side_effect = [
                _probe_result_set(),
                _core_result_set(),
                _detail_result_set(),
                _core_result_set(),
                _detail_result_set(),
            ]
            engine.get_long_transaction()
            engine.get_long_transaction()
        probe_calls = [
            c for c in q.call_args_list
            if "information_schema.COLUMNS" in c.args[1]
        ]
        assert len(probe_calls) == 1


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
        fake_engine.get_long_transaction = lambda **kw: rs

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

    def test_view_returns_effective_scope(self):
        """提示条要按服务端真实口径渲染，所以口径必须回传"""
        instance = _mk_instance("dd_trx_inst_scope")
        superuser = _mk_superuser("dd_trx_admin_scope")
        client = Client()
        client.force_login(superuser)

        rs = _core_result_set()
        fake_engine = type("E", (), {})()
        fake_engine.get_long_transaction = lambda **kw: rs

        with patch("sql.db_diagnostic.get_engine", return_value=fake_engine):
            with patch("sql.db_diagnostic.user_instances") as ui:
                ui.return_value.get.return_value = instance
                resp = client.post(
                    "/db_diagnostic/innodb_trx/",
                    {
                        "instance_name": instance.instance_name,
                        "min_duration": "10",
                        "limit": "50",
                    },
                )

        body = resp.json()
        assert body["scope"]["min_duration"] == 10
        assert body["scope"]["limit"] == 50
        assert body["scope"]["returned"] == 1

    def test_view_passes_min_duration_and_limit_to_engine(self):
        instance = _mk_instance("dd_trx_inst_param")
        superuser = _mk_superuser("dd_trx_admin_param")
        client = Client()
        client.force_login(superuser)

        captured = {}

        def fake(**kw):
            captured.update(kw)
            return _core_result_set()

        fake_engine = type("E", (), {})()
        fake_engine.get_long_transaction = fake

        with patch("sql.db_diagnostic.get_engine", return_value=fake_engine):
            with patch("sql.db_diagnostic.user_instances") as ui:
                ui.return_value.get.return_value = instance
                client.post(
                    "/db_diagnostic/innodb_trx/",
                    {
                        "instance_name": instance.instance_name,
                        "min_duration": "10",
                        "limit": "50",
                    },
                )

        assert captured["thread_time"] == 10
        assert captured["limit"] == 50

    def test_view_tolerates_invalid_numeric_params(self):
        """前端传了非法数字不能 500"""
        instance = _mk_instance("dd_trx_inst_bad")
        superuser = _mk_superuser("dd_trx_admin_bad")
        client = Client()
        client.force_login(superuser)

        captured = {}

        def fake(**kw):
            captured.update(kw)
            return _core_result_set()

        fake_engine = type("E", (), {})()
        fake_engine.get_long_transaction = fake

        with patch("sql.db_diagnostic.get_engine", return_value=fake_engine):
            with patch("sql.db_diagnostic.user_instances") as ui:
                ui.return_value.get.return_value = instance
                resp = client.post(
                    "/db_diagnostic/innodb_trx/",
                    {
                        "instance_name": instance.instance_name,
                        "min_duration": "abc",
                        "limit": "",
                    },
                )

        assert resp.status_code == 200
        assert captured["thread_time"] == 0
        assert captured["limit"] == 500

    def test_view_reports_permission_error_friendlyly(self):
        instance = _mk_instance("dd_trx_inst2")
        superuser = _mk_superuser("dd_trx_admin2")
        client = Client()
        client.force_login(superuser)

        failed = ResultSet()
        failed.error = "(1227, \"Access denied; you need PROCESS privilege\")"

        fake_engine = type("E", (), {})()
        fake_engine.get_long_transaction = lambda **kw: failed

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

    # ---------------- 第二轮：对齐 DBA 日常口径 ----------------

    def test_trx_table_has_dba_daily_columns(self):
        """DBA 日常语句里用到的字段，表格里一个都不能少"""
        text = _template_text()
        body = _extract_function(text, "get_trx_list")
        for field in (
            "trx_weight",
            "trx_concurrency_tickets",
            "trx_operation_state",
            "trx_query",
            "kill_cmd",
            "event_name",
            "rows_examined",
            "thread_os_id",
            "timer_wait_sec",
            "sql_text",
        ):
            assert "field: '%s'" % field in body, field

    def test_lock_wait_row_is_highlighted(self):
        """LOCK WAIT（被阻塞）要一眼看见，救火第一批就是它"""
        text = _template_text()
        body = _extract_function(text, "get_trx_list")
        assert "LOCK WAIT" in body
        assert "label-danger" in body

    def test_scope_text_comes_from_server_response(self):
        """提示条口径不能写死，要按服务端回传的真实口径渲染"""
        text = _template_text()
        body = _extract_function(text, "get_trx_list")
        assert "res.scope" in body

    def test_min_duration_filter_is_wired(self):
        text = _template_text()
        body = _extract_function(text, "get_trx_list")
        assert "min_duration" in body
        assert 'id="trx_min_duration"' in text
        assert 'toolbar: "#trx-toolbar"' in body

    def test_sql_detail_is_escaped_in_detail_formatter(self):
        """回归锁点：detailFormatter 拿到的是原始行对象，不经过 bootstrap-table 的 escape

        不自己转义的话，一条含 <script> 的 SQL 就能在 DBA 浏览器里执行。
        """
        text = _template_text()
        assert "function render_sql_detail" in text
        assert "escape_html(String(text))" in text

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


# ===========================================================================
# 5. 「事务信息」tab 列排序（与「进程状态」保持一致）
# ===========================================================================


class TestTrxColumnSort:
    """补齐「事务信息」tab 的列排序

    回归锁点：bootstrap-table 要求【表级 sortable 与列级 sortable 同时为真】
    表头才可排序（见 bootstrap-table.min.js 的 initHeader：
    'th-inner %s' -> e.options.sortable && t.sortable ? 'sortable ...' : ''）。
    之前表级是 sortable: false（总开关），把列级已声明的 sortable: true
    全部废掉了 —— DBA 点「事务已持续」和「当前语句耗时」表头没反应。
    """

    @staticmethod
    def _strip_js_comments(text):
        """去掉整行 // 注释 —— 注释里也会出现 sortable: false 这类关键字，会干扰断言"""
        return "\n".join(
            line for line in text.split("\n") if not line.strip().startswith("//")
        )

    @staticmethod
    def _trx_body():
        return _extract_function(_template_text(), "get_trx_list")

    @staticmethod
    def _col_block(body, field, occurrence=0):
        """取某个 field 所在列定义的片段（先去掉注释行，列定义里 sortable 紧跟在 field 后面）"""
        body = TestTrxColumnSort._strip_js_comments(body)
        needle = "field: '%s'" % field
        idx = -1
        for _ in range(occurrence + 1):
            idx = body.index(needle, idx + 1)
        return body[idx:idx + 200]

    def test_table_level_sortable_is_enabled(self):
        """表级总开关必须打开，否则列级 sortable:true 全是死代码"""
        body = self._trx_body()
        # 只看表格选项区（columns 之前），列级声明不算
        options = self._strip_js_comments(body[:body.index("columns: [{")])
        assert "sortable: true," in options
        assert "sortable: false" not in options

    def test_default_sort_matches_backend_order(self):
        """默认排序列与后端 ORDER BY trx_duration DESC 一致，默认视图观感不变"""
        body = self._trx_body()
        assert "sortName: 'trx_duration'" in body
        assert "sortOrder: 'desc'" in body

    def test_empty_values_sort_last(self):
        """读不到 performance_schema 时 timer_wait_sec 为 null，空值不能霸榜"""
        body = self._trx_body()
        assert "sortEmptyLast: true" in body

    def test_checkbox_column_sort_is_disabled(self):
        """点「全选」框不能顺带触发排序

        bootstrap-table 的表头点击处理对 bs-checkbox 的 th 不走提前返回，
        会继续走到 onSort 分支 —— 列级 sortable 为真时点全选框会顺带触发排序。
        """
        body = self._trx_body()
        block = self._col_block(body, "checkbox")
        assert "checkbox: true" in block
        assert "sortable: false" in block

    def test_requested_columns_are_sortable(self):
        """需求点名：事务已持续、当前语句耗时(秒) 两列可排序"""
        body = self._trx_body()
        for field in ("trx_duration", "timer_wait_sec"):
            assert "sortable: true" in self._col_block(body, field), field

    def test_common_dimensions_are_sortable(self):
        """DBA 常用的维度列也都可排序"""
        body = self._trx_body()
        for field in (
            "trx_state",
            "trx_started",
            "trx_mysql_thread_id",
            "user",
            "host",
            "db",
            "command",
            "thread_time",
            "rows_examined",
            "trx_tables_locked",
            "trx_rows_locked",
            "trx_rows_modified",
        ):
            assert "sortable: true" in self._col_block(body, field), field

    def test_long_text_columns_are_not_sortable(self):
        """长文本 / 派生列排了没意义，显式关掉"""
        body = self._trx_body()
        for field in ("kill_cmd", "trx_query", "trx_is_read_only"):
            assert "sortable: false" in self._col_block(body, field), field
        # sql_text 有两列（语句明细 / 完整SQL），两列都要关
        for occ in (0, 1):
            assert "sortable: false" in self._col_block(body, "sql_text", occ), occ

    def test_tip_does_not_hardcode_sort_order(self):
        """提示条不能写死「按事务已持续时长降序」

        用户一改排序那句话就成了假话 —— 必须跟着实际排序渲染。
        """
        text = _template_text()
        body = self._trx_body()
        assert "按「事务已持续时长」降序" not in body
        # 整份模板也要查（dd_trx_sort_text 是独立函数，不在 get_trx_list 里），
        # 但注释里会引用旧文案说明来龙去脉，所以先去掉注释行再断言
        code = self._strip_js_comments(text)
        assert "按「事务已持续时长」降序" not in code
        assert "function dd_trx_sort_text()" in code
        assert "dd_trx_sort_text()" in code

    def test_sort_state_variables_exist(self):
        text = _template_text()
        assert "var ddTrxSortField = 'trx_duration'" in text
        assert "var ddTrxSortOrder = 'desc'" in text
        assert "ddTrxSortLabels" in text

    def test_sort_labels_cover_requested_columns(self):
        text = _template_text()
        assert "trx_duration: '事务已持续时长'" in text
        assert "timer_wait_sec: '当前语句耗时'" in text

    def test_on_sort_event_updates_tip(self):
        """bootstrap-table 的 sort 事件回调入参 = (name, order, table)"""
        body = self._trx_body()
        assert "onSort: function (name, order)" in body
        assert "ddTrxSortField = name" in body
        assert "ddTrxSortOrder = order" in body
        assert "render_trx_tip()" in body

    def test_tip_render_is_shared_between_handler_and_sort(self):
        """提示条渲染抽成独立函数，responseHandler 与 onSort 共用"""
        text = _template_text()
        assert "function render_trx_tip()" in text
        assert "function dd_trx_scope_text()" in text
        body = self._trx_body()
        assert "render_trx_tip();" in body
        assert "ddTrxScope = res.scope" in body

    def test_process_list_is_the_aligned_baseline(self):
        """「进程状态」是本次对齐的基准：表级 sortable:true + sortName / sortOrder"""
        body = _extract_function(_template_text(), "get_process_list")
        assert "sortable: true," in body
        assert "sortName: 'time'" in body
        assert 'sortOrder: "desc"' in body
