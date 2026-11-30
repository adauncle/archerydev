"""探查 dbops 的 connection_control 限额来源 (只读)"""
import json
from django.db import connection

out = {}
with connection.cursor() as c:
    for label, sql in [
        ("user_attributes", "SELECT user, host, JSON_EXTRACT(attributes,'$.max_user_connections') "
                            "FROM information_schema.USER_ATTRIBUTES WHERE user='dbops'"),
        ("roles", "SELECT r.role, r.default_role_host, JSON_EXTRACT(r.mysql_default_roles,'$.max_user_connections') "
                  "FROM mysql.role_edges re JOIN mysql.role r ON r.role_name=re.role "
                  "JOIN information_schema.applicable_roles ar "
                  "ON ar.role_name=re.role AND ar.user='dbops' LIMIT 10"),
        ("role_names", "SELECT DISTINCT role_name FROM information_schema.applicable_roles "
                       "WHERE user='dbops' AND is_grantable='NO'"),
    ]:
        try:
            c.execute(sql)
            out[label] = [[str(x) for x in row] for row in c.fetchall()]
        except Exception as exc:
            out[label + "_err"] = str(exc)[:300]

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
