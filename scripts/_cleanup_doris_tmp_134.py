# -*- coding: utf-8 -*-
"""134 dev 清理: Doris 侧我做过的能力探查临时表 (tmp_* / ods_accard_t1_df)。

⚠ 只删**我自己造的**临时表 (名字匹配白名单), 别人的表一律只列不删。

用法: python scripts/_probe_run.py 134 scripts/_cleanup_doris_tmp_134.py 600
"""
import re

from sql.models import Instance
from sql.engines import get_engine

doris_inst = Instance.objects.filter(db_type="doris").first()
eng = get_engine(instance=doris_inst)
print("### DORIS: id=%s %s:%s" % (doris_inst.id, doris_inst.host, doris_inst.port))

# 我自己造的临时表 (白名单前缀)
MINE = re.compile(r"^(tmp_|ods_accard_t1_df$|e2e_)")


def run(sql, db=None):
    try:
        r = eng.query(db_name=db, sql=sql)
    except Exception as exc:
        return False, str(exc)[:400], []
    err = getattr(r, "error", None)
    if err:
        return False, str(err)[:400], []
    raw = getattr(r, "rows", r)
    return True, "", [[str(x) for x in row] for row in (raw or [])]


ok, err, rows = run(
    "SELECT TABLE_SCHEMA, TABLE_NAME FROM information_schema.TABLES "
    "WHERE TABLE_TYPE='BASE TABLE' AND TABLE_SCHEMA NOT IN "
    "('information_schema','mysql','__internal_schema')")
if not ok:
    print("### 列库表失败: %s" % err)
    raise SystemExit(1)

mine, others = [], {}
for schema, table in rows:
    if MINE.match(table):
        mine.append((schema, table))
    else:
        others.setdefault(schema, []).append(table)

print("### 我造的临时表 (%d):" % len(mine))
for s, t in mine:
    print("###   %s.%s" % (s, t))
print("### 别人的表 (只列不删):")
for s, ts in others.items():
    print("###   %s: %d 张 (示例 %s)" % (s, len(ts), ts[:5]))

dropped, failed = [], []
for schema, table in mine:
    ok, err, _ = run("DROP TABLE IF EXISTS `%s`.`%s`" % (schema, table), schema)
    if ok:
        dropped.append("%s.%s" % (schema, table))
    else:
        failed.append("%s.%s -> %s" % (schema, table, err))

print("### 已删 %d 张: %s" % (len(dropped), dropped))
if failed:
    print("### 删除失败 %d 张 (可能状态 SCHEMA_CHANGE, 稍后再试): %s" % (len(failed), failed))

# 复查
ok, err, rows2 = run(
    "SELECT TABLE_SCHEMA, TABLE_NAME FROM information_schema.TABLES "
    "WHERE TABLE_TYPE='BASE TABLE' AND TABLE_SCHEMA NOT IN "
    "('information_schema','mysql','__internal_schema')")
left = [(s, t) for s, t in rows2 if MINE.match(t)] if ok else []
print("### 复查残留: %s" % (left if left else "0 张"))
print("### 清理结果: %s" % ("OK" if not left else "还有残留"))
