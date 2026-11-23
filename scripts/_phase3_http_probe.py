# -*- coding: utf-8 -*-
"""110 prod 只读 —— 查清「库对列表页有没有审批组列」+「详情页的启用状态文案到底是什么」。

背景: Phase 3 真实 HTTP 验证里 28/29, 唯一失败是「列表页找不到新审批组名」。
    本脚本去把页面原文抓下来看, 判断是**列表页本来就没这一列**(断言写错)
    还是**新审批组没渲染出来**(真缺陷)。

⚠ 不传文件; 远端命令内联; 临时文件用完即删。
"""
import subprocess
import sys

HOST = "172.20.2.110"
ROOT = "/dbdata/archery_v114_c9236a0"
BASE = "http://127.0.0.1:9123"
SESS = "/tmp/_phase3_sess2.txt"
BODY = "/tmp/_phase3_http_body2.html"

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
with open("/tmp/_phase3_sess2.txt", "w") as f:
    f.write("%s=%s" % (settings.SESSION_COOKIE_NAME, key.value))
os.chmod("/tmp/_phase3_sess2.txt", 0o600)
print("SESSION_OK")
'''
assert "'" not in SESS_CODE


def sh(cmd, t=180):
    r = subprocess.run(
        ["ssh", "-o", "StrictHostKeyChecking=no", "root@%s" % HOST, cmd],
        capture_output=True, timeout=t,
    )
    return r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")


def fetch(path):
    cmd = (
        'S=%s; B=%s; '
        'code=$(curl -s --max-time 30 -o "$B" -w "%%{http_code}" -H "Cookie: $(cat $S)" '
        '-H "User-Agent: Mozilla/5.0 (phase3-http)" "%s%s"); '
        'echo "STATUS=$code"' % (SESS, BODY, BASE, path)
    )
    out, _ = sh(cmd)
    code = ""
    for line in out.splitlines():
        if line.startswith("STATUS="):
            code = line.replace("STATUS=", "").strip()
    # 抓关键片段
    cmd2 = (
        'S=%s; B=%s; '
        'echo "---GREP---"; '
        'for n in "prod core for Doris" "prod core for 历史库" "prod core" "审批组" "镜像工单审批组"; do '
        '  c=$(grep -cF "$n" "$B" 2>/dev/null || echo 0); echo "COUNT|$n|$c"; done; '
        'echo "---BADGE CLASSES---"; '
        'grep -o -E "ddlsync-badge[ -][a-zA-Z-]+" "$B" 2>/dev/null | sort | uniq -c | head -10; '
        'echo "---CONTEXT-prod core---"; '
        'grep -o -E ".{0,70}prod core.{0,70}" "$B" 2>/dev/null | head -14; '
        'echo "---CONTEXT-Doris---"; '
        'grep -o -E ".{0,70}Doris.{0,70}" "$B" 2>/dev/null | head -8'
        % (SESS, BODY)
    )
    out2, _ = sh(cmd2)
    return code, out2


print("=" * 78)
print("查清: 列表页有没有审批组列 / 详情页的启用状态文案")
print("=" * 78)

sess_cmd = ("cd %s && echo '%s' | PYTHONIOENCODING=utf-8 venv/bin/python manage.py shell"
            % (ROOT, SESS_CODE))
out, err = sh(sess_cmd, 300)
if "SESSION_OK" not in out:
    print("!! 建会话失败: %s %s" % (out[-800:], err[-800:]))
    sys.exit(2)

for path, label in (("/ddl_sync/pair/list/", "库对列表页"),
                     ("/ddl_sync/pair/32/", "新库对详情页 pair#32 (usercenter)"),
                     ("/ddl_sync/pair/22/", "老库对详情页 pair#22 (accesscard, enabled=True)")):
    code, detail = fetch(path)
    print("")
    print("### %s  HTTP=%s" % (label, code))
    print(detail.strip())

sh("rm -f %s %s" % (SESS, BODY))
print("")
print("临时文件已清理")
