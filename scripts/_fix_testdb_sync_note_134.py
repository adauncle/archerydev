"""134 dev: 找 pytest 复用的测试库, 并给 ext_ddl_sync_history 补 sync_note 列

背景: pytest 用 --reuse-db 复用旧测试库, 模型加了新字段后旧库不会自动加列
      -> "Unknown column 'sync_note' in 'field list'"。
处理: 只对**测试库**补列 (业务库已由 manage.py migrate 0007 处理过)。
"""
import json

from django.db import connection

out = {}

with connection.cursor() as cur:
    cur.execute("SHOW DATABASES")
    dbs = [r[0] for r in cur.fetchall()]
out["databases"] = dbs

test_dbs = [d for d in dbs if d.startswith("test")]
out["test_dbs"] = test_dbs

# 逐个测试库看 ext_ddl_sync_history 有没有 sync_note
for db in test_dbs:
    try:
        with connection.cursor() as cur:
            cur.execute("USE `%s`" % db)
            cur.execute("SHOW COLUMNS FROM ext_ddl_sync_history")
            cols = [r[0] for r in cur.fetchall()]
        out.setdefault("cols", {})[db] = cols
        if "sync_note" not in cols:
            with connection.cursor() as cur:
                cur.execute("USE `%s`" % db)
                # 照抄 Django 生成的真实定义 (MySQL 的 TEXT 不能带 DEFAULT)
                cur.execute(
                    "ALTER TABLE ext_ddl_sync_history "
                    "ADD COLUMN sync_note longtext COLLATE utf8mb4_unicode_ci NOT NULL"
                )
            out.setdefault("added", []).append(db)
        else:
            out.setdefault("already", []).append(db)
    except Exception as exc:
        out.setdefault("errors", {})[db] = str(exc)[:200]

# 回到默认库
with connection.cursor() as cur:
    cur.execute("USE `%s`" % connection.settings_dict["NAME"])

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
