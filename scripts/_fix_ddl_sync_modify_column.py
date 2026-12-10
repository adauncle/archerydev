# -*- coding: utf-8 -*-
"""#5233 修复 —— 改 CRLF 文件 (二进制读写, 保住 CRLF)

1) sync_trigger.py:
   - 剥掉 Doris 侧不支持的列级子句 (MODIFY/CHANGE/DROP/ALTER COLUMN, ADD INDEX/KEY/...)
   - error_message 写真实失败原因, 联动说明挪到 sync_note
2) detail.html:
   - 「错误信息」(真实原因) 与「联动说明」分开显示

纪律: CRLF 文件必须用二进制/显式 \\r\\n 替换, 文本模式会把整文件转成 LF。
"""
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = r"G:\MiniMax工作空间\archery_dev"

EDITS = []

# ============================================================ sync_trigger.py
ST = r"sql\extensions\ddl_sync\services\sync_trigger.py"

# ---------------------------------------------------------------- 1. 新增列级子句识别
EDITS.append((
    ST,
    r'''def _is_mysql_only_part(part: str) -> bool:
    """这个列定义片段是不是 MySQL 专有子句 (Doris 语法错, 要剥掉)。"""
    p = part.strip()
    return any(pat.match(p) for pat in _MYSQL_ONLY_PART_PATTERNS)
''',
    r'''def _is_mysql_only_part(part: str) -> bool:
    """这个列定义片段是不是 MySQL 专有子句 (Doris 语法错, 要剥掉)。"""
    p = part.strip()
    return any(pat.match(p) for pat in _MYSQL_ONLY_PART_PATTERNS)


# ===== Doris 侧不做的「列级子句」 =====
## CUSTOM-MODIFIED: 2026-12-10 @ mavis
## 关联: docs/changelogs/2026-12-10_ddl-sync-doris-modify-column-strip.md
## 业务: 生产 wf#5233 (Doris 跨库同步镜像工单) 失败 ——
##       源工单一条 ALTER 里既有 ADD COLUMN 又有 MODIFY COLUMN,
##       翻译层只剥 MySQL 专有的「表选项」, 不剥「列级子句」,
##       MODIFY COLUMN 被原样发给 Doris -> Doris 拒 (errCode=2, value column 不支持 NOT NULL)
##       -> Doris 的 ALTER 是原子的, 同一条 ALTER 里的 5 个 ADD COLUMN 一起回滚。
## 修法: 列级子句 (MODIFY/CHANGE/DROP/ALTER COLUMN) 与索引/约束 (ADD INDEX/KEY/...)
##       整段剥掉不发送, 其余 ADD COLUMN 照发 (产品负责人 2026-12-10 拍板方案 A),
##       与本层既有口径「Doris 侧只同步 ADD COLUMN 与 DELETE」一致。

## 改列 / 删列 / 改默认值类子句的头关键字
_DORIS_UNSUPPORTED_ALTER_HEADS = ("MODIFY", "CHANGE", "DROP", "ALTER")

## ADD 后面的索引 / 约束关键字 (Doris 建的是 inverted index, 与 MySQL B-tree 语义不同)
_DORIS_UNSUPPORTED_INDEX_HEADS = (
    "INDEX", "KEY", "PRIMARY", "UNIQUE",
    "CONSTRAINT", "FOREIGN", "CHECK", "FULLTEXT", "SPATIAL",
)


def _doris_unsupported_part(part: str) -> str:
    """这个片段是不是 Doris 侧不做的子句? 返回子句名 (空串 = 保留)。

    ## CUSTOM-MODIFIED: 2026-12-10 @ mavis
    ## 关联: docs/changelogs/2026-12-10_ddl-sync-doris-modify-column-strip.md

    识别两类:
      1. 改列 / 删列 / 改默认值:
         MODIFY [COLUMN] / CHANGE [COLUMN] / DROP [COLUMN] / ALTER COLUMN
      2. 索引 / 约束:
         ADD INDEX / ADD KEY / ADD UNIQUE KEY / ADD CONSTRAINT / ...

    防误伤:
      - 反引号包着的头 token (`` `drop` ``) 一定是列名, 不是子句关键字 -> 一律保留
      - 关键字后面至少还要有 2 个 token 才算子句 (避免 `drop int` 这种列名被误删)
    """
    toks = part.split()
    if not toks:
        return ""
    first = toks[0]
    if first.startswith("`"):
        # 反引号包着的是列名 (如 `drop` INT), 不是子句关键字
        return ""
    head = first.upper()
    if head == "ADD":
        if len(toks) >= 2:
            kw = toks[1].upper().strip("`")
            if kw in _DORIS_UNSUPPORTED_INDEX_HEADS:
                return "ADD %s" % kw
        return ""
    if head in _DORIS_UNSUPPORTED_ALTER_HEADS:
        if len(toks) < 2:
            return ""
        second = toks[1].upper().strip("`")
        if head == "DROP" and second in _DORIS_UNSUPPORTED_INDEX_HEADS:
            return head
        if second == "COLUMN" or len(toks) >= 3:
            return head
    return ""


def _doris_unsupported_part_reason(kind: str) -> str:
    """被剥掉的子句 -> 给 DBA 看的原因文案。"""
    if kind in ("MODIFY", "CHANGE", "ALTER"):
        return (
            "%s COLUMN 子句未同步到 Doris: Doris 的 value column 不支持 NOT NULL, "
            "改列 / 改默认值语义也与 MySQL 不同 (该层只同步 ADD COLUMN 与 DELETE)" % kind
        )
    if kind == "DROP":
        return "DROP COLUMN 子句未同步到 Doris: 该层只同步 ADD COLUMN 与 DELETE"
    if kind.startswith("ADD "):
        return (
            "%s 子句未同步到 Doris: Doris 建的是 inverted index, "
            "与 MySQL B-tree 索引语义不同" % kind
        )
    return "%s 子句未同步到 Doris" % kind
''',
))

