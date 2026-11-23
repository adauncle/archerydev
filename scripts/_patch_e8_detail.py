# -*- coding: utf-8 -*-
"""Phase 2-E8 补丁: 源工单详情页跨库同步块的 4 处展示缺陷。

纪律 (见 agent memory):
  1. 二进制读写 —— 文本模式会把 CRLF 静默转成 LF
  2. 逐条断言替换命中数 == 1
  3. 落盘后 compile 校验, 不通过就回滚

三个文件的行尾各不相同:
  sql/extensions/ddl_sync/services/sync_trigger.py  -> CRLF
  sql/views.py                                      -> LF
  sql/templates/detail.html                         -> CRLF
"""
import io
import shutil
import sys

ST = "sql/extensions/ddl_sync/services/sync_trigger.py"
VW = "sql/views.py"
HT = "sql/templates/detail.html"
BAK_DIR = "scripts/_archive"

CHANGELOG = "docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md"


def bak(path):
    shutil.copyfile(path, "%s/_e8_%s.bak" % (BAK_DIR, path.replace("/", "_")))
    print("  BACKUP %s" % path)


def sub(data: bytes, old, new, label: str, path: str):
    if isinstance(old, str):
        old = old.encode("utf-8")
    if isinstance(new, str):
        new = new.encode("utf-8")
    n = data.count(old)
    assert n == 1, "[%s] %s 命中数=%d (期望 1)" % (path, label, n)
    print("  OK %s <- %s" % (label, path))
    return data.replace(old, new)


# ============================================================
# 1) sync_trigger.py (CRLF) —— 补表名
# ============================================================
print("=" * 70)
print("PATCH 1: %s" % ST)
bak(ST)
st = io.open(ST, "rb").read()
crlf_st = "\r\n"

# --- 1a. 插入 regex 块 + _extract_statement_table ---
ANCHOR = "def _extract_doris_statements(sql_content: str) -> list:"
assert st.count(ANCHOR.encode("utf-8")) == 1

BLOCK = '''# ===== 非 ADD COLUMN / DELETE 语句的表名提取 (只给审计展示用) =====
## CUSTOM-MODIFIED: 2026-11-23 @ mavis
## 关联: docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md
##
## 为什么加: Doris 路线对 UPDATE / DROP / INSERT 等语句一律 skipped, 但之前
##   table 留空 -> history 落库 "(未识别)" -> DBA 在详情页看到「表 (未识别)」,
##   完全不知道涉及哪张表 (生产 wf#5113: 4 条 UPDATE, 表明明是
##   accesscard_cardaccount / accesscard_obuinfo)。
##   CREATE INDEX 早就补过表名 (2026-09-17), UPDATE 这类没补。
##
## ⚠ **只影响审计展示, 不影响同步判定**: 这类语句 supported=False,
##   `_should_sync` 根本不会被调用, 白/黑名单判定逻辑一行未动。
##
## 注: 四个 regex 都带 re.MULTILINE —— 渲染时的「脏数据兜底」要用 search(),
##   而历史脏数据里中文说明会粘在语句前面 (老代码把注释劈坏), 只有行首匹配
##   才捞得回来。match() 时 MULTILINE 不改变行为 (match 永远锚在位置 0)。
_UPDATE_TABLE_RE = re.compile(
    r"^\\s*UPDATE\\s+(?:LOW_PRIORITY\\s+)?(?:IGNORE\\s+)?"
    r"`?(?P<schema>[^`\\s.()]+(?:\\.`?[^`\\s.()]+`?)?`?\\.)?`?"
    r"(?P<table>[^`\\s(]+)`?\\b",
    re.IGNORECASE | re.MULTILINE,
)
_DROP_TABLE_RE = re.compile(
    r"^\\s*DROP\\s+(?:TEMPORARY\\s+)?TABLE\\s+(?:IF\\s+EXISTS\\s+)?"
    r"`?(?P<schema>[^`\\s.()]+(?:\\.`?[^`\\s.()]+`?)?`?\\.)?`?"
    r"(?P<table>[^`\\s(]+)`?\\b",
    re.IGNORECASE | re.MULTILINE,
)
_INSERT_TABLE_RE = re.compile(
    r"^\\s*(?:INSERT|REPLACE)\\s+(?:IGNORE\\s+|LOW_PRIORITY\\s+)*INTO\\s+"
    r"`?(?P<schema>[^`\\s.()]+(?:\\.`?[^`\\s.()]+`?)?`?\\.)?`?"
    r"(?P<table>[^`\\s(]+)`?\\b",
    re.IGNORECASE | re.MULTILINE,
)
_CREATE_TABLE_RE = re.compile(
    r"^\\s*CREATE\\s+(?:TEMPORARY\\s+)?TABLE\\s+(?:IF\\s+NOT\\s+EXISTS\\s+)?"
    r"`?(?P<schema>[^`\\s.()]+(?:\\.`?[^`\\s.()]+`?)?`?\\.)?`?"
    r"(?P<table>[^`\\s(]+)`?\\b",
    re.IGNORECASE | re.MULTILINE,
)
_OTHER_TABLE_RES = (
    _UPDATE_TABLE_RE, _DROP_TABLE_RE, _INSERT_TABLE_RE, _CREATE_TABLE_RE,
)


def _extract_statement_table(statement: str, loose: bool = False) -> str:
    """从任意语句里提取表名 (只给审计展示用, **不参与同步判定**)。

    loose=False (写时): 锚定匹配 —— 语句是清洗过的干净语句。
    loose=True  (渲染时兜底): 锚定匹配不上再按行首搜索 —— 历史脏数据里
        老代码把注释劈坏后, 中文说明会粘在语句前面, 只有行首匹配捞得回来。

    Returns:
        表名 (不带 schema / 反引号); 提取不到返 ""。
    """
    if not statement:
        return ""
    for pat in _OTHER_TABLE_RES:
        m = pat.match(statement)
        if m:
            return (m.group("table") or "").strip("`")
    if loose:
        for pat in _OTHER_TABLE_RES:
            m = pat.search(statement)
            if m:
                return (m.group("table") or "").strip("`")
    return ""


'''.replace("\n", crlf_st)

