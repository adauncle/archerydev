"""探查 134 dev MySQL 连接数 / connection_control 限制 (只读)"""
import json
from django.db import connection

out = {}
with connection.cursor() as c:
    c.execute("SELECT user, host, db, command, state, COUNT(*) FROM information_schema.PROCESSLIST GROUP BY user, host, db, command, state")
    out["by_user"] = [[str(x) for x in row] for row in c.fetchall()]
    c.execute("SHOW VARIABLES LIKE 'connection_control%'")
    out["conn_control_vars"] = [[str(x) for x in row] for row in c.fetchall()]
    c.execute("SHOW VARIABLES LIKE 'max_user_connections'")
    out["max_user_connections"] = [[str(x) for x in row] for row in c.fetchall()]
    c.execute("SHOW STATUS LIKE 'Connection_control%'")
    out["conn_control_status"] = [[str(x) for x in row] for row in c.fetchall()]
    c.execute("SHOW STATUS LIKE 'Max_used_connections'")
    out["max_used_connections"] = [[str(x) for x in row] for row in c.fetchall()]
    c.execute("SHOW STATUS LIKE 'Threads_connected'")
    out["threads_connected"] = [[str(x) for x in row] for row in c.fetchall()]

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
