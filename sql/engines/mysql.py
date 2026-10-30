# -*- coding: UTF-8 -*-
## CUSTOM-MODIFIED: 会话管理「事务信息 / 锁信息」展示逻辑修复 @ 2026-10-30 @ mavis
## 关联 changelog: docs/changelogs/2026-10-30_db-diagnostic-trx-lock-display-fix.md
##
## 影响方法:
##   - get_long_transaction()  重写: 去掉 COMMAND='Sleep' 限制、过滤口径改成「事务已持续秒数」、
##                              info 子查询拆成独立查询单独降级
##   - held_locks()           新增: 查「当前已持有的锁」(上游只查锁等待, 无等待时必然 0 行)
##   - _get_thread_sql_texts() 新增: 单独取线程最近 SQL 文本, performance_schema 无权限时不阻断主表
##
## 背景: 生产上「事务信息」「锁信息」两个 tab 恒空表, 且无法区分「真没有数据」与「没权限查不到」。
import logging
import traceback
import MySQLdb
import MySQLdb.cursors
import MySQLdb.converters
import pymysql
import re
from enum import Enum

import schemaobject
import sqlparse
from MySQLdb.constants import FIELD_TYPE
from schemaobject.connection import build_database_url

from sql.engines.goinception import GoInceptionEngine
from sql.utils.sql_utils import get_syntax_type, remove_comments
from . import EngineBase
from .models import ResultSet, ReviewResult, ReviewSet
from sql.utils.data_masking import data_masking
from common.config import SysConfig

logger = logging.getLogger("default")

# https://github.com/mysql/mysql-connector-python/blob/master/lib/mysql/connector/constants.py#L168
column_types_map = {
    0: "DECIMAL",
    1: "TINY",
    2: "SHORT",
    3: "LONG",
    4: "FLOAT",
    5: "DOUBLE",
    6: "NULL",
    7: "TIMESTAMP",
    8: "LONGLONG",
    9: "INT24",
    10: "DATE",
    11: "TIME",
    12: "DATETIME",
    13: "YEAR",
    14: "NEWDATE",
    15: "VARCHAR",
    16: "BIT",
    245: "JSON",
    246: "NEWDECIMAL",
    247: "ENUM",
    248: "SET",
    249: "TINY_BLOB",
    250: "MEDIUM_BLOB",
    251: "LONG_BLOB",
    252: "BLOB",
    253: "VAR_STRING",
    254: "STRING",
    255: "GEOMETRY",
}


class MysqlForkType(Enum):
    """定义几个支持的版本类型"""

    MYSQL = "mysql"
    MARIADB = "mariadb"
    PERCONA = "percona"


## CUSTOM-MODIFIED: 2026-10-30 @ mavis —— 新增
# INNODB_TRX 在所有 InnoDB 版本上都存在的列（探测失败时的兜底最小列集）
MINIMAL_TRX_COLUMNS = (
    "trx_id",
    "trx_mysql_thread_id",
    "trx_started",
    "trx_state",
    "trx_query",
    "trx_tables_locked",
    "trx_rows_locked",
    "trx_rows_modified",
    "trx_is_read_only",
    "trx_isolation_level",
)


