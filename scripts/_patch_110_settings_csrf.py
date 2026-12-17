# -*- coding: utf-8 -*-
"""110 prod: 给 archery/settings.py 做**外科式**定点插入（加 CSRF_FAILURE_VIEW）。

为什么不能整文件覆盖:
    prod 的 archery/settings.py 与仓库不一致 —— prod 还没发布 RaccoonX 数据库巡检
    那批配置块（含 sql_inspect 的 context_processor / INSTALLED_APPS / 一堆 env）。
    整文件覆盖会把**未发布功能**的配置塞进 prod，并注册 sql_inspect 的上下文处理器
    => 改变 prod 行为。

所以只做定点插入: 在 CSRF_TRUSTED_ORIGINS 那一行后面加 4 行, 其它一个字节都不动。
"""
import hashlib
import os
import shutil

P = "/dbdata/archery_v114_c9236a0/archery/settings.py"
BAK_DIR = "/dbdata/archery_v114_c9236a0/_bak_admin_csrf_20261217/archery"
ANCHOR = 'CSRF_TRUSTED_ORIGINS = env("CSRF_TRUSTED_ORIGINS")'
NEW_LINES = [
    "",
    "# CSRF 失败时的处理: 只接管 Django admin 的登录表单(重复提交导致的 403),",
    "# 其余路径沿用 Django 默认行为。详见 docs/changelogs/2026-12-17_admin-login-csrf-duplicate-submit.md",
    'CSRF_FAILURE_VIEW = "common.views.csrf_failure"',
]

with open(P, "rb") as f:
    raw = f.read()
before = hashlib.md5(raw).hexdigest()
crlf = raw.count(b"\r\n")
print("before md5 =", before)
print("行尾: CRLF =", crlf, "| 纯 LF =", raw.count(b"\n") - crlf)

if b"CSRF_FAILURE_VIEW" in raw:
    print("!! 已存在 CSRF_FAILURE_VIEW, 不重复插入")
else:
    text = raw.decode("utf-8")
    n = text.count(ANCHOR)
    print("锚点出现次数 =", n)
    if n != 1:
        raise SystemExit("锚点出现 %d 次, 拒绝改动" % n)

    nl = "\r\n" if crlf else "\n"
    block = nl.join(NEW_LINES)
    new_text = text.replace(ANCHOR, ANCHOR + block, 1)
    new_raw = new_text.encode("utf-8")

    # 备份（保留属主/权限）
    os.makedirs(BAK_DIR, exist_ok=True)
    bak = os.path.join(BAK_DIR, "settings.py")
    shutil.copy2(P, bak)
    print("已备份 ->", bak)

    with open(P, "wb") as f:
        f.write(new_raw)
    print("已写入")

with open(P, "rb") as f:
    raw2 = f.read()
after = hashlib.md5(raw2).hexdigest()
print("after  md5 =", after)
print("含 CSRF_FAILURE_VIEW ->", b'CSRF_FAILURE_VIEW = "common.views.csrf_failure"' in raw2)
print("prod 原有 RaccoonX 段仍缺席(未被塞进来) ->",
      b"CUSTOM_SQL_INSPECT_ENABLED" not in raw2)
print("原有 sql_inspect 上下文处理器仍缺席 ->",
      b"sql_inspect.context_processors" not in raw2)
print("字节数: %d -> %d" % (len(raw), len(raw2)))
st = os.stat(P)
print("属主/权限:", st.st_uid, st.st_gid, oct(st.st_mode & 0o777))
