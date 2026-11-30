"""探查 MySQL 版本 + dbops 的 connection_control 限额 (只读)"""
import json
from django.db import connection

out = {}
with connection.cursor() as c:
    c.execute("SELECT VERSION()")
    out["version"] = str(c.fetchone()[0])
    try:
        c.execute("SHOW PLUGINS")
        out["connection_control_plugin"] = [str(x) for x in c.fetchall()
                                            if "connection_control" in str(x[1]).lower()]
    except Exception as exc:
        out["plugin_err"] = str(exc)[:200]
    for label, sql in [
        ("ua_cols", "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema='information_schema' AND table_name='USER_ATTRIBUTES'"),
        ("ua_rows", "SELECT * FROM information_schema.USER_ATTRIBUTES WHERE USER='dbops'"),
        ("all_users_limit", "SELECT user, host, max_user_connections FROM mysql.user "
                            "WHERE max_user_connections <> 0"),
    ]:
        try:
            c.execute(sql)
            out[label] = [[str(x) for x in row] for row in c.fetchall()]
        except Exception as exc:
            out[label + "_err"] = str(exc)[:300]

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
