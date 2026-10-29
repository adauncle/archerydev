"""静态资源 JS 语法检查 —— 提交 / 发版前必跑。

## 为什么需要它 (真实事故)
2026-10-29 RaccoonX 巡检 Phase 1: `sql/extensions/sql_inspect/static/sql_inspect/inspect.js`
的文件头误用了 **Python 的三引号 docstring 语法** → 整份 JS 解析失败 →
**前端所有交互静默失效** (复制 SQL 按钮无反应、状态轮询不跑)。

而当时:
- 159 个后端单测全绿 ✅
- 134 dev E2E 真跑全链路通过 (触发/轮询/落库/索引建议全对) ✅
- `manage.py check` 干净 ✅

**只有浏览器真跑才能发现** —— 后端测试覆盖不到静态资源。

→ 所以本脚本进"提交前检查"清单: 静态资源也要过语法关。

用法:
    python scripts/check_js_syntax.py            # 检查全仓
    python scripts/check_js_syntax.py <路径>     # 检查指定目录/文件

判据:
1. `node --check` (node 可用时) —— 权威语法检查
2. 无 node 时的兜底启发式: 抓 Python 语法混入 JS
   (三引号 docstring / 双井号注释 / def / class / None / True / False 等)

⚠️ 注意: 本文件自己的模块 docstring 里就刻意**没有**直接写三引号字符串 ——
否则 Python 会在那里提前结束 docstring (本脚本第一版就踩了这个坑)。
"""
import os
import shutil
import subprocess
import sys

SKIP_DIRS = {".git", "node_modules", "__pycache__", "dist", "build",
              ".venv", "venv", "downloads", "media", "logs"}

## 启发式: Python 专有写法混进 JS
PY_MARKERS = (
    ('"""', "Python 三引号 docstring (JS 里是语法错误)"),
    ("## ", "Python 风格注释 (JS 里是语法错误)"),
    ("def ", "Python 函数定义"),
    ("class ", "Python 类定义"),
    ("None,", "Python None"),
    ("True,", "Python True"),
    ("False,", "Python False"),
    ("elif ", "Python elif"),
    ("self,", "Python self"),
    ("print(", "Python print"),
)


def iter_js_files(root):
    if os.path.isfile(root):
        yield root
        return
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name.endswith(".js"):
                yield os.path.join(base, name)


def heuristic_check(path):
    problems = []
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    for i, line in enumerate(lines, 1):
        stripped = line.strip()
        if not stripped:
            continue
        for marker, why in PY_MARKERS:
            if stripped.startswith(marker):
                problems.append("  line %d: %s  → %s" % (i, marker, why))
                break
    return problems


def node_check(path):
    if not shutil.which("node"):
        return None
    r = subprocess.run(["node", "--check", path], capture_output=True, timeout=60)
    if r.returncode == 0:
        return []
    err = r.stderr.decode("utf-8", errors="replace")
    return ["  node --check 报错:\n" + err.strip()]


def main():
    roots = sys.argv[1:] or ["."]
    files = []
    for root in roots:
        files.extend(iter_js_files(root))
    files = sorted(set(files))

    print("=" * 70)
    print("JS 语法检查 (%d 个文件)" % len(files))
    print("=" * 70)
    if not files:
        print("  没有找到 .js 文件")
        return 0

    has_node = bool(shutil.which("node"))
    print("  node: %s" % ("可用 (用 node --check)" if has_node
                          else "不可用 (只用启发式兜底)"))
    print()

    failed = 0
    for path in files:
        problems = []
        if has_node:
            problems = node_check(path) or []
        if not problems:
            problems = heuristic_check(path)
        if problems:
            failed += 1
            print("[FAIL] %s" % path)
            for p in problems:
                print(p)
        else:
            print("[OK]   %s" % path)

    print()
    print("=" * 70)
    if failed:
        print("[FAIL] %d 个文件有语法问题" % failed)
        return 1
    print("[OK]   全部 %d 个文件通过" % len(files))
    return 0


if __name__ == "__main__":
    sys.exit(main())
