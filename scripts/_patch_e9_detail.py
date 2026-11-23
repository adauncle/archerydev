# -*- coding: utf-8 -*-
"""E9 补丁 —— 跨库同步块只展示真的生成了镜像工单的条目。

改两个文件 (行尾不同, 分别处理):
  - sql/views.py                        (LF)
  - sql/templates/detail.html           (CRLF)

全程二进制精确替换 + 命中数断言。
"""
import sys

VW = "sql/views.py"
TPL = "sql/templates/detail.html"

vw = open(VW, "rb").read()
tpl = open(TPL, "rb").read()
vw0, tpl0 = len(vw), len(tpl)


def sub(data, old, new, cnt=1, tag=""):
    o = old.encode("utf-8")
    n = new.encode("utf-8")
    got = data.count(o)
    if got != cnt:
        raise SystemExit("[%s] 命中数不对: 期望 %d 实际 %d\n--- old ---\n%s" % (tag, cnt, got, old[:400]))
    return data.replace(o, n)


# ================= views.py =================

# --- 1) 初始化: ddl_sync_mirror_count -> ddl_sync_block_state ---
vw = sub(
    vw,
    "    ## CUSTOM-MODIFIED: 2026-11-23 @ mavis\n"
    "    ## 关联: docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md\n"
    "    ## 详情页要区分「同步判定记录数」与「真的生成了几个镜像工单」\n"
    "    ## (skipped/failed 时 target_workflow 为 None, 不该算进镜像工单数)\n"
    "    ddl_sync_mirror_count = 0\n",
    "    ## CUSTOM-MODIFIED: 2026-11-23 E9 @ mavis\n"
    "    ## 关联: docs/changelogs/2026-11-23_ddl-sync-detail-only-mirror-workflows.md\n"
    "    ## 跨库同步块**只展示真的生成了镜像工单的条目** (2026-09-02 原始设计如此)\n"
    "    ## ddl_sync_block_state: done / progress / failed —— 徽标与 alert 颜色按镜像工单真实状态汇总\n"
    "    ddl_sync_block_state = \"done\"\n",
    tag="VW-1 初始化",
)

# --- 2) 查询过滤: 只留生成了镜像工单的 ---
vw = sub(
    vw,
    "        ddl_sync_as_source = list(\n"
    "            DdlSyncHistory.objects\n"
    "            .filter(source_workflow_id=workflow_id)\n"
    "            .select_related(\n",
    "        ddl_sync_as_source = list(\n"
    "            DdlSyncHistory.objects\n"
    "            .filter(source_workflow_id=workflow_id)\n"
    "            ## CUSTOM-MODIFIED: 2026-11-23 E9 @ mavis\n"
    "            ## 关联: docs/changelogs/2026-11-23_ddl-sync-detail-only-mirror-workflows.md\n"
    "            ## 只留真的生成了镜像工单的记录 —— 没生成镜像工单的**不展示**\n"
    "            ## (不能改成按 sync_status 过滤: failed 的镜像工单必须让 DBA 看见)\n"
    "            .exclude(target_workflow_id=None)\n"
    "            .select_related(\n",
    tag="VW-2 查询过滤",
)

