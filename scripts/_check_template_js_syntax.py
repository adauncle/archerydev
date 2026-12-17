# -*- coding: utf-8 -*-
"""提取模板里的 <script> 内容做 node --check 语法校验。

Django 模板标签 ({% %} / {{ }}) 不是合法 JS, 先中和成 0 再交给 node。
输出写到系统临时目录, 不污染仓库。
"""
import io
import os
import re
import subprocess
import sys
import tempfile

TMPL = "sql/extensions/ddl_gh_ost/templates/ddl_gh_ost/rebuild_select.html"

text = io.open(TMPL, encoding="utf-8").read()
blocks = re.findall(r"<script[^>]*>(.*?)</script>", text, re.S)
if not blocks:
    print("❌ 没找到 <script> 块")
    sys.exit(1)
js = "\n".join(blocks)
js = re.sub(r"\{%.*?%\}", "0", js, flags=re.S)
js = re.sub(r"\{\{.*?\}\}", "0", js, flags=re.S)

out = os.path.join(tempfile.gettempdir(), "_chk_rebuild_select.js")
io.open(out, "w", encoding="utf-8").write(js)
print("提取 %d 个 script 块, %d 字符 -> %s" % (len(blocks), len(js), out))

r = subprocess.run(["node", "--check", out], capture_output=True, text=True)
if r.returncode != 0:
    print("❌ node --check 失败:")
    print(r.stdout)
    print(r.stderr)
    sys.exit(1)
print("✔ node --check 通过")
