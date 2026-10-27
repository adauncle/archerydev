"""扫描仓库里"多行 {# ... #}" 模板注释 —— Django 的 {# #} 只支持单行,
多行注释会被当成普通文本原样渲染到页面上。

用法: python _scan_multiline_tpl_comments.py <目录>
"""
import io
import os
import re
import sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
EXT = (".html", ".htm")

# 找一行里有 {# 但这一行没有 #} 的 -> 多行注释的开头
start_re = re.compile(r"\{#")
end_re = re.compile(r"#\}")
comment_re = re.compile(r"\{#.*?#\}", re.S)

bad = []
for dirpath, dirnames, filenames in os.walk(ROOT):
    dirnames[:] = [d for d in dirnames
                   if d not in (".git", "node_modules", "venv", "__pycache__", ".idea")]
    for fn in filenames:
        if not fn.endswith(EXT):
            continue
        path = os.path.join(dirpath, fn)
        try:
            txt = io.open(path, encoding="utf-8").read()
        except Exception:
            continue
        lines = txt.splitlines()
        i = 0
        while i < len(lines):
            line = lines[i]
            if start_re.search(line) and not end_re.search(line):
                # 这一行有 {# 没有 #} -> 多行注释开始
                j = i
                depth = line.count("{#") - line.count("#}")
                while j + 1 < len(lines) and depth > 0:
                    j += 1
                    depth += lines[j].count("{#") - lines[j].count("#}")
                snippet = " ".join(x.strip() for x in lines[i:j + 1])[:110]
                bad.append((path, i + 1, snippet))
                i = j + 1
                continue
            i += 1

print("多行 {# ... #} 注释 (会被 Django 当正文渲染!):")
print("=" * 78)
for path, lineno, snip in bad:
    print("  %s:%s" % (path, lineno))
    print("      %s" % snip)
print("=" * 78)
print("合计: %d 处" % len(bad))