# ---------------------------------------------------------------- 2. 翻译层剥列级子句
EDITS.append((
    ST,
    r'''def _to_doris_add_column(coldef: str, target_table: str) -> tuple:
    """MySQL ADD COLUMN -> Doris ADD COLUMN。

    剥掉 MySQL 专有子句 (ALGORITHM/LOCK/ENGINE/ROW_FORMAT/CHARSET/COLLATE/FIRST ...),
    保留 COMMENT / AFTER / NOT NULL / DEFAULT。

    ## CUSTOM-MODIFIED: 2026-11-27 varchar/char -> varchar(65533) @ mavis
    ## 关联: docs/changelogs/2026-11-27_ddl-sync-doris-varchar-65533.md
    ## 业务: 产品负责人要求源工单新增的 varchar()/char() 列, 在 Doris 镜像工单里
    ##   统一落成 varchar(65533) (Doris 的 VARCHAR 上限)。详见 _widen_varchar_to_doris_max。

    Returns:
        (sql, note)  sql 空串 = 转换失败;  note = 转换说明 (写日志用)
    """
    parts = _split_top_level(coldef)
    kept, dropped, widened = [], [], []
    for part in parts:
        if _is_mysql_only_part(part):
            dropped.append(part)
            continue
        # FIRST 是**列位置** (Doris 不支持把值列加到第一列:
        #   "Can't add value column as First column"), 它跟在列定义里,
        #   不是逗号分隔的独立一段 -> 要在段内剥掉
        new_part = re.sub(r"\s+FIRST\b", "", part, flags=re.IGNORECASE).strip()
        if new_part != part:
            dropped.append("FIRST")
            part = new_part
        # ★ varchar(n)/char(n) -> varchar(65533)
        part, widen_note = _widen_varchar_to_doris_max(part)
        if widen_note:
            widened.append(widen_note)
        if part:
            kept.append(part)
    if not kept:
        return "", "列定义全是 MySQL 专有子句 (%s), 无法转换" % ", ".join(dropped)
    sql = "ALTER TABLE `%s` ADD COLUMN %s;" % (target_table, ", ".join(kept))
    note = ""
    if dropped:
        note = "已剥离 MySQL 专有子句: %s" % ", ".join(dropped)
    if widened:
        note = (note + "; " if note else "") + "字符列长度统一放大到 Doris 上限: %s" % "; ".join(widened)
    return sql, note
''',
    r'''def _convert_doris_add_column(coldef: str, target_table: str) -> dict:
    """MySQL ADD COLUMN -> Doris ADD COLUMN (结构化结果)。

    ## CUSTOM-MODIFIED: 2026-12-10 剥掉列级子句 @ mavis
    ## 关联: docs/changelogs/2026-12-10_ddl-sync-doris-modify-column-strip.md
    ## 业务: 生产 wf#5233 —— MODIFY COLUMN 原样发给 Doris, Doris 拒收
    ##       (errCode=2, value column 不支持 NOT NULL), 而 Doris 的 ALTER 是原子的,
    ##       同一条 ALTER 里的 5 个 ADD COLUMN 一起回滚。
    ## 修法: 列级子句 (MODIFY/CHANGE/DROP/ALTER COLUMN) 与索引/约束 (ADD INDEX/KEY/...)
    ##       整段剥掉不发送, 其余 ADD COLUMN 照发 (产品负责人 2026-12-10 拍板方案 A)。

    ## CUSTOM-MODIFIED: 2026-11-27 varchar/char -> varchar(65533) @ mavis
    ## 关联: docs/changelogs/2026-11-27_ddl-sync-doris-varchar-65533.md
    ## 业务: 产品负责人要求源工单新增的 varchar()/char() 列, 在 Doris 镜像工单里
    ##   统一落成 varchar(65533) (Doris 的 VARCHAR 上限)。详见 _widen_varchar_to_doris_max。

    Returns:
        {
          "sql": str,             # 发给 Doris 的 ALTER (空串 = 转换失败)
          "note": str,            # 转换说明 (写日志用)
          "dropped_parts": list,  # [(片段原文, 剥掉原因), ...] 被剥掉的列级子句
        }
    """
    parts = _split_top_level(coldef)
    kept, dropped, widened = [], [], []
    dropped_parts = []
    for part in parts:
        # ★ 列级子句 (MODIFY/CHANGE/DROP/ALTER COLUMN, ADD INDEX/KEY/...) 整段剥掉
        unsupported = _doris_unsupported_part(part)
        if unsupported:
            dropped_parts.append((part, _doris_unsupported_part_reason(unsupported)))
            continue
        if _is_mysql_only_part(part):
            dropped.append(part)
            continue
        # FIRST 是**列位置** (Doris 不支持把值列加到第一列:
        #   "Can't add value column as First column"), 它跟在列定义里,
        #   不是逗号分隔的独立一段 -> 要在段内剥掉
        new_part = re.sub(r"\s+FIRST\b", "", part, flags=re.IGNORECASE).strip()
        if new_part != part:
            dropped.append("FIRST")
            part = new_part
        # ★ varchar(n)/char(n) -> varchar(65533)
        part, widen_note = _widen_varchar_to_doris_max(part)
        if widen_note:
            widened.append(widen_note)
        if part:
            kept.append(part)
    if not kept:
        return {
            "sql": "",
            "note": "列定义全是 MySQL 专有/不支持的子句 (%s), 无法转换" % ", ".join(dropped),
            "dropped_parts": dropped_parts,
        }
    sql = "ALTER TABLE `%s` ADD COLUMN %s;" % (target_table, ", ".join(kept))
    note = ""
    if dropped:
        note = "已剥离 MySQL 专有子句: %s" % ", ".join(dropped)
    if dropped_parts:
        note = (note + "; " if note else "") + "已跳过 Doris 侧不支持的列级子句: %s" % (
            "; ".join(p for p, _r in dropped_parts))
    if widened:
        note = (note + "; " if note else "") + "字符列长度统一放大到 Doris 上限: %s" % "; ".join(widened)
    return {"sql": sql, "note": note, "dropped_parts": dropped_parts}


def _to_doris_add_column(coldef: str, target_table: str) -> tuple:
    """MySQL ADD COLUMN -> Doris ADD COLUMN (兼容入口, 只返回 (sql, note))。

    剥掉 MySQL 专有子句 (ALGORITHM/LOCK/ENGINE/ROW_FORMAT/CHARSET/COLLATE/FIRST ...)
    与 Doris 侧不支持的列级子句 (MODIFY/CHANGE/DROP/ALTER COLUMN, ADD INDEX/KEY/...),
    保留 COMMENT / AFTER / NOT NULL / DEFAULT。

    Returns:
        (sql, note)  sql 空串 = 转换失败;  note = 转换说明 (写日志用)
    """
    result = _convert_doris_add_column(coldef, target_table)
    return result["sql"], result["note"]
''',
))

