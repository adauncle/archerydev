"""134 dev: 看真实库里 sync_note 列的实际定义 (给测试库补列时照抄)"""
import json

from django.db import connection

out = {}
with connection.cursor() as cur:
    cur.execute("SHOW CREATE TABLE ext_ddl_sync_history")
    row = cur.fetchone()
out["show_create"] = row[1] if row else ""

with connection.cursor() as cur:
    cur.execute("SELECT VERSION()")
    out["version"] = cur.fetchone()[0]

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
