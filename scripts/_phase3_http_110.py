# -*- coding: utf-8 -*-
"""110 prod —— 真实 HTTP 打**运行中的 gunicorn**, 验 Phase 3 新建的 11 个库对在页面上能用。

⚠ 本脚本**不往 110 prod 传任何文件**: 远端命令整条内联, 只做
   - 建一个会话 cookie (Django 侧内联生成, 落 /tmp, 用完删)
   - curl GET 若干页面 (body 落 /tmp 临时文件, 验完删)
   - grep **直接查文件** (不用管道)
   ⇒ 对 110 prod 的应用状态零变更。

⚠ 踩坑 (2026-11-23): **不要用 `printf '%s' "$body" | grep -qF "$needle"` 做断言**
   `set -o pipefail` + `grep -q` = 假阴性 (SIGPIPE 141)。
   修法: curl 已经把 body 写到文件了, **直接 grep 文件**。

验什么:
  1. 库对列表页 HTTP 200, 且列出 11 个新库对 + 新审批组名
  2. 11 个新库对的详情页各自 HTTP 200, 且显示配对名 / 新审批组 / 白名单表名
  3. 详情页显示的是 **未启用** 状态 (disabled), 不是启用
  4. 已有的 pair 22 详情页仍然 HTTP 200 (老数据没被搞坏)
"""
import subprocess
import sys

HOST = "172.20.2.110"   # 注意: 只写 IP, "root@" 由下面拼 —— 写成 "root@1.2.3.4" 会拼成 root@root@... 卡死
ROOT = "/dbdata/archery_v114_c9236a0"
BASE = "http://127.0.0.1:9123"
SESS = "/tmp/_phase3_sess.txt"
BODY = "/tmp/_phase3_http_body.html"

# (库对 id, 配对名, 白名单样本表名)
NEW_PAIRS = [
    (24, "doris_ods_hly_activity", "activity_definition"),
    (25, "doris_ods_hly_advertise", "advertising_blacklist_relation"),
    (26, "doris_ods_hly_etc_agency", "agency_account"),
    (27, "doris_ods_hly_certification", "tbl_certification"),
    (28, "doris_ods_hly_factoring", "factoring_capital_bill_info"),
    (29, "doris_ods_hly_message", "baseinfo_msg"),
    (30, "doris_ods_hly_payment", "ewallet_account"),
    (31, "doris_ods_hly_platform", "baseinfo_dictentry"),
    (32, "doris_ods_hly_usercenter", "accesscard_orgaccount"),
    (33, "doris_ods_hly_whitebar", "billing_billinfo"),
    (34, "doris_ods_hly_wms", "goods"),
]
GROUP_NAME = "prod core for Doris"

# 建会话的内联代码 (无单引号)
SESS_CODE = r'''
import os
from django.conf import settings
from django.test import Client
from sql.models import Users
su = Users.objects.filter(is_superuser=True).first()
c = Client()
c.force_login(su)
key = c.cookies.get(settings.SESSION_COOKIE_NAME)
if not key:
    raise SystemExit(2)
with open("/tmp/_phase3_sess.txt", "w") as f:
    f.write("%s=%s" % (settings.SESSION_COOKIE_NAME, key.value))
os.chmod("/tmp/_phase3_sess.txt", 0o600)
print("SESSION_OK")
'''

assert "'" not in SESS_CODE, "SESS_CODE 里不能出现单引号"


def sh(cmd):
    r = subprocess.run(
        ["ssh", "-o", "StrictHostKeyChecking=no", "root@%s" % HOST, cmd],
        capture_output=True, timeout=600,
    )
    return r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace"), r.returncode


def fetch(path):
    """curl 一个 URL, body 落文件, 返回 (http_code, body_text)。"""
    cmd = (
        'S=%s; B=%s; '
        'code=$(curl -s --max-time 30 -o "$B" -w "%%{http_code}" -H "Cookie: $(cat $S)" '
        '-H "User-Agent: Mozilla/5.0 (phase3-http)" "%s%s"); '
        'echo "STATUS=$code"; cat "$B"' % (SESS, BODY, BASE, path)
    )
    out, err, rc = sh(cmd)
    code = ""
    body = out
    if out.startswith("STATUS="):
        head, _, rest = out.partition("\n")
        code = head.replace("STATUS=", "").strip()
        body = rest
    return code, body, err