st = sub(st, ANCHOR, BLOCK + ANCHOR, "1a 插入 _extract_statement_table", ST)

# --- 1b. 其它语句分支补表名 ---
OLD_ELSE = (
    "        else:" + crlf_st +
    '            item["reason"] = "Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过"' + crlf_st +
    "        result.append(item)" + crlf_st
)
NEW_ELSE = (
    "        else:" + crlf_st +
    "            # CUSTOM-MODIFIED: 2026-11-23 补表名 (UPDATE/DROP/INSERT/CREATE) @ mavis" + crlf_st +
    "            # 关联: docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md" + crlf_st +
    "            # 只影响审计展示: 这类语句 supported=False, _should_sync 不会被调用" + crlf_st +
    "            item[\"table\"] = _extract_statement_table(cleaned)" + crlf_st +
    '            item["reason"] = "Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过"' + crlf_st +
    "        result.append(item)" + crlf_st
)
st = sub(st, OLD_ELSE, NEW_ELSE, "1b 其它语句补表名", ST)

crlf = st.count(b"\r\n")
assert st.count(b"\n") - crlf == 0, "bare LF leaked"
io.open(ST, "wb").write(st)
compile(st.decode("utf-8"), ST, "exec")
print("  COMPILE OK, CRLF=%d" % crlf)


# ============================================================
# 2) sql/views.py (LF) —— context 统计 + 渲染前表名兜底
# ============================================================
print("=" * 70)
print("PATCH 2: %s" % VW)
bak(VW)
vw = io.open(VW, "rb").read()
lf = "\n"

OLD2A = (
    "    ddl_sync_as_target = None" + lf +
    "    ddl_sync_as_source = []" + lf +
    "    mirror_sql_content = None" + lf +
    "    try:" + lf
)
NEW2A = (
    "    ddl_sync_as_target = None" + lf +
    "    ddl_sync_as_source = []" + lf +
    "    mirror_sql_content = None" + lf +
    "    ## CUSTOM-MODIFIED: 2026-11-23 @ mavis" + lf +
    "    ## 关联: docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md" + lf +
    "    ## 详情页要区分「同步判定记录数」与「真的生成了几个镜像工单」" + lf +
    "    ## (skipped/failed 时 target_workflow 为 None, 不该算进镜像工单数)" + lf +
    "    ddl_sync_mirror_count = 0" + lf +
    "    try:" + lf
)
vw = sub(vw, OLD2A, NEW2A, "2a 初始化 ddl_sync_mirror_count", VW)

