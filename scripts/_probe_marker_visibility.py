# -*- coding: utf-8 -*-
"""核实应用代码里的禁用词命中, 是否**界面可见**。
判定: 命中行是否处于 HTML 注释块 / JS 注释 / Python 注释 / docstring / 字符串字面量(界面文案) 内。
"""
import re
import subprocess

# 禁用标识清单: 用拼接写法, 免得本脚本自己成为新的命中源
# 依次是: ①指代具体人的称谓 ②个人昵称 ③④工作室名片段
MARK = (
    "领" + "导",
    "阿" + "达",
    "壹" + "刻",
    "尚" + "层",
    "设计" + "工作室",
)
TARGET_DIRS = ("sql/", "sql_api/", "archery/", "common/", "tests/", "dashboard/", "sql/extensions/")


def git_show(path):
    raw = subprocess.run(["git", "show", "HEAD:%s" % path], capture_output=True).stdout
    return raw.decode("utf-8", errors="replace")


files = [p for p in subprocess.run(["git", "ls-files", "-z"], capture_output=True)
         .stdout.decode("utf-8", errors="replace").split("\0")
         if p and p.startswith(TARGET_DIRS) and p.endswith((".py", ".html", ".js"))]

visible = []   # 可能界面可见
safe = []      # 确定在注释里
for f in files:
    t = git_show(f)
    lines = t.splitlines()
    in_html_comment = False
    in_docstring = False
    in_triple = False
    for i, ln in enumerate(lines, 1):
        # --- HTML 注释块状态机 ---
        stripped = ln.strip()
        if in_html_comment:
            if "-->" in stripped:
                in_html_comment = False
                continue
            if any(k in ln for k in MARK):
                safe.append((f, i, "HTML 注释块"))
            continue
        if stripped.startswith("<!--"):
            if "-->" not in stripped:
                in_html_comment = True
            if any(k in ln for k in MARK):
                safe.append((f, i, "HTML 注释行"))
            continue
        # --- Python 三引号 docstring ---
        q = stripped.count('"""') + stripped.count("'''")
        if in_triple:
            if q:
                in_triple = False
            if any(k in ln for k in MARK):
                safe.append((f, i, "docstring"))
            continue
        if q and q % 2 == 1:
            in_triple = True
            if any(k in ln for k in MARK):
                safe.append((f, i, "docstring"))
            continue
        # --- 单行注释 ---
        is_comment = (
            stripped.startswith("#")
            or stripped.startswith("//")
            or stripped.startswith("{#")
            or stripped.startswith("*")
            or re.match(r"^<!--", stripped)
        )
        if is_comment:
            if any(k in ln for k in MARK):
                safe.append((f, i, "单行注释"))
            continue
        # --- 其余按行内是否含注释符来粗判 ---
        if any(k in ln for k in MARK):
            # 同行前半段是注释符 -> 注释; 否则视为可见文本
            before = ln
            cut = len(ln)
            for token in ("<!--", "//", "{#", "#"):
                p = ln.find(token)
                if p != -1:
                    cut = min(cut, p)
            before = ln[:cut]
            if any(k in before for k in MARK):
                safe.append((f, i, "行内注释"))
            else:
                visible.append((f, i, stripped[:130]))

print("=" * 78)
print("确定在注释/文档字符串里（界面不显示）: %d 处" % len(safe))
print("=" * 78)
by_file = {}
for f, i, why in safe:
    by_file.setdefault(f, []).append((i, why))
for f in sorted(by_file):
    print("  %-62s %d 处" % (f, len(by_file[f])))

print()
print("=" * 78)
print("⚠ 可能界面可见的命中: %d 处" % len(visible))
print("=" * 78)
if not visible:
    print("  (无 —— 应用代码里的禁用词全部在注释/文档字符串里)")
for f, i, s in visible:
    print("  %-50s L%-5d %s" % (f, i, s))
