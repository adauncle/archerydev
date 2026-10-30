# -*- coding: utf-8 -*-
"""134 dev 真跑：「事务信息」tab 三口径对照 + 字段落地验证。

三方对比（同一时刻、同一实例、同一份现场）：
  [日常]  DBA 日常语句（INNER JOIN，不过滤 trx_state，ORDER BY timer_wait DESC）
  [旧版]  上一轮已发布口径（trx_state='RUNNING' AND 已持续 > 3 秒）
  [新版]  本轮 get_long_transaction()（默认全量，不过滤 trx_state，按已持续时长降序）

用法（必须先跑 _dd_hold.py 造出现场）：
    cd /opt/archery/prod && PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell \
        < /tmp/_dd_trx_align.py
    # 输出在 /tmp/_trx_abc_out.json

预期（旧版会漏掉 LOCK WAIT 那条，新版不会）：
    counts.daily_inner_join == counts.new  且  counts.old < counts.new
    missing_in_old_vs_daily == [被阻塞事务的线程号]
"""
import io
import json
import logging

logging.disable(logging.CRITICAL)

from sql.models import Instance
from sql.engines import get_engine

OUT = io.open("/tmp/_trx_abc_out.json", "w", encoding="utf-8")
out = {}

inst = Instance.objects.get(id=1)
eng = get_engine(instance=inst)

# ---------------------------------------------------------------- 1. 日常口径
DAILY_SQL = """
SELECT
    it.trx_mysql_thread_id AS tid,
    it.trx_state,
    it.trx_operation_state,
    CURRENT_TIMESTAMP - it.trx_started AS RUN_TIME,
    CONCAT ('kill ', it.trx_mysql_thread_id, " ;") as Killtrx,
    t.THREAD_OS_ID as 'OS线程号',
    esc.ROWS_EXAMINED, esc.sql_text,
    it.trx_weight, it.trx_concurrency_tickets,
    esc.event_name, it.trx_query,
    esc.timer_wait / 1000000000000 AS timer_wait_sec
FROM
    information_schema.INNODB_TRX it,
    PERFORMANCE_SCHEMA.events_statements_current esc,
    PERFORMANCE_SCHEMA.threads t,
    information_schema.PROCESSLIST p
WHERE it.trx_mysql_thread_id = t.processlist_id
    AND it.trx_mysql_thread_id = p.id
    AND esc.thread_id = t.thread_id
ORDER BY esc.timer_wait desc;
"""

# ---------------------------------------------------------------- 2. 旧版已发布口径
OLD_SQL = """
SELECT
    trx.trx_started,
    TIMESTAMPDIFF(SECOND, trx.trx_started, NOW()) AS trx_duration,
    trx.trx_state,
    trx.trx_operation_state,
    trx.trx_mysql_thread_id,
    trx.trx_tables_locked,
    trx.trx_rows_locked,
    trx.trx_rows_modified,
    trx.trx_is_read_only,
    trx.trx_isolation_level,
    p.user,
    p.host,
    p.db,
    p.command,
    p.time AS thread_time
FROM information_schema.INNODB_TRX trx
LEFT JOIN information_schema.PROCESSLIST p
    ON trx.trx_mysql_thread_id = p.id
WHERE trx.trx_state = 'RUNNING'
  AND TIMESTAMPDIFF(SECOND, trx.trx_started, NOW()) > 3
ORDER BY trx_duration DESC;
"""


def run(sql):
    r = eng.query("information_schema", sql)
    if r.error:
        return {"error": r.error}
    return r.to_dict()


daily = run(DAILY_SQL)
old = run(OLD_SQL)

# ---------------------------------------------------------------- 3. 新版口径
new_res = eng.get_long_transaction()
out["new_error"] = new_res.error
out["new_warning"] = getattr(new_res, "warning", None)
new = new_res.to_dict() if not new_res.error else []

daily_tids = sorted(r.get("tid") for r in daily) if isinstance(daily, list) else []
old_tids = sorted(r.get("trx_mysql_thread_id") for r in old) if isinstance(old, list) else []
new_tids = sorted(r.get("trx_mysql_thread_id") for r in new)

out["counts"] = {
    "daily_inner_join": len(daily) if isinstance(daily, list) else daily,
    "old_published": len(old) if isinstance(old, list) else old,
    "new": len(new),
}
out["tids"] = {"daily": daily_tids, "old": old_tids, "new": new_tids}
out["new_has_lock_wait"] = [
    r.get("trx_mysql_thread_id") for r in new if r.get("trx_state") == "LOCK WAIT"
]
out["old_has_lock_wait"] = [
    r.get("trx_mysql_thread_id") for r in old if r.get("trx_state") == "LOCK WAIT"
]
out["missing_in_new_vs_daily"] = sorted(set(daily_tids) - set(new_tids))
out["missing_in_old_vs_daily"] = sorted(set(daily_tids) - set(old_tids))

# ---------------------------------------------------------------- 4. 新版每行的完整字段
out["new_rows"] = new

# ---------------------------------------------------------------- 5. 阈值参数生效
r3 = eng.get_long_transaction(thread_time=60)
out["threshold_60_count"] = len(r3.to_dict()) if not r3.error else r3.error
r4 = eng.get_long_transaction(limit=2)
out["limit_2_count"] = len(r4.to_dict()) if not r4.error else r4.error

# ---------------------------------------------------------------- 6. 字段类型核对（timer_wait 必须是数字）
for r in new:
    out.setdefault("types", {})[str(r.get("trx_mysql_thread_id"))] = {
        "timer_wait_sec": type(r.get("timer_wait_sec")).__name__,
        "timer_wait_sec_value": r.get("timer_wait_sec"),
        "trx_weight": r.get("trx_weight"),
        "event_name": r.get("event_name"),
        "rows_examined": r.get("rows_examined"),
        "thread_os_id": r.get("thread_os_id"),
        "kill_cmd": r.get("kill_cmd"),
        "sql_text_head": str(r.get("sql_text"))[:60],
        "trx_query_head": str(r.get("trx_query"))[:60],
    }

# ---------------------------------------------------------------- 7. 锁等待现场对照
out["lock_waits"] = run("""
SELECT dlw.REQUESTING_ENGINE_TRANSACTION_ID AS req_trx,
       dlw.BLOCKING_ENGINE_TRANSACTION_ID AS blk_trx,
       dl.OBJECT_SCHEMA, dl.OBJECT_NAME, dl.LOCK_MODE, dl.LOCK_STATUS
FROM performance_schema.data_lock_waits dlw
LEFT JOIN performance_schema.data_locks dl ON dl.ENGINE_LOCK_ID = dlw.REQUESTING_ENGINE_LOCK_ID
""")

text = json.dumps(out, ensure_ascii=False, default=str, indent=2)
OUT.write(text)
OUT.close()
print("###JSON_START###")
print(text)
print("###JSON_END###")