OLD2B = (
    "        ddl_sync_as_source = list(" + lf +
    "            DdlSyncHistory.objects" + lf +
    "            .filter(source_workflow_id=workflow_id)" + lf +
    "            .select_related(" + lf +
    '                "pair", "target_workflow", "target_workflow__instance",' + lf +
    "            )" + lf +
    '            .order_by("-created_at")[:50]' + lf +
    "        )" + lf
)
NEW2B = OLD2B + (
    "        ## CUSTOM-MODIFIED: 2026-11-23 渲染前补表名 + 统计镜像工单数 @ mavis" + lf +
    "        ## 关联: docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md" + lf +
    "        ## 1) 表名兜底: 历史 history 行 table_name 是 '(未识别)', 用 ddl_text 在**内存里**" + lf +
    "        ##    重新解析补上 —— **不写库** (历史数据不用刷, 跟 E3 审计日志 schema 归一化同套路)" + lf +
    "        ## 2) 镜像工单计数: 只算 target_workflow_id 非空的" + lf +
    "        try:" + lf +
    "            from sql.extensions.ddl_sync.services.sync_trigger import (" + lf +
    "                _extract_statement_table," + lf +
    "            )" + lf +
    "" + lf +
    "            for _h in ddl_sync_as_source:" + lf +
    '                if not _h.table_name or _h.table_name == "(未识别)":' + lf +
    '                    _t = _extract_statement_table(_h.ddl_text or "", loose=True)' + lf +
    "                    if _t:" + lf +
    "                        _h.table_name = _t" + lf +
    "                if _h.target_workflow_id:" + lf +
    "                    ddl_sync_mirror_count += 1" + lf +
    "        except Exception:" + lf +
    "            logger.warning(" + lf +
    '                "ddl_sync: 补表名/统计镜像工单数失败 (不影响页面渲染)",' + lf +
    "                exc_info=True," + lf +
    "            )" + lf
)
vw = sub(vw, OLD2B, NEW2B, "2b 渲染前表名兜底 + 计数", VW)

OLD2C = (
    '        "ddl_sync_as_source": ddl_sync_as_source,' + lf
)
NEW2C = (
    '        "ddl_sync_as_source": ddl_sync_as_source,' + lf +
    '        "ddl_sync_mirror_count": ddl_sync_mirror_count,' + lf
)
vw = sub(vw, OLD2C, NEW2C, "2c context 加 ddl_sync_mirror_count", VW)

crlf2 = vw.count(b"\r\n")
assert crlf2 == 0, "views.py 本来是 LF 文件, 不该出现 CRLF: %d" % crlf2
io.open(VW, "wb").write(vw)
compile(vw.decode("utf-8"), VW, "exec")
print("  COMPILE OK, bare_LF=%d" % (vw.count(b"\n") - crlf2))


# ============================================================
# 3) sql/templates/detail.html (CRLF) —— 4 处展示修
# ============================================================
print("=" * 70)
print("PATCH 3: %s" % HT)
bak(HT)
ht = io.open(HT, "rb").read()
c = "\r\n"

OLD3 = (
    '<div class="alert alert-warning" style="margin-top: 10px;">' + c +
    "    <strong>\U0001f4e1 DDL 跨库同步 - 已配置</strong>" + c +
    '    &nbsp; <span class="label label-default">联动中</span>' + c +
    '    <p style="margin-top: 8px; margin-bottom: 4px;">' + c +
    "        本工单已配置跨库同步, 共触发 <strong>{{ ddl_sync_as_source|length }}</strong> 个镜像工单:" + c +
    "    </p>" + c +
    '    <ul style="margin-bottom: 0;">' + c +
    "        {% for h in ddl_sync_as_source %}" + c +
    "        <li>" + c +
    "            镜像工单" + c +
    '            <a href="/detail/{{ h.target_workflow_id }}/" target="_blank">' + c +
    "                wf#{{ h.target_workflow_id }} ({{ h.target_workflow.workflow_name }})" + c +
    "            </a>" + c +
    "            → <code>{{ h.target_workflow.instance.instance_name }} / {{ h.target_workflow.db_name }}</code>" + c +
    "            · 状态" + c +
    '            <span class="label label-{% if h.sync_status == \'synced\' %}success{% elif h.sync_status == \'failed\' or h.sync_status == \'rolled_back\' %}danger{% elif h.sync_status == \'syncing\' %}info{% elif h.sync_status == \'skipped\' %}warning{% else %}default{% endif %}">' + c +
    "                {{ h.get_sync_status_display }}" + c +
    "            </span>" + c +
    "            · 表 <code>{{ h.table_name }}</code>" + c +
    "        </li>" + c +
    "        {% endfor %}" + c +
    "    </ul>" + c +
    "</div>" + c
)

