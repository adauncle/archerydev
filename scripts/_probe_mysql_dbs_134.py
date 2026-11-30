"""列出 134 dev MySQL 的库 + dbops 权限 (只读)"""
import json
from django.db import connection

out = {}
with connection.cursor() as c:
    c.execute("SHOW DATABASES")
    out["databases"] = [str(r[0]) for r in c.fetchall()]
    for label, sql in [
        ("dbops_grants", "SHOW GRANTS FOR CURRENT_USER"),
        ("privs", "SELECT PRIVILEGE_TYPE FROM information_schema.USER_PRIVILEGES WHERE GRANTEE LIKE 'dbops'"),
    ]:
        try:
            c.execute(sql)
            out[label] = [[str(x) for x in row] for row in c.fetchall()]
        except Exception as exc:
            out[label + "_err"] = str(exc)[:300]

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
