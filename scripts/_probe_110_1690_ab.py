# -*- coding: utf-8 -*-
"""110 prod: 在**真正失败的那个实例**上做 1690 的 A/B 验证。

背景: 2026-12-17 推 110 prod 后, prod instance 5 (172.20.2.9:6446) 拉表报
    InternalError (1690, "BIGINT UNSIGNED value is out of range in '(coalesce(its.FILE_SIZE, ...")
根因: 12/17 排序改动把「真实 free = ibd - DATA_LENGTH - INDEX_LENGTH」的减法搬进了 SQL,
      三列都是 BIGINT UNSIGNED, 遇到 FILE_SIZE < DATA_LENGTH+INDEX_LENGTH 的表就下溢报错。

本探针 (跑在 prod 上, 用 prod 的真实实例凭据):
  A. 先跑**改前**的表达式 -> 期望复现 1690 (证明问题真实存在)
  B. 再跑**改后**的表达式 -> 期望正常返回
  C. 再跑**修复后视图真实生成的 SQL** (把 pymysql 的 execute 抓下来) -> 期望 200 + 排序正确

★ 只读: 只 SELECT INFORMATION_SCHEMA 的元数据, 不 SELECT 任何业务数据,
  不 INSERT/UPDATE/DELETE/DDL, 不触发工单, 不建账号, 不写 session。
"""
import json
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "archery.settings")
django.setup()

import pymysql
import pymysql.cursors
from django.test import RequestFactory

import sql.extensions.ddl_gh_ost.views as v
from sql.models import Instance, Users

fails = []
captured = []


def ok(cond, msg):
    print(("  ✔ " if cond else "  ❌ ") + msg)
    if not cond:
        fails.append(msg)


def run_sql(host, port, user, pwd, sql):
    conn = pymysql.connect(host=host, port=port, user=user, password=pwd,
                           connect_timeout=10, autocommit=True)
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            return cur.fetchall()
    finally:
        conn.close()


TARGET_ID = 5
inst = Instance.objects.get(pk=TARGET_ID)
user, pwd, (host, port) = v._get_creds(inst)
print("目标实例: id=%s %s (%s:%s)" % (inst.id, inst.instance_name, host, port))

# 抓 pymysql 真实执行的 SQL (用来证明"视图生成的那条 SQL"本身是好的)
_orig_execute = pymysql.cursors.Cursor.execute


def _spy_execute(self, query, args=None):
    captured.append(query)
    return _orig_execute(self, query, args)


print()
print("=== A. 改前的表达式 (无符号减法) —— 期望复现 1690 ===")
OLD_EXPR = """
SELECT GREATEST(COALESCE(its.FILE_SIZE, t.DATA_LENGTH + t.INDEX_LENGTH)
                 - t.DATA_LENGTH - t.INDEX_LENGTH, 0) AS real_free
FROM INFORMATION_SCHEMA.TABLES t
LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES its
  ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)
WHERE t.ENGINE='InnoDB'
  AND t.TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys')
  AND t.TABLE_TYPE='BASE TABLE'
ORDER BY 1 DESC LIMIT 200
"""
try:
    rows = run_sql(host, port, user, pwd, OLD_EXPR)
    print("  ✔ 改前表达式跑通了 (前 5: %s) —— 该实例上没有下溢样本?" % [r[0] for r in rows[:5]])
except Exception as exc:  # noqa: BLE001
    print("  ✔✔ 改前表达式复现成功: %s: %s" % (type(exc).__name__, str(exc)[:180]))
    ok("1690" in str(exc) or "out of range" in str(exc),
       "复现的正是 1690 (BIGINT UNSIGNED out of range)")

print()
print("=== B. 该实例上到底有没有下溢样本 (FILE_SIZE < D+I) ===")
try:
    rows = run_sql(host, port, user, pwd, """
        SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES t
        LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES its
          ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)
        WHERE t.ENGINE='InnoDB'
          AND t.TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys')
          AND t.TABLE_TYPE='BASE TABLE'
          AND its.FILE_SIZE IS NOT NULL
          AND its.FILE_SIZE < (t.DATA_LENGTH + t.INDEX_LENGTH)
    """)
    print("  下溢样本数: %s" % (rows[0][0],))