# ---------------------------------------------------------------- 3. _sync_doris_pair 记审计
EDITS.append((
    ST,
    r'''        for target_table in existing:
            if stmt["kind"] == "add_column":
                sql, note = _to_doris_add_column(stmt["coldef"], target_table)
            else:
                sql, note = _to_doris_delete(stmt.get("rest", ""), target_table)
            if not sql:
                skipped.append((table, stmt.get("full", ""), note or "语句转换失败"))
                continue
            kept.append((table, target_table, sql, stmt.get("full", ""), note))
''',
    r'''        for target_table in existing:
            dropped_parts = []
            if stmt["kind"] == "add_column":
                ## CUSTOM-MODIFIED: 2026-12-10 用结构化转换结果 @ mavis
                ## 关联: docs/changelogs/2026-12-10_ddl-sync-doris-modify-column-strip.md
                ## 要拿到「被剥掉的列级子句」, 好单独留一条 skipped 审计 ——
                ## DBA 得能看到「这张表有一段子句没同步到 Doris」,
                ## 而不是只看到 synced 就以为两边结构完全一致。
                _conv = _convert_doris_add_column(stmt["coldef"], target_table)
                sql, note = _conv["sql"], _conv["note"]
                dropped_parts = _conv["dropped_parts"]
            else:
                sql, note = _to_doris_delete(stmt.get("rest", ""), target_table)
            if not sql:
                skipped.append((table, stmt.get("full", ""), note or "语句转换失败"))
                continue
            kept.append((table, target_table, sql, stmt.get("full", ""), note))
            ## CUSTOM-MODIFIED: 2026-12-10 被剥掉的列级子句单独留审计 @ mavis
            ## 关联: docs/changelogs/2026-12-10_ddl-sync-doris-modify-column-strip.md
            if dropped_parts:
                skipped.append((
                    table, stmt.get("full", ""),
                    "以下子句未同步到 Doris (其余子句已同步): %s" % "; ".join(
                        "%s —— %s" % (p, r) for p, r in dropped_parts),
                ))
''',
))

