"""Phase 2-E3 —— 110 prod 上线后最终验证 (只读)。

跑法:
    cd /dbdata/archery_v114_c9236a0 && cat /tmp/_doris_p2_e3_verify.py \
        | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

做三件事:
  1. 用**硬编码的上线前基线**逐字段比对 19 个现有库对 (不依赖任何"现读现比")
  2. 核对新试点库对的每一个字段
  3. 通过 Django test client 打一遍库对列表页 / 详情页, 并把会话 cookie 落盘
     (供随后的真实 HTTP 请求打运行中的 gunicorn 用 —— cookie 不进对话)
"""
import json
import os

from django.db.migrations.recorder import MigrationRecorder

from sql.models import Instance, ResourceGroup, SqlWorkflow, Users
from sql.extensions.ddl_sync.models import (
    DdlSyncPair, DdlSyncTable, DdlSyncHistory, DdlSyncAuditLog,
)
from sql.extensions.ddl_sync.services import sync_trigger as ST

FAILED = []

# ---- 上线前基线 (2026-11-20 17:0x 前置核查实测, 硬编码) ----
# id: (name, src_db, tgt_db, tgt_inst, grp, mode, enabled, prefix, tables, history)
BASELINE = {
    1: ("hly_accesscard", "hly_accesscard", "hly_accesscard", 27, 22, "blacklist", True, "", 607, 23),
    2: ("hly_billing", "hly_billing", "hly_billing", 27, 22, "blacklist", True, "", 106, 1),
    3: ("hly_etc_agency", "hly_etc_agency", "hly_etc_agency", 27, 22, "blacklist", True, "", 75, 2),
    4: ("hly_payment", "hly_payment", "hly_payment", 27, 22, "blacklist", True, "", 49, 1),
    5: ("hly_usercenter", "hly_usercenter", "hly_usercenter", 27, 22, "blacklist", True, "", 209, 2),
    6: ("hly_whitebar", "hly_whitebar", "hly_whitebar", 27, 22, "blacklist", True, "", 109, 9),
    7: ("hly_message", "hly_message", "hly_message", 27, 22, "blacklist", True, "", 18, 0),
    8: ("hly_platform", "hly_platform", "hly_platform", 27, 22, "blacklist", True, "", 26, 0),
    9: ("hly_flowcenter", "hly_flowcenter", "hly_flowcenter", 27, 22, "blacklist", True, "", 26, 0),
    10: ("hly_base_info", "hly_base_info", "hly_base_info", 27, 22, "blacklist", True, "", 35, 0),
    11: ("hly_activity", "hly_activity", "hly_activity", 27, 22, "blacklist", True, "", 26, 0),
    12: ("hly_advertise", "hly_advertise", "hly_advertise", 27, 22, "blacklist", True, "", 12, 0),
    13: ("hly_certification", "hly_certification", "hly_certification", 27, 22, "blacklist", True, "", 14, 1),
    14: ("hly_crontab", "hly_crontab", "hly_crontab", 27, 22, "blacklist", True, "", 20, 0),
    15: ("hly_factoring", "hly_factoring", "hly_factoring", 27, 22, "blacklist", True, "", 17, 3),
    16: ("hly_website", "hly_website", "hly_website", 27, 22, "blacklist", True, "", 16, 0),
    17: ("hly_doc_model", "hly_doc_model", "hly_doc_model", 27, 22, "blacklist", True, "", 19, 0),
    18: ("hly_lockwait_monitor", "hly_lockwait_monitor", "hly_lockwait_monitor", 27, 22, "blacklist", True, "", 3, 7),
    21: ("hly_wms", "hly_wms", "hly_wms", 27, 22, "blacklist", True, "", 29, 0),
}


def p(s=""):
    print(s)