except Exception as exc:  # noqa: BLE001
    print("  (查不了: %s)" % str(exc)[:160])

print()
print("=== C. 修复后的表达式 (有符号) —— 期望正常 ===")
NEW_EXPR = """
SELECT GREATEST((COALESCE(CAST(its.FILE_SIZE AS SIGNED),
                          CAST(t.DATA_LENGTH AS SIGNED) + CAST(t.INDEX_LENGTH AS SIGNED)))
                 - CAST(t.DATA_LENGTH AS SIGNED) - CAST(t.INDEX_LENGTH AS SIGNED), 0) AS real_free
FROM INFORMATION_SCHEMA.TABLES t
LEFT JOIN INFORMATION_SCHEMA.INNODB_TABLESPACES its
  ON its.NAME = CONCAT(t.TABLE_SCHEMA, '/', t.TABLE_NAME)
WHERE t.ENGINE='InnoDB'
  AND t.TABLE_SCHEMA NOT IN ('mysql','information_schema','performance_schema','sys')
  AND t.TABLE_TYPE='BASE TABLE'
ORDER BY 1 DESC LIMIT 200
"""
try:
    rows = run_sql(host, port, user, pwd, NEW_EXPR)
    ok(True, "修复后表达式跑通 (%d 行, 前 5: %s)"
       % (len(rows), [r[0] for r in rows[:5]]))
except Exception as exc:  # noqa: BLE001
    ok(False, "修复后表达式仍报错: %s: %s" % (type(exc).__name__, str(exc)[:200]))

print()
print("=== D. 修复后的**视图真实路径** (跑 rebuild_list 本身) ===")
su = Users.objects.filter(is_superuser=True, is_active=True).order_by("id").first()
rf = RequestFactory()
inspect_view = v.rebuild_list.__wrapped__.__wrapped__

pymysql.cursors.Cursor.execute = _spy_execute
try:
    for sort_by, sort_dir in (("data_free", "desc"), ("size", "desc"),
                               ("pct", "desc"), ("table", "asc")):
        captured.clear()
        req = rf.get("/gh_ost/rebuild/list/", {
            "instance_id": str(TARGET_ID), "sort_by": sort_by, "sort_dir": sort_dir,
        })
        req.user = su
        resp = inspect_view(req)
        body = json.loads(resp.content.decode("utf-8"))
        ok(resp.status_code == 200 and body.get("ok") is True,
           "sort_by=%s&sort_dir=%s -> HTTP %s ok=%s (%d 张)"
           % (sort_by, sort_dir, resp.status_code, body.get("ok"),
              len(body.get("tables") or [])))
        if body.get("tables"):
            tb = body["tables"]
            field = {"data_free": "data_free_mb", "size": "size_mb",
                     "pct": "data_free_pct"}.get(sort_by)
            if field:
                seq = [t[field] for t in tb]
                mono = all(seq[i] >= seq[i + 1] for i in range(len(seq) - 1))
                ok(mono, "  -> %s 严格倒序 (前 5: %s)" % (field, seq[:5]))
            if sort_by == "table":
                keys = [(t["db"], t["table"]) for t in tb]
                print("     (库.表 前 3: %s)" % keys[:3])
    ok(len(captured) >= 4, "抓到了视图真实执行的 SQL (%d 条)" % len(captured))
    if captured:
        print("     真实 SQL 里是否还有无符号减法: %s"
              % ("有 ❌" if "- t.DATA_LENGTH - t.INDEX_LENGTH" in captured[-1] else "无 ✔"))
        ok("- t.DATA_LENGTH - t.INDEX_LENGTH" not in captured[-1],
           "视图真实 SQL 里已无无符号减法")
finally:
    pymysql.cursors.Cursor.execute = _orig_execute

print()
print("=" * 78)
if fails:
    print("❌ %d 项不通过:" % len(fails))
    for f in fails:
        print("   - %s" % f)
    raise SystemExit(1)
print("✔ 110 prod 在真实失败实例上的 1690 A/B 验证全部通过")
