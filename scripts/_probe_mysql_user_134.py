"""探查 dbops 用户的 per-user 连接上限与当前占用 (只读)"""
import json
from django.db import connection

out = {}
with connection.cursor() as c:
    try:
        c.execute("SELECT user, host, max_user_connections FROM mysql.user WHERE user='dbops'")
        out["mysql_user_limit"] = [[str(x) for x in row] for row in c.fetchall()]
    except Exception as exc:
        out["mysql_user_limit_err"] = str(exc)[:300]
    try:
        c.execute("SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE user='dbops'")
        out["dbops_conn_count"] = str(c.fetchone()[0])
    except Exception as exc:
        out["dbops_conn_count_err"] = str(exc)[:200]
    try:
        c.execute("SHOW CREATE USER 'dbops'@'%'")
        out["create_user"] = str(c.fetchone()[1])[:500]
    except Exception as exc:
        out["create_user_err"] = str(exc)[:200]
    try:
        c.execute("SELECT id, user, host, db, command, state, time FROM information_schema.PROCESSLIST WHERE user='dbops' ORDER BY time DESC")
        out["dbops_conns"] = [[str(x) for x in row] for row in c.fetchall()]
    except Exception as exc:
        out["dbops_conns_err"] = str(exc)[:200]

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
