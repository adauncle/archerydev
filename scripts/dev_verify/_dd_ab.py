# -*- coding: UTF-8 -*-
"""134 dev 真跑 A/B 对照：同一份现场数据，旧口径 vs 新口径。

直接跑两条 SQL（不经过视图），证明：
  - 旧口径 (COMMAND='Sleep' AND p.time>3) 在「正在执行语句的长事务」上返回 0 行
  - 新口径 (按事务已持续秒数) 返回全部长事务
  - 锁等待：旧口径 INNER JOIN waits 能抓到真实等待；持有锁数单独统计
"""
import io
import logging

logging.disable(logging.CRITICAL)

from sql.models import Instance
from sql.engines import get_engine

OUT = io.open("/tmp/_dd_ab_out.txt", "w", encoding="utf-8")


def w(s=""):
    OUT.write(str(s) + "\n")


inst = Instance.objects.get(id=1)
eng = get_engine(instance=inst)

OLD_SQL = """
select trx.trx_started, trx.trx_state, trx.trx_operation_state, trx.trx_mysql_thread_id,
       p.user, p.host, p.db,
       TO_SECONDS(NOW()) - TO_SECONDS(trx.trx_started) trx_idle_time,
       p.time thread_time, p.command
FROM information_schema.INNODB_TRX trx
INNER JOIN information_schema.PROCESSLIST p
ON trx.trx_mysql_thread_id = p.id
WHERE trx.trx_state = 'RUNNING'
AND p.COMMAND = 'Sleep'
AND p.time > 3
ORDER BY trx.trx_started ASC;
"""

w("=" * 78)
w("A/B 对照 —— 同一时刻同一实例的长事务，两种口径")
w("=" * 78)

r = eng.query("information_schema", OLD_SQL)
w("")
w("[旧口径] 上游原 SQL (COMMAND='Sleep' AND p.time > 3)")
w("  error = %s" % r.error)
w("  行数  = %s" % (len(r.rows) if not r.error else "N/A"))
for row in (r.rows if not r.error else []):
    w("    %s" % (row,))

r2 = eng.get_long_transaction()
w("")
w("[新口径] 修复后 get_long_transaction()")
w("  error   = %s" % r2.error)
w("  warning = %s" % getattr(r2, "warning", None))
rows = r2.to_dict()
w("  行数    = %s" % len(rows))
for row in rows:
    w("    trx_started=%s trx_duration=%ss command=%-5s thread_time=%ss user=%s db=%s"
      % (row.get("trx_started"), row.get("trx_duration"), row.get("command"),
         row.get("thread_time"), row.get("user"), row.get("db")))
    w("       info = %s" % str(row.get("info"))[:120])

w("")
w("=" * 78)
w("锁等待 / 已持有的锁")
w("=" * 78)
r3 = eng.trxandlocks()
w("")
w("[锁等待] trxandlocks()  error=%s 行数=%s" % (r3.error, len(r3.rows)))
for row in (r3.rows if not r3.error else []):
    w("    %s" % (row,))

r4 = eng.held_locks()
w("")
w("[已持有] held_locks()   error=%s 行数=%s" % (r4.error, len(r4.rows)))
for row in (r4.to_dict() if not r4.error else []):
    w("    %s" % (row,))

w("")
w("[裸计数] data_locks=%s  data_lock_waits=%s"
  % (eng.query("information_schema", "select count(*) from performance_schema.data_locks").rows,
     eng.query("information_schema", "select count(*) from performance_schema.data_lock_waits").rows))

OUT.close()
print("AB DONE")
