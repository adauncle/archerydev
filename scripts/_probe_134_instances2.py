"""134 dev 只读探查: 实例列表 + 可用库 (为 E2E 选落点)"""
import json

from sql.models import Instance

out = {"instances": []}
for i in Instance.objects.all().order_by("id")[:8]:
    out["instances"].append({
        "id": i.id, "name": i.instance_name, "type": i.type,
        "db_type": i.db_type, "host": i.host, "port": i.port,
    })

from django.db import connection

with connection.cursor() as c:
    c.execute("SHOW DATABASES")
    out["databases"] = [str(r[0]) for r in c.fetchall()]

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