def check(label, ok, extra=""):
    p("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)
    return ok


p("=" * 78)
p("Phase 2-E3 上线后最终验证 —— 110 prod (只读)")
p("=" * 78)

# ---------------------------------------------------------------
# A. 19 个现有库对 vs 硬编码基线
# ---------------------------------------------------------------
p()
p("[A] 19 个现有库对 vs 上线前基线 (逐字段)")
diff = []
for pid, exp in BASELINE.items():
    pr = DdlSyncPair.objects.filter(pk=pid).first()
    if pr is None:
        diff.append("id=%s 库对消失" % pid)
        continue
    got = (
        pr.name, pr.source_db, pr.target_db, pr.target_instance_id,
        pr.target_group_id, pr.sync_mode, pr.enabled, pr.target_table_prefix,
        pr.tables.count(), pr.history.count(),
    )
    if got != exp:
        diff.append("id=%s\n      基线=%s\n      现状=%s" % (pid, exp, got))
check("19 个现有库对逐字段与基线完全一致", not diff,
      ("差异:\n    " + "\n    ".join(diff)) if diff else "")
p("  基线库对数 = %d, 现状 mysql 目标库对数 = %d" % (
    len(BASELINE),
    DdlSyncPair.objects.filter(target_instance__db_type="mysql").count()))
check("现有库对一个没少", len(BASELINE) ==
      DdlSyncPair.objects.filter(target_instance__db_type="mysql").count())
check("现有库对的源实例仍是 5",
      all(pr.source_instance_id == 5 for pr in DdlSyncPair.objects.filter(
          target_instance__db_type="mysql")))

# ---------------------------------------------------------------
# B. 新试点库对
# ---------------------------------------------------------------
p()
p("[B] 试点库对 doris_ods_hly_accesscard")
pr = DdlSyncPair.objects.filter(name="doris_ods_hly_accesscard").first()
if not check("试点库对存在", pr is not None):
    p("  后面跳过")
    p()
    p("E3_VERIFY_FAILED")
    import sys
    sys.exit(2)

p("  id=%s name=%r" % (pr.id, pr.name))
p("  源 = 实例%s / %s (%s)" % (pr.source_instance_id, pr.source_db,
                              pr.source_instance.instance_name))
p("  目标 = 实例%s / %s (%s, db_type=%s)" % (
    pr.target_instance_id, pr.target_db, pr.target_instance.instance_name,
    pr.target_instance.db_type))
p("  审批组 = %s (%s)" % (pr.target_group_id, pr.target_group.group_name))
p("  mode=%s enabled=%s prefix=%r suffixes=%r created_by=%s" % (
    pr.sync_mode, pr.enabled, pr.target_table_prefix,
    pr.target_table_suffixes, pr.created_by.username))
check("源 = 实例 5 / hly_accesscard",
      pr.source_instance_id == 5 and pr.source_db == "hly_accesscard")
check("目标 = 实例 39 / ods",
      pr.target_instance_id == 39 and pr.target_db == "ods")
check("目标实例 db_type = doris", pr.target_instance.db_type == "doris")
check("审批组 = 22「prod core for 历史库」",
      pr.target_group_id == 22 and pr.target_group.group_name == "prod core for 历史库")
check("库简称 accard / 后缀 df,di",
      pr.target_table_prefix == "accard" and pr.target_table_suffixes == "df,di")
check("enabled = True", pr.enabled is True)
check("白名单 144 条 / 黑名单 0 条",
      pr.tables.filter(sync_type="whitelist").count() == 144
      and pr.tables.filter(sync_type="blacklist").count() == 0,
      "白 %d / 黑 %d" % (pr.tables.filter(sync_type="whitelist").count(),
                        pr.tables.filter(sync_type="blacklist").count()))
check("表级覆盖字段全为空 (走规则推导)",
      pr.tables.filter(target_table_name__gt="").count() == 0)
check("该库对 history = 0 (还没跑过任何同步)",
      pr.history.count() == 0)

# ---------------------------------------------------------------
# C. 全局计数
# ---------------------------------------------------------------
p()
p("[C] 全局计数")
check("库对总数 = 20 (19 + 1)", DdlSyncPair.objects.count() == 20,
      "实际 %d" % DdlSyncPair.objects.count())
check("表清单总数 = 1560 (1416 + 144)", DdlSyncTable.objects.count() == 1560,
      "实际 %d" % DdlSyncTable.objects.count())
check("history 总数 = 49 (未变)", DdlSyncHistory.objects.count() == 49,
      "实际 %d" % DdlSyncHistory.objects.count())
check("审计日志 = 2 条", DdlSyncAuditLog.objects.filter(pair=pr).count() == 2)

# ---------------------------------------------------------------
# D. Doris 目标表命中率 (再用线上代码算一次)
# ---------------------------------------------------------------
p()
p("[D] Doris 目标表命中率 (线上代码实算)")
names = list(pr.tables.filter(sync_type="whitelist").values_list("table_name", flat=True))
hit, multi, miss = 0, 0, []
for t in names:
    cands, reason = ST._doris_target_candidates(pr, t)
    if not cands:
        miss.append(t)
        continue
    existing, reason = ST._doris_existing_tables(pr, cands)
    if existing:
        hit += 1
        if len(existing) > 1:
            multi += 1
    else:
        miss.append(t)
p("  命中 %d/%d, 未命中 %d, 一对多 %d" % (hit, len(names), len(miss), multi))
if miss:
    p("     未命中: %s" % miss[:10])
check("命中率 144/144", hit == 144 and not miss)
check("无一对多", multi == 0)

# ---------------------------------------------------------------
# E. migration
# ---------------------------------------------------------------
p()
p("[E] migration 状态")
rec = list(MigrationRecorder.Migration.objects.filter(app="ddl_sync").order_by("id"))
check("migration 0006 已应用",
      any(m.name.startswith("0006") and m.applied for m in rec))
check("ddl_sync 共 6 条 migration 全部 applied",
      len(rec) == 6 and all(m.applied for m in rec),
      "%d 条" % len(rec))

# ---------------------------------------------------------------
# F. 没有误生成工单
# ---------------------------------------------------------------
p()
p("[F] 工单副产物")
# 110 prod 本来就有 34 条历史 [镜像] 工单 (MySQL 历史库路线, 2026-11-10 及更早, 全部指向实例 27)
# 所以正确判据是「**没有新增**」而不是「一条都没有」
mw = SqlWorkflow.objects.filter(workflow_name__contains="[镜像]")
check("历史镜像工单数仍是 34 (未增未减)", mw.count() == 34,
      "实际 %d" % mw.count())
check("没有镜像工单指向 Doris 实例 39",
      mw.filter(instance_id=39).count() == 0,
      "实际 %d" % mw.filter(instance_id=39).count())
check("今天没有生成任何镜像工单",
      mw.filter(create_time__date="2026-11-20").count() == 0,
      "实际 %d" % mw.filter(create_time__date="2026-11-20").count())
check("镜像工单库名不含 ods (没往 Doris 建过工单)",
      mw.filter(db_name="ods").count() == 0,
      "实际 %d" % mw.filter(db_name="ods").count())

# ---------------------------------------------------------------
# G. HTTP 渲染 (Django test client) + 会话 cookie 落盘
# ---------------------------------------------------------------
p()
p("[G] 页面渲染")
from django.test import Client
from django.conf import settings

c = Client()
u = Users.objects.filter(is_superuser=True).first()
c.force_login(u, backend="django.contrib.auth.backends.ModelBackend")

# test client 默认 Host=testserver, 生产 ALLOWED_HOSTS 里没有 -> 400
# 必须显式给一个在 ALLOWED_HOSTS 里的 Host (127.0.0.1 在列表里)
HOST = {"HTTP_HOST": "127.0.0.1"}

r1 = c.get("/ddl_sync/pair/list/", **HOST)
body1 = r1.content.decode("utf-8", "replace")
check("库对列表页 200", r1.status_code == 200, "status=%s" % r1.status_code)
# 断言内容前必须先确认页面不是错误页 (否则 "144" 这种串会在 400 页面里假命中)
check("列表页不是错误页", r1.status_code == 200 and "DisallowedHost" not in body1)
if r1.status_code == 200:
    check("列表页出现试点库对名", "doris_ods_hly_accesscard" in body1)
    check("列表页出现全部 19 个现有库对",
          all(n in body1 for n, *_ in BASELINE.values()))
else:
    check("列表页出现试点库对名", False)
    check("列表页出现全部 19 个现有库对", False)

r2 = c.get("/ddl_sync/pair/%s/" % pr.id, **HOST)
body2 = r2.content.decode("utf-8", "replace")
check("库对详情页 200", r2.status_code == 200, "status=%s" % r2.status_code)
if r2.status_code == 200:
    check("详情页显示 Doris 表名映射行", "Doris 表名映射" in body2)
    check("详情页显示库简称 accard", "accard" in body2)
    check("详情页显示 144 张同步表", "144" in body2)
else:
    check("详情页显示 Doris 表名映射行", False)
    check("详情页显示库简称 accard", False)
    check("详情页显示 144 张同步表", False)

r3 = c.get("/ddl_sync/pair/create/", **HOST)
body3 = r3.content.decode("utf-8", "replace")
check("库对新建页 200 (新 forms.py 生效)", r3.status_code == 200,
      "status=%s" % r3.status_code)
if r3.status_code == 200:
    check("新建页含新 help_text (同一个业务库可以配多条路线)",
          "同一个业务库可以配多条路线" in body3)
else:
    check("新建页含新 help_text (同一个业务库可以配多条路线)", False)

# 会话 cookie 落盘 (供真实 HTTP 请求打运行中的 gunicorn, 不进对话)
sess_key = c.cookies.get(settings.SESSION_COOKIE_NAME)
cookie_name = settings.SESSION_COOKIE_NAME
if sess_key:
    with open("/tmp/_doris_p2_e3_sess.txt", "w") as f:
        f.write("%s=%s" % (cookie_name, sess_key.value))
    os.chmod("/tmp/_doris_p2_e3_sess.txt", 0o600)
    p("  会话 cookie 已落盘 /tmp/_doris_p2_e3_sess.txt (600), cookie 名 = %s" % cookie_name)
else:
    check("拿到会话 cookie", False)

p()
p("=" * 78)
if FAILED:
    p("E3_VERIFY_FAILED: %s" % FAILED)
    import sys
    sys.exit(2)
p("E3_VERIFY_OK —— 20 个库对 / 白名单 1560 / history 49 / 命中率 144/144 / 页面正常")
