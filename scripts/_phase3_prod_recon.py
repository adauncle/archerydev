# -*- coding: utf-8 -*-
"""110 prod 只读 —— Phase 3 上线前后快照**逐字段对账**。

输入:
    scripts/_phase3_prod_snapshot_baseline.json   (上线前)
    scripts/_phase3_prod_snapshot_verify.json     (上线后)

判据:
    A. 计数对:      库对 21→32 / 组 15→16 / 审流 33→35 / 清单行 1666→1827
    B. **旧行未动**: 前 1666 行 (上线前就存在的那批) 的 md5 与基线**完全相同**
    C. **旧库对未动**: 上线前 21 个库对逐字段一模一样 (含白/黑名单行数)
    D. **旧组未动**:  上线前 15 个组逐字段一模一样
    E. **旧审流未动**: 上线前 33 条审流配置逐字段一模一样
    F. **新对象对**:  新增的 11 个库对 + 1 个组 + 2 条审流 + 161 行清单字段全对
    G. **业务数据未动**: history / 工单 / 镜像工单计数不变

只读: 读本地两个 JSON, 不连库。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BP = os.path.join(HERE, "_phase3_prod_snapshot_baseline.json")
VP = os.path.join(HERE, "_phase3_prod_snapshot_verify.json")

if not (os.path.isfile(BP) and os.path.isfile(VP)):
    print("!! 缺基线或验证快照")
    sys.exit(2)

with open(BP, encoding="utf-8") as f:
    b = json.load(f)
with open(VP, encoding="utf-8") as f:
    v = json.load(f)

FAILED = []
CHECKS = []


def check(label, ok, extra=""):
    CHECKS.append((label, ok))
    print("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)
    return ok


print("=" * 78)
print("Phase 3 —— 110 prod 上线前后逐字段对账")
print("=" * 78)

# ---------- A. 计数 ----------
print("")
print("[A] 计数对")
check("A1 库对 21 → 32", b["pair_count"] == 21 and v["pair_count"] == 32,
      "%d → %d" % (b["pair_count"], v["pair_count"]))
check("A2 组 15 → 16", b["group_count"] == 15 and v["group_count"] == 16,
      "%d → %d" % (b["group_count"], v["group_count"]))
check("A3 审流配置 33 → 35", b["audit_setting_count"] == 33 and v["audit_setting_count"] == 35,
      "%d → %d" % (b["audit_setting_count"], v["audit_setting_count"]))
check("A4 清单行 1666 → 1827 (+161)",
      b["ddl_sync_table_count"] == 1666 and v["ddl_sync_table_count"] == 1827,
      "%d → %d" % (b["ddl_sync_table_count"], v["ddl_sync_table_count"]))
check("A5 操作日志 13 → 24 (+11)",
      b["ddl_sync_audit_log_count"] == 13 and v["ddl_sync_audit_log_count"] == 24,
      "%d → %d" % (b["ddl_sync_audit_log_count"], v["ddl_sync_audit_log_count"]))

# ---------- B. 旧行未动 ----------
print("")
print("[B] 已有 1666 行清单逐字节未动")
check("B1 前 1666 行 md5 与上线前基线完全相同",
      v.get("ddl_sync_table_md5_first_n") == b["ddl_sync_table_md5"],
      "基线 %s / 现 %s" % (b["ddl_sync_table_md5"], v.get("ddl_sync_table_md5_first_n")))

# ---------- C. 旧库对未动 ----------
print("")
print("[C] 已有 21 个库对逐字段未动")
b_pairs = {p["id"]: p for p in b["pairs"]}
v_pairs = {p["id"]: p for p in v["pairs"]}
missing = [i for i in b_pairs if i not in v_pairs]
check("C1 21 个旧库对一个都没少", not missing, "少了 %s" % missing)
diff_fields = []
for pid, bp_ in b_pairs.items():
    vp_ = v_pairs.get(pid)
    if not vp_:
        continue
    for k in bp_:
        if bp_[k] != vp_.get(k):
            diff_fields.append("pair#%s.%s: %r → %r" % (pid, k, bp_[k], vp_.get(k)))
check("C2 21 个旧库对每个字段都一模一样", not diff_fields,
      "; ".join(diff_fields[:6]))

# ---------- D. 旧组未动 ----------
print("")
print("[D] 已有 15 个组逐字段未动")
b_grp = {g["group_id"]: g for g in b["groups"]}
v_grp = {g["group_id"]: g for g in v["groups"]}
missing = [i for i in b_grp if i not in v_grp]
check("D1 15 个旧组一个都没少", not missing, "少了 %s" % missing)
diff_fields = []
for gid, bg in b_grp.items():
    vg = v_grp.get(gid)
    if not vg:
        continue
    for k in bg:
        if bg[k] != vg.get(k):
            diff_fields.append("group#%s.%s: %r → %r" % (gid, k, bg[k], vg.get(k)))
check("D2 15 个旧组每个字段都一模一样", not diff_fields, "; ".join(diff_fields[:6]))

# ---------- E. 旧审流未动 ----------
print("")
print("[E] 已有 33 条审流配置逐字段未动")
def akey(a):
    return (a["group_id"], a["workflow_type"])

b_au = {akey(a): a for a in b["audit_settings"]}
v_au = {akey(a): a for a in v["audit_settings"]}
missing = [k for k in b_au if k not in v_au]
check("E1 33 条旧审流配置一条都没少", not missing, "少了 %s" % missing)
diff_fields = []
for k, ba in b_au.items():
    va = v_au.get(k)
    if not va:
        continue
    for f_ in ("group_name", "auth_groups"):
        if ba[f_] != va.get(f_):
            diff_fields.append("audit%s.%s: %r → %r" % (k, f_, ba[f_], va.get(f_)))
check("E2 33 条旧审流配置每个字段都一模一样", not diff_fields, "; ".join(diff_fields[:6]))

# ---------- F. 新对象字段全对 ----------
print("")
print("[F] 新增对象字段全对")
new_pairs = [p for p in v["pairs"] if p["id"] not in b_pairs]
check("F1 新增 11 个库对", len(new_pairs) == 11, "实际 %d" % len(new_pairs))
check("F2 新库对全部 enabled=False", all(not p["enabled"] for p in new_pairs),
      "enabled 的有 %d 个" % sum(1 for p in new_pairs if p["enabled"]))
check("F3 新库对全部指向 Doris 实例 39 + ods",
      all(p["target_instance_id"] == 39 and p["target_db"] == "ods" for p in new_pairs))
check("F4 新库对审批组全部 = 25", all(p["target_group_id"] == 25 for p in new_pairs),
      "取值 %s" % sorted({p["target_group_id"] for p in new_pairs}))
check("F5 新库对源实例全部 = 5", all(p["source_instance_id"] == 5 for p in new_pairs),
      "取值 %s" % sorted({p["source_instance_id"] for p in new_pairs}))
check("F6 新库对白名单行数 = 9/6/20/6/11/6/11/3/50/27/12 (合计 161)",
      sorted(p["wl"] for p in new_pairs) == [3, 6, 6, 6, 9, 11, 11, 12, 20, 27, 50]
      and sum(p["wl"] for p in new_pairs) == 161,
      "实际 %s (合计 %d)" % (sorted(p["wl"] for p in new_pairs),
                             sum(p["wl"] for p in new_pairs)))
check("F7 新库对黑名单 0 行", all(p["bl"] == 0 for p in new_pairs),
      "有黑名单的 %d 个" % sum(1 for p in new_pairs if p["bl"]))
check("F8 新库对 sync_mode=blacklist", all(p["sync_mode"] == "blacklist" for p in new_pairs))
check("F9 新库对后缀 = df,di", all(p["suffixes"] == "df,di" for p in new_pairs))
check("F10 新库对建单人是 archery", all(p["created_by"] == 1 for p in new_pairs),
      "取值 %s" % sorted({p["created_by"] for p in new_pairs}))

new_grp = [g for g in v["groups"] if g["group_id"] not in b_grp]
check("F11 新增 1 个组 (group_id=25)", len(new_grp) == 1 and new_grp[0]["group_id"] == 25,
      "实际 %s" % [(g["group_id"], g["group_name"]) for g in new_grp])
if new_grp:
    g = new_grp[0]
    check("F12 新组 = 「prod core for Doris」", g["group_name"] == "prod core for Doris", g["group_name"])
    check("F13 新组成员 20 人 (照抄模板组)", g["members"] == 20, "实际 %d" % g["members"])
    check("F14 新组 parent/level/sort 与模板组一致 (0/1/1)",
          g["parent"] == 0 and g["level"] == 1 and g["sort"] == 1,
          "%s/%s/%s" % (g["parent"], g["level"], g["sort"]))
    check("F15 新组 ding_webhook 有值", g["has_ding"])

new_au = [a for a in v["audit_settings"] if akey(a) not in b_au]
check("F16 新增 2 条审流配置 (group 25, type=1/2)",
      len(new_au) == 2 and all(a["group_id"] == 25 for a in new_au)
      and sorted(a["workflow_type"] for a in new_au) == [1, 2],
      "实际 %s" % [(a["group_id"], a["workflow_type"]) for a in new_au])
check("F17 新审流 audit_auth_groups = '3' (照抄模板组)",
      all(a["auth_groups"] == "3" for a in new_au),
      "实际 %s" % [a["auth_groups"] for a in new_au])

# ---------- G. 业务数据未动 ----------
print("")
print("[G] 业务数据未动")
check("G1 同步 history 54 条不变",
      b["ddl_sync_history_count"] == 54 and v["ddl_sync_history_count"] == 54,
      "%d → %d" % (b["ddl_sync_history_count"], v["ddl_sync_history_count"]))
check("G2 工单 5106 条不变",
      b["sql_workflow_count"] == 5106 and v["sql_workflow_count"] == 5106,
      "%d → %d" % (b["sql_workflow_count"], v["sql_workflow_count"]))
check("G3 历史镜像工单 34 条不变",
      b["mirror_workflow_count"] == 34 and v["mirror_workflow_count"] == 34,
      "%d → %d" % (b["mirror_workflow_count"], v["mirror_workflow_count"]))

# ---------- 汇总 ----------
print("")
print("=" * 78)
print("对账汇总: 通过 %d / 共 %d" % (
    sum(1 for _, ok in CHECKS if ok), len(CHECKS)))
if FAILED:
    print("失败项:")
    for f in FAILED:
        print("  - %s" % f)
print("=" * 78)
print("__PHASE3_RECON__ pass=%d fail=%d" % (
    sum(1 for _, ok in CHECKS if ok), len(FAILED)))
if FAILED:
    sys.exit(1)