NEW3 = (
    "<!-- CUSTOM-MODIFIED: 2026-11-23 详情页跨库同步块 4 处展示修 @ mavis -->" + c +
    "<!-- 关联: docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md -->" + c +
    "<!-- 1) 状态后面补渲染真实原因 (error_message) —— 枚举标签是固定文案, 会误导 DBA -->" + c +
    "<!-- 2) target_workflow 为 None 时不渲染 'wf#None () -> /' -->" + c +
    "<!-- 3) 文案区分「同步判定条数」与「真的生成了几个镜像工单」 -->" + c +
    "<!-- 4) 表名由 view 在渲染前兜底补齐 (历史 '(未识别)' 也能补) -->" + c +
    '<div class="alert {% if ddl_sync_mirror_count %}alert-warning{% else %}alert-info{% endif %}" style="margin-top: 10px;">' + c +
    "    <strong>\U0001f4e1 DDL 跨库同步 - 已配置</strong>" + c +
    '    &nbsp; <span class="label label-default">{% if ddl_sync_mirror_count %}联动中{% else %}已判定{% endif %}</span>' + c +
    '    <p style="margin-top: 8px; margin-bottom: 4px;">' + c +
    "        本工单已配置跨库同步, 共 <strong>{{ ddl_sync_as_source|length }}</strong> 条同步判定, 其中 <strong>{{ ddl_sync_mirror_count|default:0 }}</strong> 条已生成镜像工单:" + c +
    "    </p>" + c +
    '    <ul style="margin-bottom: 0;">' + c +
    "        {% for h in ddl_sync_as_source %}" + c +
    "        <li>" + c +
    "            {% if h.target_workflow_id %}" + c +
    "            镜像工单" + c +
    '            <a href="/detail/{{ h.target_workflow_id }}/" target="_blank">' + c +
    "                wf#{{ h.target_workflow_id }} ({{ h.target_workflow.workflow_name }})" + c +
    "            </a>" + c +
    "            → <code>{{ h.target_workflow.instance.instance_name }} / {{ h.target_workflow.db_name }}</code>" + c +
    "            {% else %}" + c +
    '            <span class="text-muted">未生成镜像工单</span>' + c +
    "            {% endif %}" + c +
    "            · 状态" + c +
    '            <span class="label label-{% if h.sync_status == \'synced\' %}success{% elif h.sync_status == \'failed\' or h.sync_status == \'rolled_back\' %}danger{% elif h.sync_status == \'syncing\' %}info{% elif h.sync_status == \'skipped\' %}warning{% else %}default{% endif %}">' + c +
    "                {{ h.get_sync_status_display }}" + c +
    "            </span>" + c +
    "            {% if h.error_message %}" + c +
    '            · 原因 <span style="color:#a94442;">{{ h.error_message }}</span>' + c +
    "            {% endif %}" + c +
    "            · 表 <code>{{ h.table_name }}</code>" + c +
    "        </li>" + c +
    "        {% endfor %}" + c +
    "    </ul>" + c +
    "</div>" + c
)

ht = sub(ht, OLD3, NEW3, "3 跨库同步块 4 处展示修", HT)

crlf3 = ht.count(b"\r\n")
assert ht.count(b"\n") - crlf3 == 0, "detail.html bare LF leaked"
io.open(HT, "wb").write(ht)
print("  CRLF=%d" % crlf3)

print("=" * 70)
print("ALL PATCHES OK")
