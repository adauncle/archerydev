"""134 dev —— 一键配 Doris 分支 + 覆盖闸口的端到端真跑演练。

跑法 (134 dev):
    cd /opt/archery/prod && cat /tmp/_doris_p2_e5_drill.py \
        | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell

真跑: 连真实的 dev MySQL 源库 + 真实 dev Doris, 用平台自己的 compute_diff
      + 平台自己的 API 端点 (Django test client 打真实路由)。

不删任何库/表; 演练产物 (库对 + 清单) 收尾清理干净。
"""
import json

from django.db import transaction
from django.test import Client

from sql.models import Instance, ResourceGroup, Users, SqlWorkflow
from sql.extensions.ddl_sync.models import (
    DdlSyncPair, DdlSyncTable, DdlSyncHistory, DdlSyncAuditLog,
)
from sql.extensions.ddl_sync.services import compute_diff as CD
from sql.extensions.ddl_sync.services import sync_trigger as ST

TAG = "e5-drill"
DRILL_PAIR = "drill_%s" % TAG

p = print
FAILED = []
CHECKS = []


def check(label, ok, extra=""):
    CHECKS.append((label, ok))
    p("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)
    return ok


p("=" * 78)
p("一键配 Doris 分支 + 覆盖闸口 —— 134 dev 端到端演练")
p("=" * 78)

# ------------------------------------------------------------------
# 环境: 找 dev 的 Doris 实例 (db_type=doris) 和源 MySQL 实例
# ------------------------------------------------------------------
doris_inst = Instance.objects.filter(db_type="doris").order_by("id").first()
mysql_inst = Instance.objects.filter(db_type="mysql").order_by("id").first()
p()
p("[S0] 环境")
MIRROR_BEFORE = SqlWorkflow.objects.filter(workflow_name__contains="[镜像]").count()
p("  镜像工单基线 = %d 条 (演练后要一比一)" % MIRROR_BEFORE)
p("  Doris 实例: id=%s %s %s:%s" % (
    doris_inst.pk, doris_inst.instance_name, doris_inst.host, doris_inst.port))
p("  MySQL 实例: id=%s %s %s:%s" % (
    mysql_inst.pk, mysql_inst.instance_name, mysql_inst.host, mysql_inst.port))

# 源库名: 取该 MySQL 实例上第一个有表的库
src_db = None
try:
    from sql.extensions.ddl_sync.services import compute_diff as _CD
    for cand in ("hly_accesscard", "archery"):
        try:
            t = _CD._fetch_tables(mysql_inst, cand)
        except Exception:
            t = []
        if len(t) >= 2:
            src_db = cand
            break
except Exception as exc:
    p("  !! 探测源库失败: %s" % exc)
if not src_db:
    p("  !! 找不到可用源库, 终止")
    import sys
    sys.exit(2)
p("  源库 = %s" % src_db)

# Doris 目标库名
tgt_db = "ods"
try:
    _CD._fetch_tables(doris_inst, tgt_db)
except Exception:
    tgt_db = "archery"
    try:
        _CD._fetch_tables(doris_inst, tgt_db)
    except Exception as exc:
        p("  !! Doris 目标库不可读: %s" % exc)
        import sys
        sys.exit(2)
p("  Doris 目标库 = %s" % tgt_db)

# 找 Doris 里有哪些表, 反推可能的库简称
tgt_tables = _CD._fetch_tables(doris_inst, tgt_db)
prefixes = sorted({t.split("_")[1] for t in tgt_tables
                   if t.startswith("ods_") and len(t.split("_")) >= 4})
p("  Doris 目标库 %d 张表, 前缀组 = %s" % (len(tgt_tables), prefixes))

grp, _ = ResourceGroup.objects.get_or_create(
    group_name="drill group %s" % TAG, defaults=dict(group_parent_id=0))
su = Users.objects.filter(is_superuser=True).first() or Users.objects.first()

# ------------------------------------------------------------------
# S1 建演练库对 (简称取一个真实存在的前缀; 没有就用 accard)
# ------------------------------------------------------------------
prefix = prefixes[0] if prefixes else "accard"
p()
p("[S1] 建演练库对 (简称=%r)" % prefix)
# 清掉上次崩了留下的演练残留 (name 是唯一键, 不清会直接撞约束)
_leftover = DdlSyncPair.objects.filter(name=DRILL_PAIR)
if _leftover.exists():
    p("  (清理上次残留 %s 条)" % _leftover.count())
    DdlSyncAuditLog.objects.filter(pair__in=_leftover).delete()
    DdlSyncTable.objects.filter(pair__in=_leftover).delete()
    _leftover.delete()
pair = DdlSyncPair.objects.create(
    name=DRILL_PAIR,
    source_instance=mysql_inst, source_db=src_db,
    target_instance=doris_inst, target_db=tgt_db,
    target_group=grp, target_group_name=grp.group_name,
    sync_mode="blacklist", enabled=True, created_by=su,
    target_table_prefix=prefix, target_table_suffixes="df,di",
)
p("  已建 id=%s" % pair.id)

# ------------------------------------------------------------------
# S2 compute_diff 真跑
# ------------------------------------------------------------------
p()
p("[S2] compute_diff 真跑 (连真实源库 + 真实 Doris)")
d = CD.compute_diff(pair)
p("  source_count=%s target_count=%s" % (d["source_count"], d["target_count"]))
p("  whitelist=%d blacklist=%d orphans=%d" % (
    len(d["whitelist"]), len(d["blacklist"]), len(d["orphans"])))
p("  whitelist 前 5: %s" % d["whitelist"][:5])
p("  hint=%r" % d["hint"])

# 用生产代码的映射函数独立算一遍真值, 对照
src_tables = _CD._fetch_tables(mysql_inst, src_db)
tgt_set = set(tgt_tables)
truth_white, truth_black = [], []
for t in src_tables:
    cands, _r = ST._doris_target_candidates(pair, t)
    found = [c for c in cands if c in tgt_set]
    (truth_white if found else truth_black).append(t)

check("compute_diff 白名单 == 真值 (有 Doris 对应表的源表)",
      sorted(d["whitelist"]) == sorted(truth_white),
      "算的 %d 张 / 真值 %d 张" % (len(d["whitelist"]), len(truth_white)))
check("compute_diff 黑名单 == 真值 (无对应表的源表)",
      sorted(d["blacklist"]) == sorted(truth_black),
      "算的 %d 张 / 真值 %d 张" % (len(d["blacklist"]), len(truth_black)))
check("白名单 + 黑名单 == 源库全部表",
      sorted(d["whitelist"] + d["blacklist"]) == sorted(src_tables))
check("白名单非空 (老代码这里恒为 0)", len(d["whitelist"]) > 0,
      "%d 张" % len(d["whitelist"]))
check("黑名单小于源表总数 (老代码这里恒为全集)",
      len(d["blacklist"]) < len(src_tables),
      "%d / %d" % (len(d["blacklist"]), len(src_tables)))
check("source_count == 源库真实表数", d["source_count"] == len(src_tables))
check("target_count == 目标库真实表数", d["target_count"] == len(tgt_tables))
check("orphans 只含本库前缀的表",
      all(t.startswith("ods_%s_" % prefix) for t in d["orphans"]),
      "%d 张" % len(d["orphans"]))
check("hint 是字符串", isinstance(d["hint"], str))

# ------------------------------------------------------------------
# S3 一键配 API 闸口 (打真实路由)
# ------------------------------------------------------------------
p()
p("[S3] 一键配 API 闸口 (真实路由)")

# 先把白名单按真值建好 (模拟 DBA 已经配过的库对)
DdlSyncTable.objects.bulk_create([
    DdlSyncTable(pair=pair, table_name=t, sync_type="whitelist")
    for t in truth_white
])
before_count = DdlSyncTable.objects.filter(pair=pair).count()
p("  已预置白名单 %d 条" % before_count)

client = Client()
client.force_login(su)
url = "/ddl_sync/pair/%s/one_click_setup/" % pair.id

# 134 dev 的 ALLOWED_HOSTS 里没有 'testserver' -> 必须显式给一个在列表里的 Host,
# 否则请求被 DisallowedHost 挡成 400, 看起来像「闸口生效」其实是假阳性。
HOST = {"HTTP_HOST": "127.0.0.1"}


def _json_body(r):
    """确认响应是 JSON 而不是错误页 (DisallowedHost 会返回 text/html)。"""
    ctype = r.headers.get("Content-Type", "")
    if "application/json" not in ctype:
        raise AssertionError(
            "响应不是 JSON (ctype=%s) —— 请求多半被 ALLOWED_HOSTS / 认证挡了, "
            "不是业务闸口" % ctype)
    return r.json()


# 3.1 覆盖模式 + 没确认 -> 400, 一行不能删
r = client.post(url, data=json.dumps({
    "accept_whitelist": ["fake_table"], "accept_blacklist": [],
}), content_type="application/json", **HOST)
check("覆盖模式未确认 -> 400", r.status_code == 400, "status=%s" % r.status_code)
check("未确认时现有配置一行都没删",
      DdlSyncTable.objects.filter(pair=pair).count() == before_count,
      "现在 %d 条" % DdlSyncTable.objects.filter(pair=pair).count())
check("未确认时白名单内容没变",
      sorted(DdlSyncTable.objects.filter(pair=pair).values_list(
          "table_name", flat=True)) == sorted(truth_white))
try:
    _body = _json_body(r)
    check("拒绝响应是 JSON 且带业务错误消息", _body.get("ok") is False
          and "confirm_overwrite" in (_body.get("error") or ""),
          (_body.get("error") or "")[:100])
    p("  拒绝消息: %s" % (_body.get("error") or "")[:140])
except AssertionError as exc:
    check("拒绝响应是 JSON 且带业务错误消息", False, str(exc))

# 3.2 增量模式 -> 不删, 只 add
r = client.post(url, data=json.dumps({
    "accept_whitelist": truth_white[:2] + ["brand_new_table"],
    "accept_blacklist": [],
    "mode": "incremental",
}), content_type="application/json", **HOST)
check("增量模式 -> 200", r.status_code == 200, "status=%s" % r.status_code)
names_after = sorted(DdlSyncTable.objects.filter(pair=pair).values_list(
    "table_name", flat=True))
check("增量模式保留原有白名单",
      all(t in names_after for t in truth_white), str(names_after))
check("增量模式新增了新表", "brand_new_table" in names_after)
check("增量模式 deleted_count = 0",
      _json_body(r)["data"]["deleted_count"] == 0,
      str(_json_body(r)["data"]))

# 3.3 覆盖模式 + 确认 -> 正常覆盖
r = client.post(url, data=json.dumps({
    "accept_whitelist": truth_white, "accept_blacklist": truth_black,
    "mode": "overwrite", "confirm_overwrite": True,
}), content_type="application/json", **HOST)
check("覆盖模式已确认 -> 200", r.status_code == 200, "status=%s" % r.status_code)
after = sorted(DdlSyncTable.objects.filter(pair=pair).values_list(
    "table_name", "sync_type"))
check("覆盖后清单 == 真值 (白名单真值 + 黑名单真值)",
      sorted(after) == sorted(
          [(t, "whitelist") for t in truth_white]
          + [(t, "blacklist") for t in truth_black]),
      "%d 条" % len(after))

# 3.4 _should_sync 与 compute_diff 的建议一致
sync_ok = [t for t in truth_white if ST._should_sync(pair, t)]
check("_should_sync 与 compute_diff 建议白名单一致",
      sorted(sync_ok) == sorted(truth_white),
      "放行 %d / 建议 %d" % (len(sync_ok), len(truth_white)))

# ------------------------------------------------------------------
# S4 幂等: 再跑一次 compute_diff, 结果必须一样
# ------------------------------------------------------------------
p()
p("[S4] 幂等")
d2 = CD.compute_diff(pair)
check("两次 compute_diff 结果一致", d == d2)

# ------------------------------------------------------------------
# S5 清理 (演练产物不留)
# ------------------------------------------------------------------
p()
p("[S5] 清理演练产物")
DdlSyncAuditLog.objects.filter(pair=pair).delete()
DdlSyncTable.objects.filter(pair=pair).delete()
pair.delete()
ResourceGroup.objects.filter(group_name="drill group %s" % TAG).delete()
check("演练库对已删", not DdlSyncPair.objects.filter(name=DRILL_PAIR).exists())
check("没有残留审计日志",
      not DdlSyncAuditLog.objects.filter(pair__name=DRILL_PAIR).exists())
check("镜像工单数与演练前一致 (没多没少)",
      SqlWorkflow.objects.filter(workflow_name__contains="[镜像]").count()
      == MIRROR_BEFORE,
      "演练前 %d / 现在 %d" % (
          MIRROR_BEFORE,
          SqlWorkflow.objects.filter(workflow_name__contains="[镜像]").count()))
check("演练没产生任何 history",
      not DdlSyncHistory.objects.filter(
          pair__name=DRILL_PAIR).exists())

p()
p("=" * 78)
passed = len([c for c in CHECKS if c[1]])
p("通过 %d / %d" % (passed, len(CHECKS)))
if FAILED:
    p("DRILL_FAILED: %s" % FAILED)
    import sys
    sys.exit(2)
p("DRILL_OK —— 一键配 Doris 分支 + 覆盖闸口 全部通过")