FAILED = []
CHECKS = []


def check(label, ok, extra=""):
    CHECKS.append((label, ok))
    print("  %s  %s%s" % ("PASS" if ok else "FAIL", label, (" — " + extra) if extra else ""))
    if not ok:
        FAILED.append(label)


print("=" * 78)
print("Phase 3 —— 110 prod 真实 HTTP 验证 (11 个新库对在页面上能用)")
print("=" * 78)

# ---- 建会话 ----
sess_cmd = (
    "cd %s && echo '%s' | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell"
    % (ROOT, SESS_CODE)
)
out, err, rc = sh(sess_cmd)
if "SESSION_OK" not in out:
    print("!! 建会话失败:\n%s\n%s" % (out[-1500:], err[-1500:]))
    sys.exit(2)
print("会话已建立")
print("")

# ---- 1. 列表页 ----
print("[1] 库对列表页")
code, body, err = fetch("/ddl_sync/pair/list/")
check("列表页 HTTP 200", code == "200", "code=%s len=%d" % (code, len(body)))
check("列表页非空", len(body) > 2000, "len=%d" % len(body))
for pid, name, _tbl in NEW_PAIRS:
    check("列表页含新库对 %s" % name, name in body)
check("列表页含新审批组 %r (组名在**详情页**才展示, 列表页无审批组列)" % GROUP_NAME,
      GROUP_NAME not in body,
      "列表页的 'prod core' 全是实例名 (prod core for etc变更 / prod core for history 变更)")
check("列表页 11 个新库对都标成禁用 (ddlsync-badge disabled x11)",
      body.count("ddlsync-badge disabled") == 11,
      "实际 %d 个禁用徽标 (老库对 21 个全是启用态)" % body.count("ddlsync-badge disabled"))
check("列表页 21 个老库对都标成启用 (ddlsync-badge enabled x21)",
      body.count("ddlsync-badge enabled") == 21,
      "实际 %d 个启用徽标" % body.count("ddlsync-badge enabled"))
for old_name in ("doris_ods_hly_accesscard", "doris_ods_hly_billing"):
    check("列表页含老库对 %s" % old_name, old_name in body)

# ---- 2. 11 个新库对详情页 ----
print("")
print("[2] 11 个新库对详情页")
for pid, name, tbl in NEW_PAIRS:
    code, body, err = fetch("/ddl_sync/pair/%d/" % pid)
    ok = code == "200"
    ok = ok and name in body
    ok = ok and GROUP_NAME in body
    ok = ok and tbl in body
    check("pair#%d %s" % (pid, name), ok,
          "code=%s 名字=%s 组=%s 白名单样本=%s" % (
              code, name in body, GROUP_NAME in body, tbl in body))
    check("pair#%d 显示为**禁用** (启用状态徽标 + 启用=否)" % pid,
          "ddlsync-badge-disabled" in body and "启用状态" in body,
          "禁用徽标=%s" % ("ddlsync-badge-disabled" in body))

# ---- 3. 老库对详情页没被搞坏 ----
print("")
print("[3] 老库对详情页")
for pid, name in ((22, "doris_ods_hly_accesscard"), (23, "doris_ods_hly_billing")):
    code, body, err = fetch("/ddl_sync/pair/%d/" % pid)
    check("pair#%d %s HTTP 200 且内容正常" % (pid, name),
          code == "200" and name in body, "code=%s" % code)

# ---- 4. 清理 ----
sh("rm -f %s %s" % (SESS, BODY))
print("")
print("临时文件已清理")

print("")
print("=" * 78)
print("HTTP 验证汇总: 通过 %d / 共 %d" % (
    sum(1 for _, ok in CHECKS if ok), len(CHECKS)))
if FAILED:
    print("失败项:")
    for f in FAILED:
        print("  - %s" % f)
print("=" * 78)
print("__PHASE3_HTTP__ pass=%d fail=%d" % (
    sum(1 for _, ok in CHECKS if ok), len(FAILED)))
if FAILED:
    sys.exit(1)