# ---------------------------------------------------------------- 4. 真实失败原因抽取
EDITS.append((
    ST,
    r'''@receiver(post_save, sender=SqlWorkflow)
def target_workflow_status_handler(sender, instance, created, **kwargs):
''',
    r'''def _extract_target_failure_reason(target_workflow) -> str:
    """从镜像工单的执行记录里抽**真实失败原因** (引擎原始报错)。

    ## CUSTOM-MODIFIED: 2026-12-10 @ mavis
    ## 关联: docs/changelogs/2026-12-10_ddl-sync-error-message-real-reason.md
    ## 业务: DdlSyncHistory.error_message 装的是「联动动作说明」, 不是失败原因 ——
    ##       生产 wf#5233 详情页红字写的是 "镜像工单 #5233 status=workflow_exception
    ##       → DdlSyncHistory 联动切 failed", 真正的 Doris 报错
    ##       (Can not change from nullable to non-nullable) 藏在执行记录里。
    ## 修法: execute_result 里存着逐条语句的执行结果, 取第一条报错的 errormessage。

    Returns:
        str  抽不到时按工单状态给一句人话 (不返回空串 —— 空串会让页面什么都不显示)
    """
    status = getattr(target_workflow, "status", "") or ""
    fallback = {
        "workflow_exception": "镜像工单执行异常, 未取到具体报错",
        "workflow_reject": "镜像工单被拒绝",
        "workflow_abort": "镜像工单被中止",
    }.get(status, "镜像工单未成功 (status=%s)" % status)

    try:
        content = SqlWorkflowContent.objects.filter(workflow=target_workflow).first()
        raw = (getattr(content, "execute_result", "") or "").strip()
        if not raw:
            return fallback
        rows = json.loads(raw)
        if not isinstance(rows, list):
            return fallback
        # 第一轮: errlevel 非 0 的报错行; 第二轮: 任何带报错文案的行
        for want_errlevel in (True, False):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                msg = (row.get("errormessage") or "").strip()
                if not msg:
                    continue
                try:
                    errlevel = int(row.get("errlevel") or 0)
                except (TypeError, ValueError):
                    errlevel = 0
                if want_errlevel and errlevel == 0:
                    continue
                return msg
        return fallback
    except Exception:
        logger.exception(
            "ddl_sync._extract_target_failure_reason: 抽取失败 target_wf=%s",
            getattr(target_workflow, "id", "?"),
        )
        return fallback


@receiver(post_save, sender=SqlWorkflow)
def target_workflow_status_handler(sender, instance, created, **kwargs):
''',
))

# ---------------------------------------------------------------- 5. handler 写字段
EDITS.append((
    ST,
    r'''                if new_sync_status != 'synced':
                    h.error_message = (
                        (h.error_message + '\n') if h.error_message else ''
                    ) + f'镜像工单 #{instance.id} status={instance.status} → DdlSyncHistory 联动切 {new_sync_status}'
''',
    r'''                ## CUSTOM-MODIFIED: 2026-12-10 error_message 写真实失败原因 @ mavis
                ## 关联: docs/changelogs/2026-12-10_ddl-sync-error-message-real-reason.md
                ## 业务: 原来写的是「联动动作说明」(镜像工单 #5233 status=workflow_exception
                ##       → DdlSyncHistory 联动切 failed), 不是失败原因 ——
                ##       DBA 看到的红字是平台自己干了什么, 看不到错在哪。
                ## 修法: error_message = 引擎原始报错 (从镜像工单执行记录里抽),
                ##       联动说明挪到 sync_note 字段, 页面两者分开显示。
                ## D25 语义保留: synced 成功联动不污染 error_message 字段
                ##       (业务方会误以为出错了)。
                if new_sync_status != 'synced':
                    h.error_message = _extract_target_failure_reason(instance)
                    h.sync_note = (
                        f'镜像工单 #{instance.id} status={instance.status} → '
                        f'DdlSyncHistory 联动切 {new_sync_status}'
                    )
''',
))

