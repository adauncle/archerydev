#!/bin/bash
# 110 prod: urls.py 注释补齐 —— 上线后验证 (重启 + 路由 + 日志 + 零写入证据)
set -u

APP=/dbdata/archery_v114_c9236a0
PY=$APP/venv/bin/python

echo "========== [1] 重启 gunicorn (URLConf 不热加载, 必须重启) =========="
systemctl restart archery-v114-gunicorn
sleep 8
systemctl is-active archery-v114-gunicorn
systemctl status archery-v114-gunicorn --no-pager | head -4

echo
echo "========== [2] 路由 resolve 自检 =========="
cd "$APP"
DJANGO_SETTINGS_MODULE=archery.settings "$PY" - <<'PYEOF'
import os, django
django.setup()
from django.urls import resolve, get_resolver
paths = [
    "/sqlworkflow/",
    "/gh_ost/admin_list/",
    "/gh_ost/rebuild/select/",
    "/gh_ost/rebuild/progress/batch/",
]
for p in paths:
    try:
        m = resolve(p)
        print("[OK] resolve %-34s -> %s" % (p, m.view_name))
    except Exception as e:
        print("[X]  resolve %-34s -> %s: %s" % (p, type(e).__name__, e))
# 反查: urlpatterns 总数与 sql_inspect 相关条目
r = get_resolver()
names = []
def walk(patterns):
    for p in patterns:
        if hasattr(p, "url_patterns"):
            walk(p.url_patterns)
        else:
            names.append(str(p.pattern))
walk(r.url_patterns)
bad = [n for n in names if "sql_inspect" in n]
print("[OK] urlpatterns 总数 =", len(names), " sql_inspect 相关 =", len(bad))
import archery.urls as u
src = open(u.__file__, encoding="utf-8").read()
print("[OK] 运行中的 urls.py 含 DDL 跨库同步注释 =", "CUSTOM-MODIFIED: DDL 跨库同步 二次开发" in src)
print("[OK] 运行中的 urls.py 含 sql_inspect =", "sql_inspect" in src)
PYEOF

echo
echo "========== [3] 重启后 journal 报错数 =========="
journalctl -u archery-v114-gunicorn --since '-3 min' --no-pager | grep -icE 'traceback|internal server error'
echo "(上面应为 0)"

echo
echo "========== [4] 零写入证据: 本次改动只动了 1 个文件 =========="
echo "--- 2026-12-17 11:00 之后被修改的文件 (排除日志/备份) ---"
find "$APP" -type f -newermt '2026-12-17 10:55' \
  -not -path '*/_bak_*' -not -name '*.pyc' -not -path '*/logs/*' \
  -not -path '*/venv/*' -not -path '*/.git/*' -printf '%TY-%Tm-%Td %TH:%TM  %u:%g  %p\n' 2>/dev/null | sort
echo "--- 备份区 ---"
ls -l "$APP/_bak_urls_comments_20261217/"

echo
echo "========== [5] 磁盘文件 vs 运行进程加载的内容 =========="
md5sum "$APP/archery/urls.py"
echo "--- 期望 f1261013cd823c1c46340e5202098619 ---"
