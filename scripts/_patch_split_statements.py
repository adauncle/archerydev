# -*- coding: utf-8 -*-
"""给 sync_trigger.py 打补丁: _split_statements 加 comment_first 开关 (Doris 分支启用新拆法)。

纪律 (见 agent memory):
  1. 二进制读写 —— Python 文本模式会把 CRLF 静默转成 LF
  2. 逐条断言替换命中数 == 1
  3. 落盘后 compile 校验, 不通过就回滚
"""
import io
import shutil
import sys

TARGET = "sql/extensions/ddl_sync/services/sync_trigger.py"
BAK = "scripts/_archive/_sync_trigger_pre_comment_first.bak"

NEW_FUNC = '''def _strip_sql_comment_lines(sql_content: str) -> str:
    """把注释行 / 空行 / use 前缀从整段 SQL 里摘掉 (保留换行结构)。

    ## CUSTOM-MODIFIED: 2026-11-23 @ mavis
    ## 关联: docs/changelogs/2026-11-23_ddl-sync-doris-comment-semicolon.md
    ##
    ## 为什么要单独抽出来: 「什么算注释 / 什么算 use 前缀」这套判据**只能有一份**,
    ## 两种拆法共用 —— 9/12 DBA-bug-5a 就是「改了 A 忘了 B」踩的坑。
    """
    lines = []
    for line in sql_content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--") or stripped.startswith("##"):
            continue
        # 跳过 use xxx; 这种前缀 (DBA-bug-1 实战踩坑, 9/11 17:55 修过)
        if re.match(r"^\\s*use\\s+", stripped, re.IGNORECASE):
            continue
        lines.append(stripped)
    return "\\n".join(lines)


def _split_statements(sql_content: str, comment_first: bool = False) -> list:
    """把 sql_content 拆成一条条「干净」的语句 (共用清洗)。

    ## CUSTOM-MODIFIED: 2026-11-20 抽成共用函数 (Doris 分支要复用同一套清洗) @ mavis
    ## CUSTOM-MODIFIED: 2026-11-23 加 comment_first 开关 (Doris 分支启用新拆法) @ mavis
    ## 关联: docs/designs/2026-11-20_doris-sync-design.md §5.3
    ##        docs/changelogs/2026-11-23_ddl-sync-doris-comment-semicolon.md
    ##
    ## 清洗规则 (跟 9/12 DBA-bug-5a / 9/21 DBA-bug-11 一致):
    ##   - 丢掉空行、MySQL "--" 注释、Python 风格 "##" 注释
    ##   - 丢掉 "use xxx;" 前缀
    ##
    ## comment_first 决定**拆法和丢注释的先后**:
    ##   False (默认, MySQL 路线): 先按 ";" 拆, 再逐行丢注释
    ##   True  (Doris 路线)      : 先逐行丢注释, 再按 ";" 拆
    ##
    ## 为什么要有这个开关: 先拆后丢时, **注释行里的分号会把注释劈成两半**,
    ## 后半截中文说明被当成 SQL 正文, 导致 DELETE / ALTER TABLE 开头的匹配失败
    ## —— 生产 wf#5111 就是这么把一条 DELETE 记成「(未识别)」然后跳过的。
    ## Doris 分支用 True (见 _extract_doris_statements);
    ## MySQL 路线保持 False, 19 个生产库对行为逐字节不变。
    ##
    ## 已知边界 (本次不在修复范围): 本函数**不处理字符串字面量里的分号**
    ## (例如 WHERE note='a;b'), 两种拆法都会把字面量劈开, 行为一致。
    """
    if not sql_content:
        return []
    result = []
    if comment_first:
        # 新顺序: 先丢注释行, 再按 ";" 拆
        for raw_stmt in _strip_sql_comment_lines(sql_content).split(";"):
            cleaned = raw_stmt.strip()
            if not cleaned:
                continue
            result.append(cleaned)
        return result
    # 旧顺序 (MySQL 路线): 先按 ";" 拆, 再逐行丢注释
    for raw_stmt in sql_content.split(";"):
        cleaned_lines = []
        for line in raw_stmt.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("--") or stripped.startswith("##"):
                continue
            # 跳过 use xxx; 这种前缀 (DBA-bug-1 实战踩坑, 9/11 17:55 修过)
            if re.match(r"^\\s*use\\s+", stripped, re.IGNORECASE):
                continue
            cleaned_lines.append(stripped)
        cleaned = "\\n".join(cleaned_lines).strip()
        if not cleaned:
            continue
        result.append(cleaned)
    return result'''

# Doris 分支调用点 (唯一上下文: 后面紧跟 item 的 kind=other 初始化)
OLD_CALL = (
    '    result = []\r\n'
    '    for cleaned in _split_statements(sql_content):\r\n'
    '        item = {\r\n'
    '            "kind": "other", "supported": False, "table": "",\r\n'
)
NEW_CALL = (
    '    result = []\r\n'
    '    for cleaned in _split_statements(sql_content, comment_first=True):\r\n'
    '        item = {\r\n'
    '            "kind": "other", "supported": False, "table": "",\r\n'
)

START = b"def _split_statements(sql_content: str) -> list:"
END = b"\r\n\r\ndef _extract_all_alters(sql_content: str) -> list:"

data = io.open(TARGET, "rb").read()
orig_len = len(data)

# ---- 备份 ----
shutil.copyfile(TARGET, BAK)
print("BACKUP ->", BAK)

# ---- 替换 1: 整个 _split_statements 函数块 ----
assert data.count(START) == 1, "START marker count=%d" % data.count(START)
assert data.count(END) == 1, "END marker count=%d" % data.count(END)
i = data.index(START)
j = data.index(END)
assert i < j, "marker order wrong"
old_block = data[i:j]
print("old block bytes =", len(old_block))

new_block = NEW_FUNC.encode("utf-8").replace(b"\n", b"\r\n")
data = data[:i] + new_block + data[j:]
print("PATCH 1 OK: function block replaced")

# ---- 替换 2: Doris 分支调用点 ----
old_call = OLD_CALL.encode("utf-8")
new_call = NEW_CALL.encode("utf-8")
n = data.count(old_call)
assert n == 1, "Doris call site count=%d (expected 1)" % n
data = data.replace(old_call, new_call)
print("PATCH 2 OK: doris call site switched to comment_first=True")

# ---- 行尾体检: 必须仍是全 CRLF ----
crlf = data.count(b"\r\n")
bare_lf = data.count(b"\n") - crlf
assert bare_lf == 0, "bare LF leaked: %d" % bare_lf
print("line endings: CRLF=%d bare_LF=%d" % (crlf, bare_lf))

# ---- 落盘 + 编译校验 ----
io.open(TARGET, "wb").write(data)
print("WROTE %s (%d -> %d bytes)" % (TARGET, orig_len, len(data)))

try:
    compile(data.decode("utf-8"), TARGET, "exec")
    print("COMPILE OK")
except SyntaxError as e:
    print("COMPILE FAILED:", e)
    shutil.copyfile(BAK, TARGET)
    print("ROLLED BACK from", BAK)
    sys.exit(1)

# ---- 断言: MySQL 路线调用点没被动过 ----
data2 = io.open(TARGET, "rb").read()
assert data2.count(b"    for cleaned in _split_statements(sql_content):\r\n") == 1, \
    "MySQL call site changed unexpectedly"
assert data2.count(b"comment_first=True") == 1, "comment_first=True count wrong"
print("ASSERT OK: MySQL call site untouched, comment_first=True x1")