# ============================================================ detail.html
DH = r"sql\templates\detail.html"

# 镜像工单块: 错误信息 + 联动说明
EDITS.append((
    DH,
    r'''        <p style="margin-bottom: 0; color: #a94442;">
            <strong>错误信息:</strong> {{ ddl_sync_as_target.error_message }}
        </p>
      {% endif %}
    {% endif %}
</div>
''',
    r'''        <p style="margin-bottom: 0; color: #a94442;">
            <strong>错误信息:</strong> {{ ddl_sync_as_target.error_message }}
        </p>
      {% endif %}
    {% endif %}
    {# CUSTOM-MODIFIED: 2026-12-10 联动说明与失败原因分开显示 @ mavis #}
    {# 关联: docs/changelogs/2026-12-10_ddl-sync-error-message-real-reason.md #}
    {# 业务: 「错误信息」原来装的是「联动动作说明」(镜像工单 #5233 status=... → 联动切 failed), #}
    {#       不是失败原因。现在 error_message 装真实原因, 联动说明挪到 sync_note。 #}
    {% if ddl_sync_as_target.sync_note %}
      {% if ddl_sync_as_target.sync_status == 'failed' or ddl_sync_as_target.sync_status == 'skipped' or ddl_sync_as_target.sync_status == 'rolled_back' %}
        <p style="margin-bottom: 0; color: #a94442;">
            <strong>联动说明:</strong> {{ ddl_sync_as_target.sync_note }}
        </p>
      {% endif %}
    {% endif %}
</div>
''',
))

# 源工单「已配置」块: 原因 + 联动说明
EDITS.append((
    DH,
    r'''            {% if h.error_message %}
                {% if h.sync_status == 'failed' or h.sync_status == 'rolled_back' or h.sync_status == 'skipped' %}
            · 原因 <span style="color:#a94442;">{{ h.error_message }}</span>
                {% endif %}
            {% endif %}
''',
    r'''            {% if h.error_message %}
                {% if h.sync_status == 'failed' or h.sync_status == 'rolled_back' or h.sync_status == 'skipped' %}
            · 原因 <span style="color:#a94442;">{{ h.error_message }}</span>
                {% endif %}
            {% endif %}
            {# CUSTOM-MODIFIED: 2026-12-10 联动说明另起一行 @ mavis #}
            {# 关联: docs/changelogs/2026-12-10_ddl-sync-error-message-real-reason.md #}
            {% if h.sync_note %}
                {% if h.sync_status == 'failed' or h.sync_status == 'rolled_back' or h.sync_status == 'skipped' %}
            · 联动说明 <span style="color:#a94442;">{{ h.sync_note }}</span>
                {% endif %}
            {% endif %}
''',
))

# ============================================================ 执行
for rel, old, new in EDITS:
    path = ROOT + "\\" + rel
    with open(path, "rb") as f:
        data = f.read()
    old_b = old.replace("\n", "\r\n").encode("utf-8")
    new_b = new.replace("\n", "\r\n").encode("utf-8")
    cnt = data.count(old_b)
    if cnt != 1:
        print("!! %s 命中 %d 次 (期望 1) —— 已跳过" % (rel, cnt))
        sys.exit(1)
    data = data.replace(old_b, new_b)
    with open(path, "wb") as f:
        f.write(data)
    print("OK  %-60s  +%d bytes" % (rel, len(new_b) - len(old_b)))

# ============================================================ 校验: 无乱码 + CRLF 保持
for rel in (ST, DH):
    path = ROOT + "\\" + rel
    with open(path, "rb") as f:
        b = f.read()
    crlf = b.count(b"\r\n")
    lf = b.count(b"\n")
    bad = b.count(b"\xef\xbf\xbd")
    print("CHECK %-60s CRLF=%-6d bare_LF=%-4d U+FFFD=%d" % (rel, crlf, lf - crlf, bad))
    if bad:
        print("!! 出现替换字符, 退出")
        sys.exit(1)
print("ALL OK")