## CUSTOM-MODIFIED: 2026-10-30 @ mavis —— 新增
def _to_float(value):
    """把 DB 返回的 Decimal / 字符串安全转成 float（转不了返回 None）

    为什么必须转：MySQL 的 TIMER_WAIT/1e12 返回 DECIMAL，
    ExtendJSONEncoder 会把 Decimal 序列化成【字符串】，
    前端拿字符串排序就变成字典序 —— 140 秒会排到 9 秒前面。
    """
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class MysqlEngine(EngineBase):
    name = "MySQL"
    info = "MySQL engine"
    test_query = "SELECT 1"
    _server_version = None
    _server_fork_type = None
    _server_info = None

    def __init__(self, instance=None):
        super().__init__(instance=instance)
        self.config = SysConfig()
        self.inc_engine = GoInceptionEngine()
        # CUSTOM-MODIFIED: 2026-10-30 —— INNODB_TRX 列清单探测缓存（实例级）
        self._trx_cols_cache = None

    def get_connection(self, db_name=None):
        # https://stackoverflow.com/questions/19256155/python-mysqldb-returning-x01-for-bit-values
        conversions = MySQLdb.converters.conversions
        conversions[FIELD_TYPE.BIT] = lambda data: data == b"\x01"
        if self.conn:
            self.thread_id = self.conn.thread_id()
            return self.conn
        if db_name:
            self.conn = MySQLdb.connect(
                host=self.host,
                port=self.port,
                user=self.user,
                passwd=self.password,
                db=db_name,
                charset=self.instance.charset or "utf8mb4",
                conv=conversions,
                connect_timeout=10,
            )
        else:
            self.conn = MySQLdb.connect(
                host=self.host,
                port=self.port,
                user=self.user,
                passwd=self.password,
                charset=self.instance.charset or "utf8mb4",
                conv=conversions,
                connect_timeout=10,
            )
        self.thread_id = self.conn.thread_id()
        return self.conn

    def escape_string(self, value: str) -> str:
        """字符串参数转义"""
        return pymysql.escape_string(value)

    @property
    def auto_backup(self):
        """是否支持备份"""
        return True

    @property
    def seconds_behind_master(self):
        server_version = self.server_version
        ##非maria分支且版本号大于8.4，就使用show replica status获取主从延迟
        if self.server_fork_type != MysqlForkType.MARIADB and server_version >= (8, 4):
            status_sql = "show replica status"
        else:
            status_sql = "show slave status"
        slave_status = self.query(
            sql=status_sql,
            close_conn=False,
            cursorclass=MySQLdb.cursors.DictCursor,
        )
        return (
            slave_status.rows[0].get("Seconds_Behind_Master")
            or slave_status.rows[0].get("Seconds_Behind_Source")
            if slave_status.rows
            else None
        )

    @property
    def server_version(self):
        if self._server_version:
            return self._server_version

        def numeric_part(s):
            """Returns the leading numeric part of a string."""
            re_numeric_part = re.compile(r"^(\d+)")
            m = re_numeric_part.match(s)
            if m:
                return int(m.group(1))
            return None

        self.get_connection()
        version = self.conn.get_server_info()
        self._server_version = tuple([numeric_part(n) for n in version.split(".")[:3]])
        return self._server_version

    @property
    def server_info(self):
        if self._server_info:
            return self._server_info
        conn = self.get_connection()
        self._server_info = conn.get_server_info()
        return self._server_info

    @property
    def server_fork_type(self):
        """确认 server 具体是哪种 mysql, mysql, mariadb, 还是 percona"""
        server_info = self.server_info
        for i in list(MysqlForkType):
            if i.value in server_info.lower():
                return i
        return MysqlForkType.MYSQL

    @property
    def schema_object(self):
        """获取实例对象信息"""
        url = build_database_url(
            host=self.host, username=self.user, password=self.password, port=self.port
        )
        return schemaobject.SchemaObject(
            url, charset=self.instance.charset or "utf8mb4"
        )

    def kill_connection(self, thread_id):
        """终止数据库连接"""
        self.query(sql=f"kill {thread_id}")

    # 禁止查询的数据库
    forbidden_databases = [
        "information_schema",
        "performance_schema",
        "mysql",
        "test",
        "sys",
    ]

    def get_all_databases(self):
        """获取数据库列表, 返回一个ResultSet"""
        sql = "show databases"
        result = self.query(sql=sql)
        db_list = [
            row[0] for row in result.rows if row[0] not in self.forbidden_databases
        ]
        result.rows = db_list
        return result

    forbidden_tables = ["test"]

    def get_all_tables(self, db_name, **kwargs):
        """获取table 列表, 返回一个ResultSet"""
        sql = "show tables"
        result = self.query(db_name=db_name, sql=sql)
        tb_list = [row[0] for row in result.rows if row[0] not in self.forbidden_tables]
        result.rows = tb_list
        return result

    def get_group_tables_by_db(self, db_name):
        data = {}
        sql = f"""SELECT TABLE_NAME,
                            TABLE_COMMENT
                        FROM
                            information_schema.TABLES
                        WHERE
                            TABLE_SCHEMA=%(db_name)s;"""
        result = self.query(db_name=db_name, sql=sql, parameters={"db_name": db_name})
        for row in result.rows:
            table_name, table_cmt = row[0], row[1]
            if table_name[0] not in data:
                data[table_name[0]] = list()
            data[table_name[0]].append([table_name, table_cmt])
        return data

    def get_table_meta_data(self, db_name, tb_name, **kwargs):
        """数据字典页面使用：获取表格的元信息，返回一个dict{column_list: [], rows: []}"""
        sql = f"""SELECT
                        TABLE_NAME as table_name,
                        ENGINE as engine,
                        ROW_FORMAT as row_format,
                        TABLE_ROWS as table_rows,
                        AVG_ROW_LENGTH as avg_row_length,
                        round(DATA_LENGTH/1024, 2) as data_length,
                        MAX_DATA_LENGTH as max_data_length,
                        round(INDEX_LENGTH/1024, 2) as index_length,
                        round((DATA_LENGTH + INDEX_LENGTH)/1024, 2) as data_total,
                        DATA_FREE as data_free,
                        AUTO_INCREMENT as auto_increment,
                        TABLE_COLLATION as table_collation,
                        CREATE_TIME as create_time,
                        CHECK_TIME as check_time,
                        UPDATE_TIME as update_time,
                        TABLE_COMMENT as table_comment
                    FROM
                        information_schema.TABLES
                    WHERE
                        TABLE_SCHEMA=%(db_name)s
                            AND TABLE_NAME=%(tb_name)s"""
        _meta_data = self.query(
            db_name, sql, parameters={"db_name": db_name, "tb_name": tb_name}
        )
        return {"column_list": _meta_data.column_list, "rows": _meta_data.rows[0]}

    def get_table_desc_data(self, db_name, tb_name, **kwargs):
        """获取表格字段信息"""
        sql = f"""SELECT 
                        COLUMN_NAME as '列名',
                        COLUMN_TYPE as '列类型',
                        CHARACTER_SET_NAME as '列字符集',
                        IS_NULLABLE as '是否为空',
                        COLUMN_KEY as '索引列',
                        COLUMN_DEFAULT as '默认值',
                        EXTRA as '拓展信息',
                        COLUMN_COMMENT as '列说明'
                    FROM
                        information_schema.COLUMNS
                    WHERE
                        TABLE_SCHEMA = %(db_name)s
                            AND TABLE_NAME = %(tb_name)s
                    ORDER BY ORDINAL_POSITION;"""
        _desc_data = self.query(
            db_name, sql, parameters={"db_name": db_name, "tb_name": tb_name}
        )
        return {"column_list": _desc_data.column_list, "rows": _desc_data.rows}

    def get_table_index_data(self, db_name, tb_name, **kwargs):
        """获取表格索引信息"""
        sql = f"""SELECT
                        COLUMN_NAME as '列名',
                        INDEX_NAME as '索引名',
                        NON_UNIQUE as '唯一性',
                        SEQ_IN_INDEX as '列序列',
                        CARDINALITY as '基数',
                        NULLABLE as '是否为空',
                        INDEX_TYPE as '索引类型',
                        COMMENT as '备注'
                    FROM
                        information_schema.STATISTICS
                    WHERE
                        TABLE_SCHEMA = %(db_name)s
                    AND TABLE_NAME = %(tb_name)s;"""
        _index_data = self.query(
            db_name, sql, parameters={"db_name": db_name, "tb_name": tb_name}
        )
        return {"column_list": _index_data.column_list, "rows": _index_data.rows}

    def get_views_list(self, db_name, **kwargs):
        """获取视图列表，按首字符分组"""
        data = {}
        sql = """SELECT TABLE_NAME, VIEW_DEFINITION
                    FROM information_schema.VIEWS
                    WHERE TABLE_SCHEMA=%(db_name)s;"""
        result = self.query(db_name=db_name, sql=sql, parameters={"db_name": db_name})
        for row in result.rows:
            view_name = row[0]
            view_comment = row[1][:80] if row[1] else ""
            if view_name[0] not in data:
                data[view_name[0]] = list()
            data[view_name[0]].append([view_name, view_comment])
        return data

    def get_view_detail(self, db_name, view_name, **kwargs):
        """获取视图详情"""
        sql = """SELECT
                    TABLE_NAME as view_name,
                    VIEW_DEFINITION as view_definition,
                    CHECK_OPTION as check_option,
                    IS_UPDATABLE as is_updatable,
                    DEFINER as definer,
                    SECURITY_TYPE as security_type,
                    CHARACTER_SET_CLIENT as character_set_client,
                    COLLATION_CONNECTION as collation_connection
                FROM information_schema.VIEWS
                WHERE TABLE_SCHEMA=%(db_name)s AND TABLE_NAME=%(view_name)s;"""
        _meta = self.query(
            db_name, sql, parameters={"db_name": db_name, "view_name": view_name}
        )
        meta_data = {
            "column_list": _meta.column_list,
            "rows": _meta.rows[0] if _meta.rows else [],
        }
        view_definition = ""
        if _meta.rows:
            # VIEW_DEFINITION 在第二列
            view_definition = _meta.rows[0][1] or ""
        desc = self.get_table_desc_data(db_name=db_name, tb_name=view_name)
        return {
            "meta_data": meta_data,
            "desc": desc,
            "view_definition": view_definition,
        }

    def get_triggers_list(self, db_name, **kwargs):
        """获取触发器列表，按首字符分组"""
        data = {}
        sql = """SELECT
                    TRIGGER_NAME,
                    ACTION_TIMING,
                    EVENT_MANIPULATION,
                    EVENT_OBJECT_TABLE
                FROM information_schema.TRIGGERS
                WHERE TRIGGER_SCHEMA=%(db_name)s;"""
        result = self.query(db_name=db_name, sql=sql, parameters={"db_name": db_name})
        for row in result.rows:
            trigger_name = row[0]
            desc = f"{row[1]} {row[2]} ON {row[3]}"
            if trigger_name[0] not in data:
                data[trigger_name[0]] = list()
            data[trigger_name[0]].append([trigger_name, desc])
        return data

    def get_trigger_detail(self, db_name, trigger_name, **kwargs):
        """获取触发器详情"""
        sql = """SELECT
                    TRIGGER_NAME as trigger_name,
                    ACTION_TIMING as action_timing,
                    EVENT_MANIPULATION as event_manipulation,
                    EVENT_OBJECT_TABLE as event_object_table,
                    ACTION_ORIENTATION as action_orientation,
                    ACTION_STATEMENT as action_statement,
                    DEFINER as definer,
                    CREATED as created,
                    SQL_MODE as sql_mode,
                    CHARACTER_SET_CLIENT as character_set_client,
                    COLLATION_CONNECTION as collation_connection
                FROM information_schema.TRIGGERS
                WHERE TRIGGER_SCHEMA=%(db_name)s AND TRIGGER_NAME=%(trigger_name)s;"""
        _data = self.query(
            db_name,
            sql,
            parameters={"db_name": db_name, "trigger_name": trigger_name},
        )
        return {
            "column_list": _data.column_list,
            "rows": _data.rows[0] if _data.rows else [],
        }

    def get_procedures_list(self, db_name, **kwargs):
        """获取存储过程列表，按首字符分组"""
        data = {}
        sql = """SELECT ROUTINE_NAME, ROUTINE_COMMENT
                    FROM information_schema.ROUTINES
                    WHERE ROUTINE_SCHEMA=%(db_name)s AND ROUTINE_TYPE='PROCEDURE';"""
        result = self.query(db_name=db_name, sql=sql, parameters={"db_name": db_name})
        for row in result.rows:
            proc_name = row[0]
            proc_cmt = row[1]
            if proc_name[0] not in data:
                data[proc_name[0]] = list()
            data[proc_name[0]].append([proc_name, proc_cmt])
        return data

    def get_procedure_detail(self, db_name, proc_name, **kwargs):
        """获取存储过程详情"""
        sql_meta = """SELECT
                    ROUTINE_NAME as routine_name,
                    ROUTINE_SCHEMA as routine_schema,
                    DEFINER as definer,
                    CREATED as created,
                    LAST_ALTERED as last_altered,
                    SQL_MODE as sql_mode,
                    SECURITY_TYPE as security_type,
                    ROUTINE_COMMENT as routine_comment
                FROM information_schema.ROUTINES
                WHERE ROUTINE_SCHEMA=%(db_name)s
                    AND ROUTINE_NAME=%(proc_name)s
                    AND ROUTINE_TYPE='PROCEDURE';"""
        _meta = self.query(
            db_name,
            sql_meta,
            parameters={"db_name": db_name, "proc_name": proc_name},
        )
        meta_data = {
            "column_list": _meta.column_list,
            "rows": _meta.rows[0] if _meta.rows else [],
        }
        _create = self.query(db_name, f"SHOW CREATE PROCEDURE `{proc_name}`;")
        create_sql = _create.rows
        return {"meta_data": meta_data, "create_sql": create_sql}

    def get_functions_list(self, db_name, **kwargs):
        """获取函数列表，按首字符分组"""
        data = {}
        sql = """SELECT ROUTINE_NAME, ROUTINE_COMMENT
                    FROM information_schema.ROUTINES
                    WHERE ROUTINE_SCHEMA=%(db_name)s AND ROUTINE_TYPE='FUNCTION';"""
        result = self.query(db_name=db_name, sql=sql, parameters={"db_name": db_name})
        for row in result.rows:
            func_name = row[0]
            func_cmt = row[1]
            if func_name[0] not in data:
                data[func_name[0]] = list()
            data[func_name[0]].append([func_name, func_cmt])
        return data

    def get_function_detail(self, db_name, func_name, **kwargs):
        """获取函数详情"""
        sql_meta = """SELECT
                    ROUTINE_NAME as routine_name,
                    ROUTINE_SCHEMA as routine_schema,
                    DTD_IDENTIFIER as return_type,
                    DEFINER as definer,
                    CREATED as created,
                    LAST_ALTERED as last_altered,
                    SQL_MODE as sql_mode,
                    SECURITY_TYPE as security_type,
                    ROUTINE_COMMENT as routine_comment
                FROM information_schema.ROUTINES
                WHERE ROUTINE_SCHEMA=%(db_name)s
                    AND ROUTINE_NAME=%(func_name)s
                    AND ROUTINE_TYPE='FUNCTION';"""
        _meta = self.query(
            db_name,
            sql_meta,
            parameters={"db_name": db_name, "func_name": func_name},
        )
        meta_data = {
            "column_list": _meta.column_list,
            "rows": _meta.rows[0] if _meta.rows else [],
        }
        _create = self.query(db_name, f"SHOW CREATE FUNCTION `{func_name}`;")
        create_sql = _create.rows
        return {"meta_data": meta_data, "create_sql": create_sql}

    def get_events_list(self, db_name, **kwargs):
        """获取定时任务列表，按首字符分组"""
        data = {}
        sql = """SELECT
                    EVENT_NAME,
                    STATUS,
                    EVENT_TYPE,
                    INTERVAL_VALUE,
                    INTERVAL_FIELD
                FROM information_schema.EVENTS
                WHERE EVENT_SCHEMA=%(db_name)s;"""
        result = self.query(db_name=db_name, sql=sql, parameters={"db_name": db_name})
        for row in result.rows:
            event_name = row[0]
            status = row[1]
            event_type = row[2]
            interval_value = row[3]
            interval_field = row[4]
            if event_type == "RECURRING":
                desc = f"{status} EVERY {interval_value} {interval_field}"
            else:
                desc = f"{status} ONE TIME"
            if event_name[0] not in data:
                data[event_name[0]] = list()
            data[event_name[0]].append([event_name, desc])
        return data

    def get_event_detail(self, db_name, event_name, **kwargs):
        """获取定时任务详情"""
        sql_meta = """SELECT
                    EVENT_NAME as event_name,
                    EVENT_SCHEMA as event_schema,
                    DEFINER as definer,
                    EVENT_TYPE as event_type,
                    INTERVAL_VALUE as interval_value,
                    INTERVAL_FIELD as interval_field,
                    STATUS as status,
                    EXECUTE_AT as execute_at,
                    STARTS as starts,
                    ENDS as ends,
                    LAST_EXECUTED as last_executed,
                    ON_COMPLETION as on_completion,
                    CREATED as created,
                    LAST_ALTERED as last_altered,
                    EVENT_COMMENT as event_comment
                FROM information_schema.EVENTS
                WHERE EVENT_SCHEMA=%(db_name)s AND EVENT_NAME=%(event_name)s;"""
        _meta = self.query(
            db_name,
            sql_meta,
            parameters={"db_name": db_name, "event_name": event_name},
        )
        meta_data = {
            "column_list": _meta.column_list,
            "rows": _meta.rows[0] if _meta.rows else [],
        }
        _create = self.query(db_name, f"SHOW CREATE EVENT `{event_name}`;")
        create_sql = _create.rows
        return {"meta_data": meta_data, "create_sql": create_sql}

    def get_tables_metas_data(self, db_name, **kwargs):
        """获取数据库所有表格信息，用作数据字典导出接口"""
        sql_tbs = f"SELECT * FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA=%(db_name)s ORDER BY TABLE_SCHEMA,TABLE_NAME;"
        tbs = self.query(
            sql=sql_tbs,
            cursorclass=MySQLdb.cursors.DictCursor,
            close_conn=False,
            parameters={"db_name": db_name},
        ).rows
        table_metas = []
        for tb in tbs:
            _meta = dict()
            engine_keys = [
                {"key": "COLUMN_NAME", "value": "字段名"},
                {"key": "COLUMN_TYPE", "value": "数据类型"},
                {"key": "COLUMN_DEFAULT", "value": "默认值"},
                {"key": "IS_NULLABLE", "value": "允许非空"},
                {"key": "EXTRA", "value": "自动递增"},
                {"key": "COLUMN_KEY", "value": "是否主键"},
                {"key": "COLUMN_COMMENT", "value": "备注"},
            ]
            _meta["ENGINE_KEYS"] = engine_keys
            _meta["TABLE_INFO"] = tb
            sql_cols = f"""SELECT * FROM INFORMATION_SCHEMA.COLUMNS 
                            WHERE TABLE_SCHEMA='{tb['TABLE_SCHEMA']}' AND TABLE_NAME='{tb['TABLE_NAME']}'
                            ORDER BY TABLE_SCHEMA,TABLE_NAME,ORDINAL_POSITION;"""
            _meta["COLUMNS"] = self.query(
                sql=sql_cols, cursorclass=MySQLdb.cursors.DictCursor, close_conn=False
            ).rows
            table_metas.append(_meta)
        return table_metas

    def get_bind_users(self, db_name: str):
        sql_get_bind_users = f"""select group_concat(distinct(GRANTEE)),TABLE_SCHEMA
                from information_schema.SCHEMA_PRIVILEGES
                where TABLE_SCHEMA=%(db_name)s
                group by TABLE_SCHEMA;"""
        return self.query(
            "information_schema",
            sql_get_bind_users,
            close_conn=False,
            parameters={"db_name": db_name},
        ).rows

    def get_all_databases_summary(self):
        """实例数据库管理功能，获取实例所有的数据库描述信息"""
        # 获取所有数据库
        sql_get_db = """SELECT SCHEMA_NAME,DEFAULT_CHARACTER_SET_NAME,DEFAULT_COLLATION_NAME 
        FROM information_schema.SCHEMATA
        WHERE SCHEMA_NAME NOT IN ('information_schema', 'performance_schema', 'mysql', 'test', 'sys');"""
        query_result = self.query("information_schema", sql_get_db, close_conn=False)
        if not query_result.error:
            dbs = query_result.rows
            # 获取数据库关联用户信息
            rows = []
            for db in dbs:
                bind_users = self.get_bind_users(db_name=db[0])
                row = {
                    "db_name": db[0],
                    "charset": db[1],
                    "collation": db[2],
                    "grantees": bind_users[0][0].split(",") if bind_users else [],
                    "saved": False,
                }
                rows.append(row)
            query_result.rows = rows
        return query_result

    def get_instance_users_summary(self):
        """实例账号管理功能，获取实例所有账号信息"""
        server_version = self.server_version
        sql_get_user_with_account_locked = "select concat('`', user, '`', '@', '`', host,'`') as query,user,host,account_locked from mysql.user;"
        sql_get_user_without_account_locked = "select concat('`', user, '`', '@', '`', host,'`') as query,user,host from mysql.user;"
        # MySQL 5.7.6版本, mariadb 10.4.2  起支持ACCOUNT LOCK
        if (
            self.server_fork_type == MysqlForkType.MYSQL and server_version >= (5, 7, 6)
        ) or (
            self.server_fork_type == MysqlForkType.MARIADB
            and self.server_version >= (10, 4, 2)
        ):
            support_account_lock = True
            sql_get_user = sql_get_user_with_account_locked
        else:
            support_account_lock = False
            sql_get_user = sql_get_user_without_account_locked
        query_result = self.query("mysql", sql_get_user)
        if query_result.error and sql_get_user == sql_get_user_with_account_locked:
            # 查询出错了, fallback 到不带 lock 信息的 sql
            query_result = self.query("mysql", sql_get_user_without_account_locked)
        if not query_result.error:
            db_users = query_result.rows
            # 获取用户权限信息
            rows = []
            for db_user in db_users:
                user_host = db_user[0]
                user_priv = self.query(
                    "mysql", "show grants for {};".format(user_host), close_conn=False
                ).rows
                row = {
                    "user_host": user_host,
                    "user": db_user[1],
                    "host": db_user[2],
                    "privileges": user_priv,
                    "saved": False,
                    "is_locked": (
                        db_user[3]
                        if support_account_lock and len(db_user) == 4
                        else None
                    ),
                }
                rows.append(row)
            query_result.rows = rows
        return query_result

    def create_instance_user(self, **kwargs):
        """实例账号管理功能，创建实例账号"""
        # escape
        user = self.escape_string(kwargs.get("user", ""))
        host = self.escape_string(kwargs.get("host", ""))
        password1 = self.escape_string(kwargs.get("password1", ""))
        remark = kwargs.get("remark", "")
        # 在一个事务内执行
        hosts = host.split("|")
        create_user_cmd = ""
        accounts = []
        for host in hosts:
            create_user_cmd += (
                f"create user '{user}'@'{host}' identified by '{password1}';"
            )
            accounts.append(
                {
                    "instance": self.instance,
                    "user": user,
                    "host": host,
                    "password": password1,
                    "remark": remark,
                }
            )
        exec_result = self.execute(db_name="mysql", sql=create_user_cmd)
        exec_result.rows = accounts
        return exec_result

    def drop_instance_user(self, user_host: str, **kwarg):
        """实例账号管理功能，删除实例账号"""
        # escape
        user_host = self.escape_string(user_host)
        return self.execute(db_name="mysql", sql=f"DROP USER {user_host};")

    def reset_instance_user_pwd(self, user_host: str, reset_pwd: str, **kwargs):
        """实例账号管理功能，重置实例账号密码"""
        # escape
        user_host = self.escape_string(user_host)
        reset_pwd = self.escape_string(reset_pwd)
        return self.execute(
            db_name="mysql", sql=f"ALTER USER {user_host} IDENTIFIED BY '{reset_pwd}';"
        )

    def get_all_columns_by_tb(self, db_name, tb_name, **kwargs):
        """获取所有字段, 返回一个ResultSet"""
        db_name = self.escape_string(db_name)
        tb_name = self.escape_string(tb_name)
        sql = f"""SELECT
            COLUMN_NAME,
            COLUMN_TYPE,
            CHARACTER_SET_NAME,
            IS_NULLABLE,
            COLUMN_KEY,
            EXTRA,
            COLUMN_COMMENT
        FROM
            information_schema.COLUMNS
        WHERE
            TABLE_SCHEMA = '{db_name}'
                AND TABLE_NAME = '{tb_name}'
        ORDER BY ORDINAL_POSITION;"""
        result = self.query(
            db_name=db_name,
            sql=sql,
            parameters=({"db_name": db_name, "tb_name": tb_name}),
        )
        column_list = [row[0] for row in result.rows]
        result.rows = column_list
        return result

    def describe_table(self, db_name, tb_name, **kwargs):
        """return ResultSet 类似查询"""
        tb_name = self.escape_string(tb_name)
        sql = f"show create table `{tb_name}`;"
        result = self.query(db_name=db_name, sql=sql)
        return result

    @staticmethod
    def result_set_binary_as_hex(result_set):
        """处理ResultSet，将binary处理成hex"""
        new_rows, hex_column_index = [], []
        for idx, _type in enumerate(result_set.column_type):
            if _type in ["TINY_BLOB", "MEDIUM_BLOB", "LONG_BLOB", "BLOB"]:
                hex_column_index.append(idx)
        if hex_column_index:
            for row in result_set.rows:
                row = list(row)
                for index in hex_column_index:
                    row[index] = row[index].hex() if row[index] else row[index]
                new_rows.append(row)
        result_set.rows = tuple(new_rows)
        return result_set

    def query(
        self,
        db_name=None,
        sql="",
        limit_num=0,
        close_conn=True,
        parameters=None,
        **kwargs,
    ):
        """返回 ResultSet"""
        result_set = ResultSet(full_sql=sql)
        max_execution_time = kwargs.get("max_execution_time", 0)
        cursorclass = kwargs.get("cursorclass") or MySQLdb.cursors.Cursor
        try:
            conn = self.get_connection(db_name=db_name)
            conn.autocommit(True)
            cursor = conn.cursor(cursorclass)
            try:
                if self.server_fork_type == MysqlForkType.MARIADB:
                    cursor.execute(
                        f"set session max_statement_time={max_execution_time / 1000};"
                    )
                else:
                    cursor.execute(
                        f"set session max_execution_time={max_execution_time};"
                    )
            except MySQLdb.OperationalError:
                pass
            effect_row = cursor.execute(sql, parameters)
            if int(limit_num) > 0:
                rows = cursor.fetchmany(size=int(limit_num))
            else:
                rows = cursor.fetchall()
            fields = cursor.description

            result_set.column_list = [i[0] for i in fields] if fields else []
            result_set.column_type = (
                [column_types_map.get(i[1], "") for i in fields] if fields else []
            )
            result_set.rows = rows
            result_set.affected_rows = effect_row
            if kwargs.get("binary_as_hex"):
                result_set = self.result_set_binary_as_hex(result_set)
        except Exception as e:
            logger.warning(
                f"{self.name}语句执行报错，语句：{sql}，错误信息{traceback.format_exc()}"
            )
            result_set.error = str(e)
        finally:
            if close_conn:
                self.close()
        return result_set

    def query_check(self, db_name=None, sql=""):
        # 查询语句的检查、注释去除、切分
        result = {"msg": "", "bad_query": False, "filtered_sql": sql, "has_star": False}
        # 删除注释语句，进行语法判断，执行第一条有效sql
        try:
            sql = sqlparse.format(sql, strip_comments=True)
            sql = sqlparse.split(sql)[0]
            result["filtered_sql"] = sql.strip()
        except IndexError:
            result["bad_query"] = True
            result["msg"] = "没有有效的SQL语句"
        if re.match(r"^select|^show|^explain", sql, re.I) is None:
            result["bad_query"] = True
            result["msg"] = "不支持的查询语法类型!"
        if "*" in sql:
            result["has_star"] = True
            result["msg"] = "SQL语句中含有 * "
        # select语句先使用Explain判断语法是否正确
        if re.match(r"^select", sql, re.I):
            explain_result = self.query(db_name=db_name, sql=f"explain {sql}")
            if explain_result.error:
                result["bad_query"] = True
                result["msg"] = explain_result.error
        # 不应该查看mysql.user表
        if re.match(
            ".*(\\s)+(mysql|`mysql`)(\\s)*\\.(\\s)*(user|`user`)((\\s)*|;).*",
            sql.lower().replace("\n", ""),
        ) or (
            db_name == "mysql"
            and re.match(
                ".*(\\s)+(user|`user`)((\\s)*|;).*", sql.lower().replace("\n", "")
            )
        ):
            result["bad_query"] = True
            result["msg"] = "您无权查看该表"

        return result

    def filter_sql(self, sql="", limit_num=0):
        # 对查询sql增加limit限制,limit n 或 limit n,n 或 limit n offset n统一改写成limit n
        sql = sql.rstrip(";").strip()
        if re.match(r"^select", sql, re.I):
            # LIMIT N
            limit_n = re.compile(r"limit\s+(\d+)\s*$", re.I)
            # LIMIT M OFFSET N
            limit_offset = re.compile(r"limit\s+(\d+)\s+offset\s+(\d+)\s*$", re.I)
            # LIMIT M,N
            offset_comma_limit = re.compile(r"limit\s+(\d+)\s*,\s*(\d+)\s*$", re.I)
            if limit_n.search(sql):
                sql_limit = limit_n.search(sql).group(1)
                limit_num = min(int(limit_num), int(sql_limit))
                sql = limit_n.sub(f"limit {limit_num};", sql)
            elif limit_offset.search(sql):
                sql_limit = limit_offset.search(sql).group(1)
                sql_offset = limit_offset.search(sql).group(2)
                limit_num = min(int(limit_num), int(sql_limit))
                sql = limit_offset.sub(f"limit {limit_num} offset {sql_offset};", sql)
            elif offset_comma_limit.search(sql):
                sql_offset = offset_comma_limit.search(sql).group(1)
                sql_limit = offset_comma_limit.search(sql).group(2)
                limit_num = min(int(limit_num), int(sql_limit))
                sql = offset_comma_limit.sub(f"limit {sql_offset},{limit_num};", sql)
            else:
                sql = f"{sql} limit {limit_num};"
        else:
            sql = f"{sql};"
        return sql

    def query_masking(self, db_name=None, sql="", resultset=None):
        """传入 sql语句, db名, 结果集,
        返回一个脱敏后的结果集"""
        # 仅对select语句脱敏
        if re.match(r"^select", sql, re.I):
            mask_result = data_masking(self.instance, db_name, sql, resultset)
        else:
            mask_result = resultset
        return mask_result

    def execute_check(self, db_name=None, sql=""):
        """上线单执行前的检查, 返回Review set"""
        # 进行Inception检查，获取检测结果
        try:
            check_result = self.inc_engine.execute_check(
                instance=self.instance, db_name=db_name, sql=sql
            )
        except Exception as e:
            logger.debug(
                f"{self.inc_engine.name}检测语句报错：错误信息{traceback.format_exc()}"
            )
            raise RuntimeError(
                f"{self.inc_engine.name}检测语句报错，请注意检查系统配置中{self.inc_engine.name}配置，错误信息：\n{e}"
            )

        # 判断Inception检测结果
        if check_result.error:
            logger.debug(
                f"{self.inc_engine.name}检测语句报错：错误信息{check_result.error}"
            )
            raise RuntimeError(
                f"{self.inc_engine.name}检测语句报错，错误信息：\n{check_result.error}"
            )

        # 禁用/高危语句检查
        critical_ddl_regex = self.config.get("critical_ddl_regex", "")
        ddl_dml_separation = self.config.get("ddl_dml_separation", False)
        p = re.compile(critical_ddl_regex)
        # 获取语句类型：DDL或者DML
        ddl_dml_flag = ""
        for row in check_result.rows:
            statement = row.sql
            # 去除注释
            statement = remove_comments(statement, db_type="mysql")
            # 获取提交类型
            syntax_type = get_syntax_type(statement, parser=False, db_type="mysql")
            # 禁用语句
            if re.match(r"^select", statement.lower()):
                check_result.error_count += 1
                row.stagestatus = "驳回不支持语句"
                row.errlevel = 2
                row.errormessage = "仅支持DML和DDL语句，查询语句请使用SQL查询功能！"
            # 高危语句
            elif critical_ddl_regex and p.match(statement.strip().lower()):
                check_result.error_count += 1
                row.stagestatus = "驳回高危SQL"
                row.errlevel = 2
                row.errormessage = "禁止提交匹配" + critical_ddl_regex + "条件的语句！"
            elif ddl_dml_separation and syntax_type in ("DDL", "DML"):
                if ddl_dml_flag == "":
                    ddl_dml_flag = syntax_type
                elif ddl_dml_flag != syntax_type:
                    check_result.error_count += 1
                    row.stagestatus = "驳回不支持语句"
                    row.errlevel = 2
                    row.errormessage = "DDL语句和DML语句不能同时执行！"
        return check_result

    def execute_workflow(self, workflow):
        """执行上线单，返回Review set"""
        # 判断实例是否只读
        read_only = self.query(sql="SELECT @@global.read_only;").rows[0][0]
        if read_only in (1, "ON"):
            result = ReviewSet(
                full_sql=workflow.sqlworkflowcontent.sql_content,
                rows=[
                    ReviewResult(
                        id=1,
                        errlevel=2,
                        stagestatus="Execute Failed",
                        errormessage="实例read_only=1，禁止执行变更语句!",
                        sql=workflow.sqlworkflowcontent.sql_content,
                    )
                ],
            )
            result.error = ("实例read_only=1，禁止执行变更语句!",)
            return result
        # TODO 原生执行
        # if workflow.is_manual == 1:
        #     return self.execute(db_name=workflow.db_name, sql=workflow.sqlworkflowcontent.sql_content)
        # inception执行
        return self.inc_engine.execute(workflow)

    def execute(self, db_name=None, sql="", close_conn=True, parameters=None):
        """原生执行语句"""
        result = ResultSet(full_sql=sql)
        conn = self.get_connection(db_name=db_name)
        try:
            cursor = conn.cursor()
            for statement in sqlparse.split(sql):
                cursor.execute(statement, parameters)
            conn.commit()
            cursor.close()
        except Exception as e:
            logger.warning(
                f"{self.name}语句执行报错，语句：{sql}，错误信息{traceback.format_exc()}"
            )
            result.error = str(e)
        if close_conn:
            self.close()
        return result

    def get_rollback(self, workflow):
        """通过inception获取回滚语句列表"""
        inception_engine = GoInceptionEngine()
        return inception_engine.get_rollback(workflow)

    def get_variables(self, variables=None):
        """获取实例参数"""
        if variables:
            variables = (
                "','".join(variables)
                if isinstance(variables, list)
                else "','".join(list(variables))
            )
            sql = f"""show global variables where variable_name in ('{variables}');"""
        else:
            sql = "show global variables;"
        return self.query(sql=sql)

    def set_variable(self, variable_name, variable_value):
        """修改实例参数值"""
        sql = f"""set global {variable_name}={variable_value};"""
        return self.query(sql=sql)

    def osc_control(self, **kwargs):
        """控制osc执行，获取进度、终止、暂停、恢复等
        get、kill、pause、resume
        """
        return self.inc_engine.osc_control(**kwargs)

    def processlist(
        self,
        command_type,
        base_sql="select id, user, host, db, command, time, state, ifnull(info,'') as info from information_schema.processlist",
        **kwargs,
    ):
        """获取连接信息"""
        # escape
        # CUSTOM-MODIFIED: 2026-10-30 @ mavis —— None 防护
        # 上游这里直接 escape_string(command_type)，command_type 缺失时
        # pymysql.escape_string(None) 抛 AttributeError -> 整个「进程状态」tab 500。
        # 浏览器正常会带这个参数，但手工构造请求就会踩到；这里兜一层。
        if command_type is None:
            command_type = ""
        command_type = self.escape_string(command_type)
        if not command_type:
            command_type = "Query"
        if command_type == "All":
            sql = base_sql + ";"
        elif command_type == "Not Sleep":
            sql = "{} where command<>'Sleep';".format(base_sql)
        else:
            sql = "{} where command= '{}';".format(base_sql, command_type)

        return self.query("information_schema", sql)

    def get_kill_command(self, thread_ids, thread_ids_check=True):
        """由传入的线程列表生成kill命令"""
        # 校验传参
        if thread_ids_check:
            if [i for i in thread_ids if not isinstance(i, int)]:
                return None
        sql = "select concat('kill ', id, ';') from information_schema.processlist where id in ({});".format(
            ",".join(str(tid) for tid in thread_ids)
        )
        all_kill_sql = self.query("information_schema", sql)
        kill_sql = ""
        for row in all_kill_sql.rows:
            kill_sql = kill_sql + row[0]

        return kill_sql

    def kill(self, thread_ids, thread_ids_check=True):
        """kill线程"""
        # 校验传参
        if thread_ids_check:
            if [i for i in thread_ids if not isinstance(i, int)]:
                return ResultSet(full_sql="")
        sql = "select concat('kill ', id, ';') from information_schema.processlist where id in ({});".format(
            ",".join(str(tid) for tid in thread_ids)
        )
        all_kill_sql = self.query("information_schema", sql)
        kill_sql = ""
        for row in all_kill_sql.rows:
            kill_sql = kill_sql + row[0]
        return self.execute("information_schema", kill_sql)

    def tablespace(self, offset=0, row_count=14, schema_search=""):
        """获取表空间信息"""
        search_condition = ""
        if schema_search:
            search_escaped = self.escape_string(schema_search)
            search_condition = " AND (table_schema LIKE '%{keyword}%' OR table_name LIKE '%{keyword}%')".format(
                keyword=search_escaped
            )
        sql = """
        SELECT
          table_schema AS table_schema,
          table_name AS table_name,
          engine AS engine,
          TRUNCATE((data_length+index_length+data_free)/1024/1024,2) AS total_size,
          table_rows AS table_rows,
          TRUNCATE(data_length/1024/1024,2) AS data_size,
          TRUNCATE(index_length/1024/1024,2) AS index_size,
          TRUNCATE(data_free/1024/1024,2) AS data_free,
          TRUNCATE(data_free/(data_length+index_length+data_free)*100,2) AS pct_free
        FROM information_schema.tables 
        WHERE table_schema NOT IN ('information_schema', 'performance_schema', 'mysql', 'test', 'sys'){search_condition}
          ORDER BY total_size DESC 
        LIMIT {},{};""".format(offset, row_count, search_condition=search_condition)
        return self.query("information_schema", sql)

    def tablespace_count(self, schema_search=""):
        """获取表空间数量"""
        search_condition = ""
        if schema_search:
            search_escaped = self.escape_string(schema_search)
            search_condition = " AND (table_schema LIKE '%{keyword}%' OR table_name LIKE '%{keyword}%')".format(
                keyword=search_escaped
            )
        sql = """
        SELECT count(*)
        FROM information_schema.tables 
        WHERE table_schema NOT IN ('information_schema', 'performance_schema', 'mysql', 'test', 'sys'){search_condition}""".format(
            search_condition=search_condition
        )
        return self.query("information_schema", sql)

    def trxandlocks(self):
        """获取锁等待信息"""
        server_version = self.server_version
        if server_version < (8, 0, 1):
            sql = """
                SELECT
                rtrx.`trx_state`                                                        AS "等待的状态",
                rtrx.`trx_started`                                                      AS "等待事务开始时间",
                rtrx.`trx_wait_started`                                                 AS "等待事务等待开始时间",
                lw.`requesting_trx_id`                                                  AS "等待事务ID",
                rtrx.trx_mysql_thread_id                                                AS "等待事务线程ID",
                rtrx.`trx_query`                                                        AS "等待事务的sql",
                CONCAT(rl.`lock_mode`, '-', rl.`lock_table`, '(', rl.`lock_index`, ')') AS "等待的表信息",
                rl.`lock_id`                                                            AS "等待的锁id",
                lw.`blocking_trx_id`                                                    AS "运行的事务id",
                trx.trx_mysql_thread_id                                                 AS "运行的事务线程id",
                CONCAT(l.`lock_mode`, '-', l.`lock_table`, '(', l.`lock_index`, ')')    AS "运行的表信息",
                l.lock_id                                                               AS "运行的锁id",
                trx.`trx_state`                                                         AS "运行事务的状态",
                trx.`trx_started`                                                       AS "运行事务的时间",
                trx.`trx_wait_started`                                                  AS "运行事务的等待开始时间",
                trx.`trx_query`                                                         AS "运行事务的sql"
                FROM information_schema.`INNODB_LOCKS` rl
                , information_schema.`INNODB_LOCKS` l
                , information_schema.`INNODB_LOCK_WAITS` lw
                , information_schema.`INNODB_TRX` rtrx
                , information_schema.`INNODB_TRX` trx
                WHERE rl.`lock_id` = lw.`requested_lock_id`
                    AND l.`lock_id` = lw.`blocking_lock_id`
                    AND lw.requesting_trx_id = rtrx.trx_id
                    AND lw.blocking_trx_id = trx.trx_id;"""

        else:
            sql = """
                SELECT
                rtrx.`trx_state`                                                           AS "等待的状态",
                rtrx.`trx_started`                                                         AS "等待事务开始时间",
                rtrx.`trx_wait_started`                                                    AS "等待事务等待开始时间",
                lw.`REQUESTING_ENGINE_TRANSACTION_ID`                                      AS "等待事务ID",
                rtrx.trx_mysql_thread_id                                                   AS "等待事务线程ID",
                rtrx.`trx_query`                                                           AS "等待事务的sql",
                CONCAT(rl.`lock_mode`, '-', rl.`OBJECT_SCHEMA`, '(', rl.`INDEX_NAME`, ')') AS "等待的表信息",
                rl.`ENGINE_LOCK_ID`                                                        AS "等待的锁id",
                lw.`BLOCKING_ENGINE_TRANSACTION_ID`                                        AS "运行的事务id",
                trx.trx_mysql_thread_id                                                    AS "运行的事务线程id",
                CONCAT(l.`lock_mode`, '-', l.`OBJECT_SCHEMA`, '(', l.`INDEX_NAME`, ')')    AS "运行的表信息",
                l.ENGINE_LOCK_ID                                                           AS "运行的锁id",
                trx.`trx_state`                                                            AS "运行事务的状态",
                trx.`trx_started`                                                          AS "运行事务的时间",
                trx.`trx_wait_started`                                                     AS "运行事务的等待开始时间",
                trx.`trx_query`                                                            AS "运行事务的sql"
                FROM performance_schema.`data_locks` rl
                , performance_schema.`data_locks` l
                , performance_schema.`data_lock_waits` lw
                , information_schema.`INNODB_TRX` rtrx
                , information_schema.`INNODB_TRX` trx
                WHERE rl.`ENGINE_LOCK_ID` = lw.`REQUESTING_ENGINE_LOCK_ID`
                    AND l.`ENGINE_LOCK_ID` = lw.`BLOCKING_ENGINE_LOCK_ID`
                    AND lw.REQUESTING_ENGINE_TRANSACTION_ID = rtrx.trx_id
                    AND lw.BLOCKING_ENGINE_TRANSACTION_ID = trx.trx_id;"""

        return self.query("information_schema", sql)

    ## CUSTOM-MODIFIED: 2026-10-30 @ mavis —— 「事务信息」tab 口径重写（对齐 DBA 日常事务查询）
    #
    # 上游原实现有三个缺陷，导致生产上「事务信息」tab 永远显示「没有找到数据」：
    #   1) 过滤条件 p.COMMAND = 'Sleep' 把「正在执行语句」的长事务整体排除 ——
    #      而 DBA 最该看的恰恰是这批（一条跑了几分钟的慢 SQL 正卡着行锁，别人全在等它）；
    #   2) 过滤条件 p.time 不是「事务已持续多久」，而是 information_schema.PROCESSLIST.time
    #      「连接处于当前状态的秒数」：Sleep 时=空闲秒数。长事务刚跑完一条语句进入 Sleep，
    #      p.time 立刻归零 → 长事务漏报；
    #   3) info 子查询硬编码在主 SQL 里（performance_schema.events_statements_history），
    #      账号缺 performance_schema 的 SELECT 权限时整条 SQL 报 1142，
    #      主查询本来能出的数据也一起没了（权限问题伪装成「没数据」）。
    #
    # 2026-10-30 第二轮（对齐 DBA 日常排查事务的字段口径）追加修正：
    #   A. 不再过滤 trx_state
    #      —— 「LOCK WAIT」（被行锁阻塞）的事务必须能看见，DBA 救火第一批要抓的就是它们。
    #         134 dev 实测：四现场里有 1 条 LOCK WAIT，被上一版 trx_state='RUNNING' 挡掉了。
    #   B. 不再强制 3 秒阈值，默认全量（min_duration=0）
    #      —— tab 叫「事务信息」不是「长事务」，阈值仍可按需传。
    #   C. JOIN 一律 LEFT JOIN（134 dev 实测 8.0 上与 INNER JOIN 行数完全一致，
    #      但 Daemon 线程实测没有 events_statements_current 行，LEFT JOIN 跨版本零风险）。
    #   D. performance_schema 的部分（timer_wait / sql_text / event_name / rows_examined /
    #      thread_os_id）仍然单独查询、单独降级，绝不能进主查询的 JOIN
    #      —— 无 performance_schema 权限时 JOIN 本身报 1142，整张表一起报废（根因 F）。
    #   E. INNODB_TRX 的列在 5.6/5.7/8.0 之间增删过（trx_weight 是 8.0 才有，
    #      trx_operation_state 是 5.7.5 才有），不靠版本号猜，运行时探测实际列。
    def get_long_transaction(self, thread_time=0, limit=500):
        """获取当前实例的事务列表（默认全量，按「事务已持续时长」降序）

        参数:
            thread_time: 事务最短已持续秒数，0 = 不限（全量）
            limit:      最多返回多少行（防止瞬时事务极多的实例把页面撑爆）

        返回列（information_schema 主查询，权限要求低）:
            trx_id / trx_mysql_thread_id / trx_started / trx_duration / trx_state /
            trx_operation_state / trx_wait_started / trx_query / trx_weight /
            trx_concurrency_tickets / trx_tables_locked / trx_rows_locked /
            trx_rows_modified / trx_is_read_only / trx_isolation_level /
            kill_cmd / user / host / db / command / thread_time

        返回列（performance_schema 补充查询，读不到时为空并给 warning）:
            thread_os_id / event_name / rows_examined / rows_affected /
            timer_wait_raw / timer_wait_sec / sql_text
        """
        min_duration = max(0, int(thread_time or 0))
        max_rows = max(1, int(limit or 500))

        avail = self._innodb_trx_columns()
        optional_cols = []
        for col in (
            "trx_operation_state",
            "trx_wait_started",
            "trx_weight",
            "trx_concurrency_tickets",
        ):
            if col in avail:
                optional_cols.append("trx.{}".format(col))
        optional_sql = "".join(c + ",\n            " for c in optional_cols)

        core_sql = """
        SELECT
            trx.trx_id,
            trx.trx_mysql_thread_id,
            trx.trx_started,
            TIMESTAMPDIFF(SECOND, trx.trx_started, NOW()) AS trx_duration,
            trx.trx_state,
            {optional}
            trx.trx_query,
            trx.trx_tables_locked,
            trx.trx_rows_locked,
            trx.trx_rows_modified,
            trx.trx_is_read_only,
            trx.trx_isolation_level,
            CONCAT('kill ', trx.trx_mysql_thread_id, ' ;') AS kill_cmd,
            p.user,
            p.host,
            p.db,
            p.command,
            p.time AS thread_time
        FROM information_schema.INNODB_TRX trx
        LEFT JOIN information_schema.PROCESSLIST p
            ON trx.trx_mysql_thread_id = p.id
        WHERE TIMESTAMPDIFF(SECOND, trx.trx_started, NOW()) >= {min_duration}
        ORDER BY trx_duration DESC
        LIMIT {limit};""".format(
            optional=optional_sql,
            min_duration=min_duration,
            limit=max_rows,
        )

        core_result = self.query("information_schema", core_sql)
        if core_result.error:
            # 主查询失败（典型：账号缺 PROCESS 权限）→ 原样透出，视图层做友好化
            return core_result

        rows = core_result.to_dict()
        detail_map, detail_warning = self._get_thread_statement_details(
            [r.get("trx_mysql_thread_id") for r in rows]
        )
        for r in rows:
            tid = r.get("trx_mysql_thread_id")
            detail = {}
            if tid is not None:
                try:
                    detail = detail_map.get(int(tid)) or {}
                except (TypeError, ValueError):
                    detail = {}
            r["thread_os_id"] = detail.get("thread_os_id")
            r["event_name"] = detail.get("event_name")
            r["rows_examined"] = detail.get("rows_examined")
            r["rows_affected"] = detail.get("rows_affected")
            r["timer_wait_raw"] = detail.get("timer_wait_raw")
            # Decimal 不能直接进 json.dumps（会被序列化成字符串，前端排序会按字典序排错）
            r["timer_wait_sec"] = _to_float(detail.get("timer_wait_sec"))
            r["sql_text"] = detail.get("sql_text") or ""
            # 兼容旧列名：info 一直等于「当前 / 最近一条语句」
            r["info"] = r["sql_text"]

        extra_cols = [
            "thread_os_id",
            "event_name",
            "rows_examined",
            "rows_affected",
            "timer_wait_raw",
            "timer_wait_sec",
            "sql_text",
        ]
        result = ResultSet(
            full_sql=core_sql,
            rows=rows,
            column_list=list(core_result.column_list) + extra_cols,
            column_type=list(core_result.column_type) + ["BIGINT"] * len(extra_cols),
        )
        if detail_warning:
            result.warning = detail_warning
        return result

    ## CUSTOM-MODIFIED: 2026-10-30 @ mavis —— 新增
    # INNODB_TRX 的列在 5.6 / 5.7 / 8.0 之间增删过（trx_weight 是 8.0 才有，
    # trx_operation_state 是 5.7.5 才有，trx_wait_started 是 8.0 才有）。
    # 凭版本号判断早晚会踩坑 —— 这里运行时探测真实存在的列，按需拼 SELECT 列表。
    # 探测失败时退回「所有版本都有的最小列集」：宁可少列，也不能让整条查询报 1054。
    def _innodb_trx_columns(self):
        """返回当前实例 INNODB_TRX 真实存在的列名集合（小写）"""
        if getattr(self, "_trx_cols_cache", None) is not None:
            return self._trx_cols_cache
        sql = (
            "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = 'information_schema' AND TABLE_NAME = 'INNODB_TRX'"
        )
        res = self.query("information_schema", sql)
        cols = set()
        if not res.error:
            for row in res.to_dict():
                name = row.get("COLUMN_NAME") if isinstance(row, dict) else None
                if name:
                    cols.add(str(name).lower())
        if not cols:
            cols = set(MINIMAL_TRX_COLUMNS)
        self._trx_cols_cache = cols
        return cols

    ## CUSTOM-MODIFIED: 2026-10-30 @ mavis —— 新增方法
    def _get_thread_statement_details(self, thread_ids):
        """取指定线程「当前 / 最近一条语句」的明细（performance_schema）

        独立于主查询单独执行：账号没有 performance_schema 的 SELECT 权限时，
        这里单独降级（返回空 + warning），而不是让整张事务表都查不出来。
        （把 performance_schema 放进主查询的 JOIN，权限不足时是整条 SQL 报 1142，
          不是「JOIN 出来是 NULL」，主表数据会一起陪葬。）

        返回: (detail_map, warning)
              detail_map = {thread_id: {thread_os_id, event_name, rows_examined,
                                       rows_affected, timer_wait_raw,
                                       timer_wait_sec, sql_text}}
        """
        clean_ids = []
        for tid in thread_ids or []:
            if tid is None:
                continue
            try:
                clean_ids.append(int(tid))
            except (TypeError, ValueError):
                continue
        if not clean_ids:
            return {}, ""

        ids = ",".join(str(i) for i in clean_ids)
        sql = """
        SELECT
            t.PROCESSLIST_ID AS pid,
            t.THREAD_OS_ID AS thread_os_id,
            esc.EVENT_NAME AS event_name,
            esc.ROWS_EXAMINED AS rows_examined,
            esc.ROWS_AFFECTED AS rows_affected,
            esc.TIMER_WAIT AS timer_wait_raw,
            esc.TIMER_WAIT / 1000000000000 AS timer_wait_sec,
            esc.SQL_TEXT AS sql_text
        FROM performance_schema.threads t
        LEFT JOIN performance_schema.events_statements_current esc
            ON esc.thread_id = t.thread_id
        WHERE t.PROCESSLIST_ID IN ({})""".format(ids)

        res = self.query("performance_schema", sql)
        if res.error:
            return {}, (
                "语句明细不可用：读取 performance_schema 失败"
                "（该实例账号可能缺少 performance_schema 的 SELECT 权限）：{}".format(res.error)
            )
        detail_map = {}
        for row in res.to_dict():
            pid = row.get("pid")
            if pid is None:
                continue
            try:
                detail_map[int(pid)] = row
            except (TypeError, ValueError):
                continue
        return detail_map, ""

    ## CUSTOM-MODIFIED: 2026-10-30 @ mavis —— 新增方法
    # 上游锁信息 tab 只查「锁等待」(data_lock_waits 的 INNER JOIN)，没有等待时必然 0 行，
    # 页面永远「没有找到数据」，用户既看不到实例上实际持有的锁，也无法区分
    # 「当前没有阻塞」与「查不出来」。这里补一个「已持有的锁」的独立查询。
    def held_locks(self):
        """获取当前已持有的锁（行锁 / 表锁）"""
        if self.server_version < (8, 0, 1):
            sql = """
                SELECT
                l.`LOCK_TABLE`            AS "锁的表",
                l.`LOCK_TYPE`             AS "锁类型",
                l.`LOCK_MODE`             AS "锁模式",
                l.`LOCK_STATUS`           AS "锁状态",
                l.`LOCK_DATA`             AS "锁定的数据",
                l.`OWNER_THREAD_ID`       AS "线程ID",
                l.`OWNER_TRANSACTION_ID`  AS "事务ID",
                trx.`trx_started`         AS "事务开始时间",
                trx.`trx_state`           AS "事务状态",
                trx.`trx_mysql_thread_id` AS "事务线程ID"
                FROM information_schema.`INNODB_LOCKS` l
                LEFT JOIN information_schema.`INNODB_TRX` trx
                    ON trx.trx_id = l.`OWNER_TRANSACTION_ID`
                ORDER BY l.`LOCK_TABLE`, l.`LOCK_ID`;"""
        else:
            sql = """
                SELECT
                dl.`OBJECT_SCHEMA`         AS "锁的库",
                dl.`OBJECT_NAME`           AS "锁的表",
                dl.`INDEX_NAME`            AS "锁的索引",
                dl.`LOCK_TYPE`             AS "锁类型",
                dl.`LOCK_MODE`             AS "锁模式",
                dl.`LOCK_STATUS`           AS "锁状态",
                dl.`LOCK_DATA`             AS "锁定的数据",
                dl.`ENGINE_TRANSACTION_ID` AS "事务ID",
                trx.`trx_started`          AS "事务开始时间",
                trx.`trx_state`            AS "事务状态",
                trx.`trx_mysql_thread_id`  AS "事务线程ID"
                FROM performance_schema.`data_locks` dl
                LEFT JOIN information_schema.`INNODB_TRX` trx
                    ON trx.trx_id = dl.`ENGINE_TRANSACTION_ID`
                ORDER BY dl.`OBJECT_SCHEMA`, dl.`OBJECT_NAME`, dl.`LOCK_STATUS`;"""

        return self.query("information_schema", sql)

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn = None