# --- 3) 镜像工单计数 -> 块状态汇总 ---
vw = sub(
    vw,
    "        ## CUSTOM-MODIFIED: 2026-11-23 渲染前补表名 + 统计镜像工单数 @ mavis\n"
    "        ## 关联: docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md\n"
    "        ## 1) 表名兜底: 历史 history 行 table_name 是 '(未识别)', 用 ddl_text 在**内存里**\n"
    "        ##    重新解析补上 —— **不写库** (历史数据不用刷, 跟 E3 审计日志 schema 归一化同套路)\n"
    "        ## 2) 镜像工单计数: 只算 target_workflow_id 非空的\n"
    "        try:\n"
    "            from sql.extensions.ddl_sync.services.sync_trigger import (\n"
    "                _extract_statement_table,\n"
    "            )\n"
    "\n"
    "            for _h in ddl_sync_as_source:\n"
    "                if not _h.table_name or _h.table_name == \"(未识别)\":\n"
    "                    _t = _extract_statement_table(_h.ddl_text or \"\", loose=True)\n"
    "                    if _t:\n"
    "                        _h.table_name = _t\n"
    "                if _h.target_workflow_id:\n"
    "                    ddl_sync_mirror_count += 1\n"
    "        except Exception:\n"
    "            logger.warning(\n"
    "                \"ddl_sync: 补表名/统计镜像工单数失败 (不影响页面渲染)\",\n"
    "                exc_info=True,\n"
    "            )\n",
    "        ## CUSTOM-MODIFIED: 2026-11-23 渲染前补表名 + 汇总块状态 @ mavis\n"
    "        ## 关联: docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md (表名兜底)\n"
    "        ##           docs/changelogs/2026-11-23_ddl-sync-detail-only-mirror-workflows.md (块状态)\n"
    "        ## 1) 表名兜底: 历史 history 行 table_name 是 '(未识别)', 用 ddl_text 在**内存里**\n"
    "        ##    重新解析补上 —— **不写库** (历史数据不用刷, 跟 E3 审计日志 schema 归一化同套路)\n"
    "        ## 2) 块状态: failed/rolled_back -> 异常; pending/syncing -> 联动中; 全 synced -> 已完成\n"
    "        try:\n"
    "            from sql.extensions.ddl_sync.services.sync_trigger import (\n"
    "                _extract_statement_table,\n"
    "            )\n"
    "\n"
    "            _states = set()\n"
    "            for _h in ddl_sync_as_source:\n"
    "                if not _h.table_name or _h.table_name == \"(未识别)\":\n"
    "                    _t = _extract_statement_table(_h.ddl_text or \"\", loose=True)\n"
    "                    if _t:\n"
    "                        _h.table_name = _t\n"
    "                _states.add(_h.sync_status)\n"
    "            if _states & {\"failed\", \"rolled_back\"}:\n"
    "                ddl_sync_block_state = \"failed\"\n"
    "            elif _states & {\"pending\", \"syncing\"}:\n"
    "                ddl_sync_block_state = \"progress\"\n"
    "            else:\n"
    "                ddl_sync_block_state = \"done\"\n"
    "        except Exception:\n"
    "            logger.warning(\n"
    "                \"ddl_sync: 补表名/汇总块状态失败 (不影响页面渲染)\",\n"
    "                exc_info=True,\n"
    "            )\n",
    tag="VW-3 块状态汇总",
)

# --- 4) context ---
vw = sub(
    vw,
    '        "ddl_sync_mirror_count": ddl_sync_mirror_count,\n',
    '        "ddl_sync_block_state": ddl_sync_block_state,\n',
    tag="VW-4 context",
)

# ================= detail.html (CRLF) =================

START = b"{% if ddl_sync_as_source %}\r\n"
END = b"    <hr>\r\n"
i = tpl.find(START)
if i < 0:
    raise SystemExit("TPL: 找不到 ddl_sync_as_source 块起点")
j = tpl.find(END, i)
if j < 0:
    raise SystemExit("TPL: 找不到块终点 <hr>")
old_block = tpl[i:j]

NEW_BLOCK = (
    "{% if ddl_sync_as_source %}\r\n"
    "<!-- CUSTOM-MODIFIED: 源工单已配置跨库同步 alert 块 (W1-D4 §2.2 设计) @ 2026-09-02 @ mavis -->\r\n"
    "<!-- 2026-09-07 @ mavis 去掉 v0.5.0 版本号文案 -->\r\n"
    "<!-- CUSTOM-MODIFIED: 2026-11-23 详情页跨库同步块 4 处展示修 @ mavis -->\r\n"
    "<!-- 关联: docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md -->\r\n"
    "<!-- CUSTOM-MODIFIED: 2026-11-23 E9 这个块只展示真的生成了镜像工单的条目 @ mavis -->\r\n"
    "<!-- 关联: docs/changelogs/2026-11-23_ddl-sync-detail-only-mirror-workflows.md -->\r\n"
    "<!-- 1) 真实原因只对失败/终止态渲染 (历史 synced 行留着 D25 修复前的误导文案) -->\r\n"
    "<!-- 2) 每行必有镜像工单 —— view 已过滤, 一条都没有时整块不显示 -->\r\n"
    "<!-- 3) 徽标三态: 异常 / 联动中 / 已完成, 按镜像工单真实状态汇总 -->\r\n"
    "<!-- 4) 表名由 view 在渲染前兜底补齐 (历史空表名也能补) -->\r\n"
    "<div class=\"alert {% if ddl_sync_block_state == 'failed' %}alert-danger"
    "{% elif ddl_sync_block_state == 'progress' %}alert-warning{% else %}alert-success{% endif %}\" "
    "style=\"margin-top: 10px;\">\r\n"
    "    <strong>📡 DDL 跨库同步 - 已配置</strong>\r\n"
    "    &nbsp; <span class=\"label label-{% if ddl_sync_block_state == 'failed' %}danger"
    "{% elif ddl_sync_block_state == 'progress' %}warning{% else %}success{% endif %}\">"
    "{% if ddl_sync_block_state == 'failed' %}异常"
    "{% elif ddl_sync_block_state == 'progress' %}联动中{% else %}已完成{% endif %}</span>\r\n"
    "    <p style=\"margin-top: 8px; margin-bottom: 4px;\">\r\n"
    "        本工单已配置跨库同步, 共触发 <strong>{{ ddl_sync_as_source|length }}</strong> 个镜像工单:\r\n"
    "    </p>\r\n"
    "    <ul style=\"margin-bottom: 0;\">\r\n"
    "        {% for h in ddl_sync_as_source %}\r\n"
    "        <li>\r\n"
    "            镜像工单\r\n"
    "            <a href=\"/detail/{{ h.target_workflow_id }}/\" target=\"_blank\">\r\n"
    "                wf#{{ h.target_workflow_id }} ({{ h.target_workflow.workflow_name }})\r\n"
    "            </a>\r\n"
    "            → <code>{{ h.target_workflow.instance.instance_name }} / {{ h.target_workflow.db_name }}</code>\r\n"
    "            · 状态\r\n"
    "            <span class=\"label label-{% if h.sync_status == 'synced' %}success"
    "{% elif h.sync_status == 'failed' or h.sync_status == 'rolled_back' %}danger"
    "{% elif h.sync_status == 'syncing' %}info{% elif h.sync_status == 'skipped' %}warning"
    "{% else %}default{% endif %}\">\r\n"
    "                {{ h.get_sync_status_display }}\r\n"
    "            </span>\r\n"
    "            {% if h.error_message %}\r\n"
    "                {% if h.sync_status == 'failed' or h.sync_status == 'rolled_back' or h.sync_status == 'skipped' %}\r\n"
    "            · 原因 <span style=\"color:#a94442;\">{{ h.error_message }}</span>\r\n"
    "                {% endif %}\r\n"
    "            {% endif %}\r\n"
    "            · 表 <code>{{ h.table_name }}</code>\r\n"
    "        </li>\r\n"
    "        {% endfor %}\r\n"
    "    </ul>\r\n"
    "</div>\r\n"
    "{% endif %}\r\n"
    "\r\n"
).encode("utf-8")

tpl = tpl[:i] + NEW_BLOCK + tpl[j:]

# ================= 写回 + 断言 =================

assert "未生成镜像工单".encode("utf-8") not in tpl, "模板里还有「未生成镜像工单」字面量"
assert b"wf#None" not in tpl, "模板里有 wf#None 字面量"
assert "(未识别)".encode("utf-8") not in tpl, "模板里有 (未识别) 字面量"
assert b"ddl_sync_mirror_count" not in tpl, "模板还引用 ddl_sync_mirror_count"
assert b"ddl_sync_mirror_count" not in vw, "views.py 还引用 ddl_sync_mirror_count"
assert b".exclude(target_workflow_id=None)" in vw, "views.py 缺过滤"
assert b"ddl_sync_block_state" in vw and b"ddl_sync_block_state" in tpl

open(VW, "wb").write(vw)
open(TPL, "wb").write(tpl)

print("OK  views.py  %d -> %d bytes" % (vw0, len(vw)))
print("OK  detail.html %d -> %d bytes (旧块 %d -> 新块 %d)" % (tpl0, len(tpl), len(old_block), len(NEW_BLOCK)))
