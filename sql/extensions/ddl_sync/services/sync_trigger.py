"""R3 走当前配置 — 业务库 SqlWorkflow PASSED 触发同步镜像工单

## CUSTOM-MODIFIED: v0.5.0-alpha R3 走当前配置 + workflow_passed_handler signal @ 2026-09-01 @ mavis
设计参考: docs/designs/2026-09-01_ddl-sync-implementation-design.md §5

业务流:
  业务库 SqlWorkflow.status = 'workflow_review_pass' (current_status=1 PASSED)
  → post_save signal 触发 workflow_passed_handler
  → 找匹配库对 (source_instance + source_db + enabled=True)
  → 提取 table_name from sql_content
  → _should_sync() 白/黑名单判定
  → _apply_transform_rule() 转换 DDL
  → create_target_workflow() 创建历史库镜像工单 + 走 audit_setting 自动配置
  → DdlSyncHistory.objects.create(sync_status="syncing") 写审计

避坑 (W1-D3 §9.3 实战 5):
1. **signal handler 异常兜底**: 整个 try/except, 异常不能阻塞业务库 DDL 主流程
2. **zombie 检测**: poller.py 复用 ddl_gh_ost 实战 (/proc/<pid>/status State 字段)
3. **rollback 语义**: 镜像工单 failed → v0.4.5 drop 残留 IF EXISTS 走 no-op
4. **poller staleness**: 镜像工单执行超过 1h 没 update, 视为卡死, 自动标 failed
5. **端口探测**: target_instance 走 _detect_actual_mysql_port, fallback config port (8/31 fix)
"""

import json
import logging
import re
import time

from contextlib import nullcontext

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from sql.models import SqlWorkflow, SqlWorkflowContent
from sql.utils.workflow_audit import get_auditor, AuditException
from common.utils.const import WorkflowStatus, WorkflowType

from ..models import DdlSyncPair, DdlSyncHistory

logger = logging.getLogger("default")


# ===== 异常 (D22 新增) =====

class TargetGroupNotConfiguredError(Exception):
    """D22: DdlSyncPair 没配 target_group (镜像工单审批组), 镜像工单创建失败.

    业务: 镜像工单必须走历史库组审批流, 不允许 fallback 走业务组.
    修法: DBA 配库对时必填 target_group (DdlSyncPairForm.clean 校验).
    关联: docs/changelogs/2026-09-03_ddl-sync-w2-d22-mirror-target-group.md
    """
    pass


# ===== SQL 解析辅助 (跟 sql/views.py §_parse_first_alter 套路一致) =====
## CUSTOM-MODIFIED: 9/12 DBA-bug-5a regex 跟 views.py 对齐 (支持反引号 schema) @ 2026-09-12 @ mavis
## 关联: docs/changelogs/2026-09-12_dba-bug-5a-sync-trigger-regex-blacklist.md
## 根因 (9/12 11:35): 老 regex 漏修反引号 schema, 业务方 `` ALTER TABLE `hly_billing`.`consume_flow` ADD INDEX ``
## CUSTOM-MODIFIED: 9/17 DBA-bug-10 加 CREATE INDEX 识别 (等价 ALTER ADD INDEX) @ 2026-09-17 @ mavis
## 关联: docs/changelogs/2026-09-17_dba-bug-10-create-index-bypass-alter-check.md
## 根因 (9/17 16:59 wf#4849 实战): 业务方用 CREATE INDEX ... ON 业务表 (170万行) 绕过 ALTER 检测
##       镜像工单没触发 (CREATE INDEX 不匹配 _ALTER_PATTERN)
##                  → _extract_table_name 错返 'hly_billing' (不是 'consume_flow')
##                  → _should_sync 黑名单 miss (黑名单是 'consume_flow' 不是 'hly_billing')
##                  → 镜像工单 wf#4808 误生成, 业务方在历史库走 gh-ost 预检发现表不存在
## 实战踩坑: 9/11 DBA-bug-2 修 regex 一致性时只对齐了 2 个文件 (views.py + column_diff.py),
##         漏了第 3 个文件 sync_trigger.py:57-60, 9/12 实战又踩一次
## 修法: 跟 views.py _FIRST_ALTER_RE (sql/extensions/ddl_gh_ost/views.py:72-76) 完全对齐
##       加 DOTALL 防多行漏匹配 (跟 9/11 DBA-bug-2 一致)
## 实战新发现 (跨项目可复用): regex 跨文件一致性, 改一个 regex 修一个 bug 时, 必 grep 全代码库找同款
_ALTER_PATTERN = re.compile(
    r"^\s*ALTER\s+TABLE\s+`?(?P<schema>[^`\s.()]+(?:\.`?[^`\s.()]+`?)?`?\.)?`?"
    r"(?P<table>[^`\s(]+)`?",
    re.IGNORECASE | re.DOTALL,
)
# DBA-bug-10: CREATE INDEX 走单独 regex (跳过 idx_name + USING, 抓 ON 后面 table)
_CREATE_INDEX_PATTERN = re.compile(
    r"^\s*CREATE\s+(?:UNIQUE\s+|FULLTEXT\s+|SPATIAL\s+)?INDEX\s+`?[^`\s]+`?\s+"
    r"(?:USING\s+\w+\s+)?ON\s+"
    r"`?(?P<schema>[^`\s.()]+(?:\.`?[^`\s.()]+`?)?`?\.)?`?"
    r"(?P<table>[^`\s(]+)`?",
    re.IGNORECASE | re.DOTALL,
)


## CUSTOM-MODIFIED: 9/17 DDL-Sync-Bug-A 加 _extract_all_alters 扫所有 ALTER @ 2026-09-17 @ mavis
## 关联: docs/changelogs/2026-09-17_ddl-sync-multi-alter-mixed-blacklist.md
## 根因 (9/17 13:58 阿达叔叔确认): 老 _extract_table_name 只返第一个 ALTER, 多 ALTER 工单
##       (9/16 wf#4841 形态) 只看第一个
##       - blacklist 模式: 第一表在黑名单 → 整个工单不触发 (其他表也丢)
##       - whitelist 模式: 第一表不在白名单 → 整个工单不触发
##       即使触发, 镜像工单 ddl_text 是 sql_content 全文 (不过滤)
## 修法: 加 _extract_all_alters 返 list[{db, table, full}], workflow_passed_handler 循环每个 ALTER
##       独立判定白/黑名单, skipped ALTER 写 history (sync_status='skipped')
##       kept ALTER 拼新 sql_content 创建镜像工单 (只包含 kept 的 ALTER)
def _strip_sql_comment_lines(sql_content: str) -> str:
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
        if re.match(r"^\s*use\s+", stripped, re.IGNORECASE):
            continue
        lines.append(stripped)
    return "\n".join(lines)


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
            if re.match(r"^\s*use\s+", stripped, re.IGNORECASE):
                continue
            cleaned_lines.append(stripped)
        cleaned = "\n".join(cleaned_lines).strip()
        if not cleaned:
            continue
        result.append(cleaned)
    return result


def _extract_all_alters(sql_content: str) -> list:
    """提取 SQL 里所有 ALTER TABLE 的 table_name + 完整语句 (扫所有, 不只是第一个).

    Returns:
        list of {"db": str|None, "table": str|None, "full": str}
        空 SQL / 没 ALTER 返 []
    """
    result = []
    for cleaned in _split_statements(sql_content):
        m = _ALTER_PATTERN.match(cleaned)
        if not m:
            # DBA-bug-10: CREATE INDEX 走单独 regex (等价 ALTER TABLE ADD INDEX)
            m = _CREATE_INDEX_PATTERN.match(cleaned)
        if not m:
            continue
        # db: schema 反引号里就是 schema 名字; table: 主表名
        # 9/17 fix: 先去掉所有反引号, 再 split (老 strip("\") 处理 (.` 边界不彻底)
        db_raw = (m.group("schema") or "").replace("`", "").rstrip(".")
        # db 可能是 "schema.table" 这种 (虽然 regex 不太可能), 提取真正的 schema
        db_name = None
        if "." in db_raw:
            db_name = db_raw.split(".")[0]
        elif db_raw:
            db_name = db_raw
        table_name = (m.group("table") or "").strip("`")
        result.append({
            "db": db_name,
            "table": table_name,
            "full": cleaned + ";",  # 完整语句 (含 ; 结尾)
        })
    return result


def _extract_table_name(sql_content: str) -> str:
    """提取 ALTER TABLE 的 table_name (DEPRECATED, 保留兼容老代码).

    只认 ALTER TABLE 开头, 其他 DDL (CREATE/DROP/RENAME) 暂时不触发 (Phase 2 加).
    返回 table_name (str), 解析失败返 "".

    ## CUSTOM-MODIFIED: 9/12 DBA-bug-5a 加 use/注释/空行预处理 @ 2026-09-12 @ mavis
    ## 关联: docs/changelogs/2026-09-12_dba-bug-5a-sync-trigger-regex-blacklist.md
    ## 根因 (9/12 11:35): 老逻辑直接 re.match(sql.strip()), 业务方 wf#4803 实战写过
    ##                  "use hly_platform;\n-- 注释\nALTER TABLE ..." 形态, 老逻辑 NO MATCH 返 ""
    ##                  → 黑名单 / 白名单 判定全 miss, 镜像工单误生成
    ## 修法: 跟 views.py _parse_first_alter (sql/views.py:79-108, 9/11 DBA-bug-1 修过) 同步,
    ##       先 splitlines 跳过 use/-- 注释/空行, 再 re.match
    ## 实战新发现 (跨项目可复用): regex 跨文件一致性, 改一个 regex 修一个 bug 时,
    ##       必看配套的 use/注释预处理函数是不是也漏了
    ##
    ## CUSTOM-MODIFIED: 9/17 DDL-Sync-Bug-A deprecated, 改用 _extract_all_alters @ 2026-09-17 @ mavis
    ## 老逻辑只返第一个 ALTER, 多 ALTER 工单 (9/16 wf#4841 形态) 漏判定
    ## 保留函数兼容老测试代码 + 9/17 之前的脚本
    """
    alt = _extract_all_alters(sql_content)
    return alt[0]["table"] if alt else ""
# ===== 白/黑名单判定 =====

def _should_sync(pair: DdlSyncPair, table_name: str) -> bool:
    """根据 pair.sync_mode + DdlSyncTable sync_type 判定是否要同步.

    ## CUSTOM-MODIFIED: DBA-bug-49 白名单成为真正的同步范围 @ 2026-10-27 @ mavis
    ## 关联: docs/changelogs/2026-10-27_dba-bug-49-ddl-sync-whitelist-and-target-precheck.md
    ##
    ## 业务 (10/27 17:58 wf#5020 -> 镜像工单 wf#5021 目标库无表失败):
    ##   老逻辑 (blacklist 模式): "不在黑名单 = 要同步", **白名单条目一条都不生效**
    ##   → DBA 在「同步表清单」里配的白名单是死条目, 页面又把它和黑名单混在一起展示
    ##   → DBA 误判 "没配 = 不同步", 实际 "没配 = 同步"
    ##   → 源库新表 (历史库没有的) 照样生成镜像工单 -> 执行必然失败
    ##   根因 1 (黑名单语义) + 根因 2 (目标库无表) 双重叠加
    ##
    ## 新逻辑 (两种模式统一, 2026-10-27 18:05 阿达叔叔拍板 "让白名单真正生效"):
    ##   1. 在黑名单    -> 不同步  (显式排除, 优先级最高)
    ##   2. 不在白名单  -> 不同步  (★ 核心变化: 清单成为真正的同步范围)
    ##   3. 在白名单    -> 同步    (显式确认)
    ##
    ## 兼容性 (生产实测 2026-10-27):
    ##   19 个库对里 17 个行为完全不变, 总同步量只减少 16 张表;
    ##   白名单表 100% 在目标库存在 (1098/1098), 白/黑名单冲突 0 条。
    ##   pair.sync_mode 保留但不再影响判定结果 (blacklist / whitelist 行为一致)。
    """
    # CUSTOM-MODIFIED: 修 D10 演练发现 UnboundLocalError @ 2026-09-02 @ mavis
    # 关联: docs/changelogs/2026-09-02_ddl-sync-w2-d10-drill.md
    # 修法: 函数顶部直接 import, 不要放在 if 之前避免 local var 屏蔽
    from ..models import DdlSyncTable
    if not table_name:
        return False
    # 1. 黑名单优先 (显式排除)
    if DdlSyncTable.objects.filter(
        pair=pair, table_name=table_name, sync_type="blacklist"
    ).exists():
        return False
    # 2. 必须显式在白名单里才同步 (DBA-bug-49: 清单 = 同步范围)
    return DdlSyncTable.objects.filter(
        pair=pair, table_name=table_name, sync_type="whitelist"
    ).exists()


# ===== 目标库表存在性预检 (DBA-bug-49) =====

def _target_table_exists(pair: DdlSyncPair, table_name: str) -> tuple:
    """查目标历史库有没有这张表。

    ## CUSTOM-MODIFIED: DBA-bug-49 新增 @ 2026-10-27 @ mavis
    ## 关联: docs/changelogs/2026-10-27_dba-bug-49-ddl-sync-whitelist-and-target-precheck.md
    ##
    ## 业务: 历史库是定期归档的快照, 源库新表在历史库**不存在**。
    ##       这类表做 DDL 同步, 生成的镜像工单 100% 失败
    ##       (10/27 wf#5021: "表 'hly_whitebar.deduct_way_change_record' 不存在")。
    ##       历史库同步的前提是**两边有对应的表**, 所以要先确认目标库有这张表。
    ##
    ## Returns:
    ##   (exists: bool, reason: str)
    ##   - (True,  "")            目标库有这张表, 可以同步
    ##   - (False, "目标历史库无此表...")  目标库没这张表, 跳过
    ##   - (False, "查目标库失败...")      查不动 (连不上/权限不足), 保守跳过
    """
    if not table_name:
        return False, "表名为空, 跳过同步"
    try:
        import pymysql
        ti = pair.target_instance
        user, password = ti.get_username_password()
        conn = pymysql.connect(
            host=ti.host, port=ti.port, user=user, password=password,
            database=pair.target_db, connect_timeout=5, autocommit=True,
            charset="utf8mb4",
        )
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT TABLE_NAME FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND TABLE_TYPE='BASE TABLE'",
                    (pair.target_db, table_name),
                )
                row = cur.fetchone()
        finally:
            conn.close()
        if row:
            return True, ""
        return False, (
            "目标历史库 %s.%s 无此表 (源库有/历史库无), 跳过同步"
            % (pair.target_db, table_name)
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "ddl_sync: 查目标库表存在性失败 pair=%s db=%s table=%s: %s",
            pair.id, pair.target_db, table_name, exc,
        )
        return False, (
            "查目标历史库 %s.%s 失败 (%s), 保守跳过同步"
            % (pair.target_db, table_name, str(exc)[:120])
        )


# ===== transform_rule 转换 (Phase 3 简化版) =====

def _apply_transform_rule(sql_content: str, pair: DdlSyncPair, table_name: str) -> str:
    """应用 transform_rule 转换 DDL.

    Phase 3 简化: 只看 pair.filter_rule (前缀/后缀排除/字段重命名) 跟
    DdlSyncTable.transform_rule (单表规则) 两个 JSON 字段. Phase 4 扩展.

    Phase 1-2 实战: 暂时原样返回 (DBA 还在配过滤规则, R3 阶段先跑通链路).
    """
    return sql_content


# ===========================================================================
# Doris 分支 (2026-11-20)
# ===========================================================================
## CUSTOM-MODIFIED: Doris 目标库支持 @ 2026-11-20 @ mavis
## 关联: docs/designs/2026-11-20_doris-sync-design.md
##
## 业务: 跨库同步支持 Doris 作为目标库, 只放行两类源工单:
##   1. ALTER TABLE ... ADD COLUMN   (DDL)
##   2. DELETE FROM ...              (DML)
##
## Doris 侧能力实测 (134 dev 本地 Doris 4.0.8-rc02 真跑, 不是推测):
##   - ADD COLUMN 裸 / +COMMENT / +AFTER / +NOT NULL+DEFAULT        -> 支持
##   - ADD COLUMN ... FIRST            -> 拒 (Can't add value column as First column)
##   - ADD COLUMN + ALGORITHM/LOCK/ENGINE/ROW_FORMAT/CHARSET        -> 语法错
##   - ADD INDEX / CREATE INDEX        -> 语法过, 但建的是 inverted index (!= MySQL B-tree)
##   - DELETE ... WHERE                -> 支持 (含非 KEY 列条件)
##   - DELETE ... LIMIT n              -> Doris 尊重 LIMIT, 但两边删的行可能不同
##   - DELETE ... ORDER BY             -> Doris 不支持
##   - DUPLICATE KEY 表                -> 4.0 也支持 DELETE / ADD COLUMN (不做模型拦截)
##
## 表名映射: Doris 的 ODS 表名跟源表名完全不一样 ——
##   ods_<库简称>_<源表名>_<后缀>, 库简称非机械推导 (agcy -> hly_etc_agency)
##   生产 ods 库实测: 334 张表 100% 可解析、100% 反查命中源表、严格 1:1
_DORIS_TABLE_PREFIX = "ods"

## CUSTOM-MODIFIED: 2026-11-27 varchar/char 列统一放大到 varchar(65533) @ mavis
## 关联: docs/changelogs/2026-11-27_ddl-sync-doris-varchar-65533.md
##
## 业务: 产品负责人要求 —— 源工单新增列是 varchar() / char() 的,
##   统一生成 Doris 镜像工单为 varchar(65533)。
##   65533 = Doris 的 VARCHAR 最大长度 (字节); utf8mb4 下一个字符最多 4 字节,
##   所以实际约 16383 个字符 —— 相对源库的 varchar(n) 是**放宽**, 不会截断源数据。
##
## 为什么 char 也转成 varchar:
##   MySQL 的 CHAR(n) 是「定长补空格」语义, Doris 的 CHAR 语义不同,
##   两边不一致时同一份数据的尾部空格会对不上。统一落 varchar -> 不补空格, 存源库真实值。
##
## 影响面: **只有 Doris 分支** ——
##   _to_doris_add_column() 只被 _sync_doris_pair() 调用 (Doris 目标库);
##   MySQL->MySQL 路线走 _apply_transform_rule(), 不经过这里 => MySQL 路线零影响。
_DORIS_VARCHAR_MAX_LEN = 65533

# 列定义里的「列名 + 类型」: 只认 VARCHAR / CHAR, 且必须是**段首**
# (段首 = 逗号分段后的每段开头; 防 COMMENT 'varchar(10)' / DEFAULT 'char(1)' 里的字样被误改)
_DORIS_WIDEN_VARCHAR_RE = re.compile(
    r"^(?P<head>\s*(?:`[^`]+`|[A-Za-z_][\w$]*)\s+)"
    r"(?P<type>VARCHAR|CHAR)\s*\(\s*(?P<len>\d+)\s*\)"
    r"(?P<tail>.*)$",
    re.IGNORECASE | re.DOTALL,
)

# ALTER TABLE [db.]tbl ADD [COLUMN] col_def
_DORIS_ADD_COLUMN_RE = re.compile(
    r"^\s*ALTER\s+TABLE\s+`?(?P<schema>[^`\s.()]+(?:\.`?[^`\s.()]+`?)?`?\.)?`?"
    r"(?P<table>[^`\s(]+)`?\s+ADD\s+(?P<colkw>COLUMN\s+)?(?P<coldef>.+)$",
    re.IGNORECASE | re.DOTALL,
)

# DELETE FROM [db.]tbl [rest]
_DORIS_DELETE_RE = re.compile(
    r"^\s*DELETE\s+(?:LOW_PRIORITY\s+)?(?:QUICK\s+)?(?:IGNORE\s+)?FROM\s+"
    r"`?(?P<schema>[^`\s.()]+(?:\.`?[^`\s.()]+`?)?`?\.)?`?"
    r"(?P<table>[^`\s(]+)`?\s*(?P<rest>.*)$",
    re.IGNORECASE | re.DOTALL,
)

# DELETE t1, t2 FROM ... (多表) —— Doris 只支持单表 DELETE
_DORIS_MULTI_DELETE_RE = re.compile(r"^\s*DELETE\s+(?!FROM\b)", re.IGNORECASE)

# ALTER TABLE [db.]tbl MODIFY [COLUMN] col_def
## CUSTOM-MODIFIED: 2026-12-14 @ mavis
## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
## 整条只有 MODIFY COLUMN 的 ALTER 之前在**语句级**就被判成「只同步 ADD COLUMN 与 DELETE」
## 直接跳过 -> 进不到列级分流, 「注释变了就只同步注释」落不了地。
## 这里多认一种形态, 复用 add_column 的转换路径 (kind="add_column"),
## 由列级分流决定「同步注释」还是「丢弃」。
## coldef 保留完整的 "MODIFY ..." 文本 —— 列级识别靠的就是这个前缀。
_DORIS_MODIFY_COLUMN_STMT_RE = re.compile(
    r"^\s*ALTER\s+TABLE\s+`?(?P<schema>[^`\s.()]+(?:\.`?[^`\s.()]+`?)?`?\.)?`?"
    r"`?(?P<table>[^`\s(]+)`?\s+(?P<coldef>MODIFY\s+(?:COLUMN\s+)?.+)$",
    re.IGNORECASE | re.DOTALL,
)

# ADD COLUMN 后面跟这些关键字 -> 不是加列 (是加索引/约束), Doris 侧不同步
_DORIS_NOT_ADD_COLUMN_HEADS = (
    "INDEX", "KEY", "PRIMARY", "UNIQUE", "CONSTRAINT", "FOREIGN", "CHECK",
    "FULLTEXT", "SPATIAL",
)


def _is_doris_pair(pair) -> bool:
    """目标实例是不是 Doris。

    用 getattr 而不是直接取属性 —— 单元测试里的假 pair 没有 db_type 字段,
    取不到要当「不是 Doris」处理 (现有 MySQL 路径不受影响)。
    """
    target = getattr(pair, "target_instance", None)
    return getattr(target, "db_type", "") == "doris"


def _split_top_level(text: str, sep: str = ",") -> list:
    """按顶层分隔符切分 (括号内 / 引号内的分隔符不算)。"""
    parts, buf, depth, quote = [], [], 0, None
    for ch in text:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            buf.append(ch)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append("".join(buf))
            buf = []
            continue
        buf.append(ch)
    parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


## MySQL 专有子句 —— Doris 语法错 (134 dev Doris 4.0.8 实测)
## 全部要求带 "=" (MySQL 里这些表选项的常见写法), 避免把「列名叫 engine 的 int 列」误删
_MYSQL_ONLY_PART_PATTERNS = [
    re.compile(r"^ALGORITHM\s*=\s*\w+$", re.IGNORECASE),
    re.compile(r"^LOCK\s*=\s*\w+$", re.IGNORECASE),
    re.compile(r"^ENGINE\s*=\s*\w+$", re.IGNORECASE),
    re.compile(r"^ROW_FORMAT\s*=\s*\w+$", re.IGNORECASE),
    re.compile(r"^AUTO_INCREMENT\s*=\s*\d+$", re.IGNORECASE),
    re.compile(r"^(?:DEFAULT\s+)?(?:CHARACTER\s+SET|CHARSET)\s*=\s*[\w\-]+$", re.IGNORECASE),
    re.compile(r"^DEFAULT\s+(?:CHARACTER\s+SET|CHARSET)\s+[\w\-]+$", re.IGNORECASE),
    re.compile(r"^COLLATE\s*=\s*[\w\-]+$", re.IGNORECASE),
    re.compile(r"^STORAGE\s+(?:DISK|MEMORY)$", re.IGNORECASE),
    re.compile(r"^KEY_BLOCK_SIZE\s*=\s*\d+$", re.IGNORECASE),
    re.compile(r"^PARTITION\s+BY\b", re.IGNORECASE),
    re.compile(r"^TABLESPACE\s+\S+", re.IGNORECASE),
    re.compile(r"^FIRST$", re.IGNORECASE),
    re.compile(r"^(?:WITH|WITHOUT)\s+SYSTEM\s+VERSIONING$", re.IGNORECASE),
]


def _is_mysql_only_part(part: str) -> bool:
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


# ===== Doris MODIFY COLUMN: 只同步 comment =====
## CUSTOM-MODIFIED: 2026-12-14 @ mavis
## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
##
## 业务: 源工单常把「字段由 NULL 改 NOT NULL」和「改字段注释」写在同一条
##       MODIFY COLUMN 里 (生产 wf#5226 -> 镜像 wf#5233 就是这个形态):
##           MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0 COMMENT '结算状态:...'
##       Doris 的 value column 不支持 NOT NULL (134 dev Doris 4.0.8 实测
##       "Can not change from nullable to non-nullable"), 但**支持只改 comment**。
##       2026-12-10 的方案 A 把整段 MODIFY 剥掉 -> 注释的变更也一起丢了。
##
## 修法: 拆开看「这条 ALTER 改没改注释」
##       1. 源库当前 comment != 工单声明的 comment -> 注释确实要改 -> 只同步 comment
##          (语句里带 Doris 目标列**当前类型与当前默认值**;
##           省略 DEFAULT 等于「改默认值」, Doris 会拒 "Can not change default value";
##           绝不输出 NOT NULL)
##       2. 源库当前 comment == 工单声明的 comment -> 注释没变 (实质只改了 NOT NULL)
##          -> 该子句不产生任何 Doris 变更, 整段丢弃
##          (整条 ALTER 剥完没东西 -> kept 为空 -> 既有的 "不建镜像工单" 生效)
##       3. 注释要改, 但 Doris 侧已经是目标注释 -> 跳过
##          (发了 Doris 会拒 "Nothing is changed", 让镜像工单失败)
##
## 判定基准用 **源库当前 (改动前) comment**, 不用 Doris 目标列当前 comment:
##   判定的是「这条 ALTER 改没改注释」, 基准必须是**改动前**的注释 = 源库当前值
##   (镜像工单在源工单过审时生成, 源工单尚未执行, 源库还是旧注释)。
##   反过来用 Doris 侧当前值已被 134 dev E2E 证伪: 语义整体判反
##   (注释没变 -> 反而建了镜像工单; 注释变了 -> 反而没建) ——
##   Doris 侧是上一次同步留下的状态, 与本次 ALTER 没有因果关系。
##
## Doris 侧实测 (134 dev, ods 库):
##   MODIFY COLUMN c TINYINT DEFAULT "0" COMMENT '新'                  -> OK
##   MODIFY COLUMN c DECIMAL(20,4) COMMENT '新'  (列无默认值)          -> OK
##   MODIFY COLUMN c TINYINT NOT NULL DEFAULT "0" COMMENT '新'         -> 拒 (nullable)
##   MODIFY COLUMN c TINYINT DEFAULT "0" COMMENT '原注释' (注释没变)    -> 拒 (Nothing is changed)
##   ALTER TABLE t ADD COLUMN x INT, MODIFY COLUMN c ...              -> OK (合成一条, 只一次 schema change)

_DORIS_MODIFY_COLUMN_RE = re.compile(
    r"^MODIFY\s+(?:COLUMN\s+)?(?P<col>`[^`]+`|[A-Za-z_][\w$]*)\s+(?P<rest>.+)$",
    re.IGNORECASE | re.DOTALL,
)

_DORIS_COL_TYPE_RE = re.compile(
    r"^(?P<type>[A-Za-z]+(?:\s*\(\s*[^)]*\))?)",
    re.IGNORECASE,
)

_DORIS_COL_COMMENT_RE = re.compile(
    r"\bCOMMENT\s+(?:'(?P<s>(?:[^']|'')*)'|\"(?P<d>[^\"]*)\")",
    re.IGNORECASE | re.DOTALL,
)

_DORIS_COL_DEFAULT_RE = re.compile(
    r"\bDEFAULT\s+(?P<d>'[^']*'|\"[^\"]*\"|[^\s,]+)",
    re.IGNORECASE,
)


def _parse_modify_column(part: str):
    """解析 MODIFY [COLUMN] 子句 -> {column,type,nullable,has_default,default,comment} 或 None。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    """
    m = _DORIS_MODIFY_COLUMN_RE.match((part or "").strip())
    if not m:
        return None
    info = {
        "column": (m.group("col") or "").strip("`"),
        "type": "",
        "nullable": None,
        "has_default": False,
        "default": None,
        "comment": None,
    }
    rest = (m.group("rest") or "").strip()
    tm = _DORIS_COL_TYPE_RE.match(rest)
    if tm:
        info["type"] = re.sub(r"\s+", "", tm.group("type"))
    if re.search(r"\bNOT\s+NULL\b", rest, re.IGNORECASE):
        info["nullable"] = False
    elif re.search(r"\bNULL\b", rest, re.IGNORECASE):
        info["nullable"] = True
    dm = _DORIS_COL_DEFAULT_RE.search(rest)
    if dm:
        raw = dm.group("d")
        info["has_default"] = True
        if raw.upper() == "NULL":
            info["default"] = None
        elif len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
            info["default"] = raw[1:-1]
        else:
            info["default"] = raw
    cm = _DORIS_COL_COMMENT_RE.search(rest)
    if cm:
        raw = cm.group("s")
        if raw is None:
            raw = cm.group("d") or ""
        info["comment"] = raw.replace("''", "'")
    return info


def _doris_quote(value: str) -> str:
    """Doris 字符串字面量: 单引号包裹, 内部单引号双写。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    """
    return "'%s'" % (value or "").replace("'", "''")


def _doris_table_columns(pair, target_table: str):
    """查 Doris 目标表的列定义 -> {col: {type, has_default, default, comment}} 或 None。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ##
    ## 类型必须走 SHOW COLUMNS (给 decimal(16,2) / varchar(100) 这样的完整类型);
    ## information_schema.DATA_TYPE 只有 'decimal', COLUMN_TYPE 是 Doris 内部写法
    ## 'decimalv3(16, 2)' —— 都不能直接拿去拼语句。
    ## 注释走 information_schema.COLUMNS.COLUMN_COMMENT (SHOW COLUMNS 不返回 Comment)。
    ##
    ## Returns:
        None = 查不动 (连不上 / 表不存在 / 权限不足) -> 调用方保守跳过, 不做假设。
    """
    try:
        import pymysql
        ti = pair.target_instance
        user, password = ti.get_username_password()
        conn = pymysql.connect(
            host=ti.host, port=ti.port, user=user, password=password,
            database=pair.target_db, connect_timeout=5, autocommit=True,
            charset="utf8mb4",
        )
        try:
            with conn.cursor() as cur:
                safe_table = (target_table or "").replace("`", "")
                cur.execute("SHOW COLUMNS FROM `%s`" % safe_table)
                names = [d[0] for d in (cur.description or [])]
                def _idx(key, fallback):
                    return names.index(key) if key in names else fallback
                i_type = _idx("Type", 1)
                i_default = _idx("Default", 4)
                cols = {}
                for row in cur.fetchall():
                    default = row[i_default] if len(row) > i_default else None
                    cols[row[0]] = {
                        "type": row[i_type] if len(row) > i_type else "",
                        "has_default": default is not None,
                        "default": default,
                        "comment": None,
                    }
                cur.execute(
                    "SELECT COLUMN_NAME, COLUMN_COMMENT FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
                    (pair.target_db, safe_table),
                )
                for name, comment in cur.fetchall():
                    if name in cols:
                        cols[name]["comment"] = comment or ""
                return cols
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "ddl_sync: 查 Doris 目标列定义失败 pair=%s db=%s table=%s: %s",
            getattr(pair, "id", "?"), getattr(pair, "target_db", "?"),
            target_table, exc,
        )
        return None


def _make_doris_column_meta_fetcher(pair):
    """返回 callable(target_table, column) -> 列定义 dict | None (按目标表缓存)。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 一条 ALTER 里可能有多列要查, 按表缓存 -> 只查一次 Doris。
    """
    cache = {}

    def fetch(target_table, column):
        """None = 查不动 (连不上/表不存在); False = 表在但没这一列; dict = 列定义。"""
        if target_table not in cache:
            cache[target_table] = _doris_table_columns(pair, target_table)
        table_cols = cache[target_table]
        if table_cols is None:
            return None
        if column not in table_cols:
            return False
        return table_cols[column]

    return fetch


def _source_table_columns(pair, table_name: str):
    """查**源库**表的列定义 -> {col: {"comment": str, "type": str}} 或 None。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ##
    ## 判定「这条 ALTER 改没改注释」需要**改动前**的注释 = 源库当前注释
    ## (源工单在镜像工单生成时尚未执行, 源库还是旧值)。
    ##
    ## Returns:
    ##     None = 查不动 (连不上 / 权限不足); {} = 源表查不到; dict = 列定义
    """
    try:
        import pymysql
        si = pair.source_instance
        user, password = (
            si.get_username_password()
            if hasattr(si, "get_username_password")
            else (si.user, si.password)
        )
        conn = pymysql.connect(
            host=si.host, port=si.port, user=user, password=password,
            database=pair.source_db, connect_timeout=5, autocommit=True,
            charset="utf8mb4",
        )
        try:
            with conn.cursor() as cur:
                safe_table = (table_name or "").replace("`", "")
                cur.execute(
                    "SELECT COLUMN_NAME, COLUMN_COMMENT, COLUMN_TYPE "
                    "FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
                    (pair.source_db, safe_table),
                )
                return {
                    row[0]: {"comment": row[1] or "", "type": row[2] or ""}
                    for row in cur.fetchall()
                }
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "ddl_sync: 查源库列定义失败 pair=%s db=%s table=%s: %s",
            getattr(pair, "id", "?"), getattr(pair, "source_db", "?"),
            table_name, exc,
        )
        return None


def _make_source_column_comment_fetcher(pair):
    """返回 callable(source_table, column) -> 源库当前注释 | None | False (按源表缓存)。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ##
    ## None = 判不了 (源库查不动 / 源表查不到) -> 调用方保守回落到「整段剥离」;
    ## False = 源表在但没这一列; str = 该列当前注释 (改动前的值)。
    """
    cache = {}

    def fetch(source_table, column):
        """None = 判不了; False = 源表在但无该列; str = 当前注释。"""
        if source_table not in cache:
            cache[source_table] = _source_table_columns(pair, source_table)
        table_cols = cache[source_table]
        if not table_cols:
            # None (查不动) 或 {} (源表查不到) -> 都判不了
            return None
        if column not in table_cols:
            return False
        return table_cols[column].get("comment", "")

    return fetch


def _doris_comment_only_modify(info: dict, meta: dict) -> str:
    """生成「只改 comment」的 Doris MODIFY 片段 (空串 = 生成不了)。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 类型/默认值都取 **Doris 目标列的当前值** -> 不触发类型变更, 也不触发默认值变更
    ## (省略 DEFAULT 等于「把默认值改成空」, Doris 会拒: Can not change default value)。
    ## 绝不输出 NOT NULL。
    """
    dtype = (meta.get("type") or "").strip()
    if not dtype:
        return ""
    frag = "MODIFY COLUMN `%s` %s" % (info["column"], dtype)
    if meta.get("has_default") and meta.get("default") is not None:
        frag += ' DEFAULT "%s"' % str(meta["default"]).replace('"', '\\"')
    frag += " COMMENT %s" % _doris_quote(info.get("comment") or "")
    return frag


def _handle_doris_modify_column(part: str, target_table: str, meta_fetcher,
                                 source_comment_fetcher=None, source_table: str = ""):
    """处理 Doris 目标侧的 MODIFY COLUMN 子句。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ##
    ## 判定基准 = **源库当前 (改动前) 的 comment** —— 判定的是
    ## 「这条 ALTER 改没改注释」, 基准必须是改动前的值。
    ## 再叠一道目标侧去重: Doris 侧已是目标注释就不发 (Doris 会拒
    ## "Nothing is changed")。
    ##
    Returns:
        (action, fragment, reason)
          action="comment_sync" -> 只同步 comment, fragment 非空
          action="drop"         -> 丢弃, reason 说明为什么
          action="unknown"      -> 判不了, 调用方按原逻辑整段剥离 (零回归保证)
    """
    info = _parse_modify_column(part)
    if not info or not info["column"]:
        return "unknown", "", ""
    column = info["column"]

    # --- 1. 注释到底改没改 (基准 = 源库当前值) ---
    if source_comment_fetcher is None:
        # 没给源库取值入口 -> 判不了 -> 走原逻辑
        return "unknown", "", ""
    src_comment = source_comment_fetcher(source_table, column)
    if src_comment is None:
        # 源库查不动 / 源表查不到 -> 判不了, 保守走原逻辑
        return "unknown", "", ""
    if src_comment is False:
        # 源表在, 但没有这一列 -> MODIFY 无从谈起
        return "drop", "", (
            "MODIFY COLUMN `%s` 未同步到 Doris: 源库表 `%s` 无该列, 判不了注释是否变更"
            % (column, source_table or "(未识别)")
        )
    if info["comment"] is None:
        return "drop", "", (
            "MODIFY COLUMN `%s` 未同步到 Doris: Doris 的 value column 不支持 NOT NULL, "
            "且该子句未带 COMMENT (无可同步的注释变更)" % column
        )
    if (src_comment or "") == info["comment"]:
        # 注释没变 -> 实质只改了 NOT NULL -> 不产生任何 Doris 变更
        return "drop", "", (
            "MODIFY COLUMN `%s` 未同步到 Doris: Doris 的 value column 不支持 NOT NULL, "
            "且本次 COMMENT 未变更 (源库当前注释与工单声明一致) "
            "-> 该子句不产生 Doris 变更" % column
        )

    # --- 2. 注释要改 -> 照抄 Doris 目标列现值 (类型/默认值), 绝不带 NOT NULL ---
    meta = meta_fetcher(target_table, column)
    if meta is None:
        # 查不动 (Doris 连不上 / 表不存在) -> 保守, 走原逻辑
        return "unknown", "", ""
    if meta is False:
        # 表在, 但没有这一列 -> MODIFY 无从谈起
        return "drop", "", (
            "MODIFY COLUMN `%s` 未同步到 Doris: Doris 目标表无该列" % column
        )
    if (meta.get("comment") or "") == info["comment"]:
        # Doris 侧已经是目标注释 -> 无需变更 (发了 Doris 会拒 Nothing is changed)
        return "drop", "", (
            "MODIFY COLUMN `%s` 未同步到 Doris: Doris 目标列注释已是目标值, 无需变更"
            % column
        )
    frag = _doris_comment_only_modify(info, meta)
    if not frag:
        return "unknown", "", ""
    reason = (
        "MODIFY COLUMN `%s` 只同步 COMMENT (Doris 的 value column 不支持 NOT NULL, "
        "类型/默认值保持 Doris 侧现值不变)" % column
    )
    src_type = (info.get("type") or "").lower()
    dst_type = (meta.get("type") or "").lower()
    if src_type and dst_type and _normalize_type(src_type) != _normalize_type(dst_type):
        reason += "; 源工单的类型变更 (%s -> %s) 未同步" % (info["type"], meta["type"])
    return "comment_sync", frag, reason


def _normalize_type(type_text: str) -> str:
    """类型归一化 (去括号/空白/大小写), 用来比对「类型有没有变」。

    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## decimal(16,2) -> decimal; int(11) -> int; tinyint(4) -> tinyint
    """
    t = (type_text or "").strip().lower()
    t = re.sub(r"\s*\(.*\)\s*$", "", t)
    return t.replace(" ", "")


# ===== 非 ADD COLUMN / DELETE 语句的表名提取 (只给审计展示用) =====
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
    r"^\s*UPDATE\s+(?:LOW_PRIORITY\s+)?(?:IGNORE\s+)?"
    r"`?(?P<schema>[^`\s.()]+(?:\.`?[^`\s.()]+`?)?`?\.)?`?"
    r"(?P<table>[^`\s(]+)`?\b",
    re.IGNORECASE | re.MULTILINE,
)
_DROP_TABLE_RE = re.compile(
    r"^\s*DROP\s+(?:TEMPORARY\s+)?TABLE\s+(?:IF\s+EXISTS\s+)?"
    r"`?(?P<schema>[^`\s.()]+(?:\.`?[^`\s.()]+`?)?`?\.)?`?"
    r"(?P<table>[^`\s(]+)`?\b",
    re.IGNORECASE | re.MULTILINE,
)
_INSERT_TABLE_RE = re.compile(
    r"^\s*(?:INSERT|REPLACE)\s+(?:IGNORE\s+|LOW_PRIORITY\s+)*INTO\s+"
    r"`?(?P<schema>[^`\s.()]+(?:\.`?[^`\s.()]+`?)?`?\.)?`?"
    r"(?P<table>[^`\s(]+)`?\b",
    re.IGNORECASE | re.MULTILINE,
)
_CREATE_TABLE_RE = re.compile(
    r"^\s*CREATE\s+(?:TEMPORARY\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r"`?(?P<schema>[^`\s.()]+(?:\.`?[^`\s.()]+`?)?`?\.)?`?"
    r"(?P<table>[^`\s(]+)`?\b",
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


def _extract_doris_statements(sql_content: str) -> list:
    """识别 Doris 分支要同步的语句 (只放行 ADD COLUMN / DELETE)。

    Returns:
        list of {
          "kind": "add_column" | "delete" | "other",
          "supported": bool,
          "table": str,      # 源表名 (给白/黑名单判定 + 审计用)
          "full": str,       # 原始语句
          "coldef": str,     # ADD COLUMN 的列定义部分
          "rest": str,       # DELETE 表名之后的部分 (WHERE 等)
          "reason": str,     # 不支持时的原因 (写进 history 给 DBA 看)
        }
    """
    result = []
    for cleaned in _split_statements(sql_content, comment_first=True):
        item = {
            "kind": "other", "supported": False, "table": "",
            "full": cleaned, "coldef": "", "rest": "", "reason": "",
        }

        # --- 1. ADD COLUMN ---
        m = _DORIS_ADD_COLUMN_RE.match(cleaned)
        if m:
            coldef = (m.group("coldef") or "").strip()
            head = coldef.split()[0].upper() if coldef.split() else ""
            item["table"] = (m.group("table") or "").strip("`")
            if head in _DORIS_NOT_ADD_COLUMN_HEADS:
                # ADD INDEX / ADD UNIQUE KEY / ADD CONSTRAINT ... -> 不是加列
                item["reason"] = (
                    "Doris 的 ADD/CREATE INDEX 建的是 inverted index, "
                    "与 MySQL B-tree 索引语义不同, 已跳过"
                )
            else:
                item["kind"] = "add_column"
                item["supported"] = True
                item["coldef"] = coldef
            result.append(item)
            continue

        # --- 1b. MODIFY COLUMN (整条只有 MODIFY 的 ALTER) ---
        ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
        ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
        ## 走同一条转换路径 (kind="add_column"), 列级分流再决定
        ## 「只同步注释」还是「丢弃」(注释没变 -> 不产生任何 Doris 变更)。
        mm = _DORIS_MODIFY_COLUMN_STMT_RE.match(cleaned)
        if mm:
            item["kind"] = "add_column"
            item["supported"] = True
            item["table"] = (mm.group("table") or "").strip("`")
            item["coldef"] = (mm.group("coldef") or "").strip()
            result.append(item)
            continue

        # --- 2. DELETE ---
        if _DORIS_MULTI_DELETE_RE.match(cleaned):
            # DELETE t1, t2 FROM ... —— Doris 只支持单表 DELETE
            item["kind"] = "delete_multi"
            item["reason"] = "Doris 不支持多表 DELETE (DELETE t1,t2 FROM ...), 已跳过"
            result.append(item)
            continue

        m = _DORIS_DELETE_RE.match(cleaned)
        if m:
            rest = (m.group("rest") or "").strip()
            item["kind"] = "delete"
            item["table"] = (m.group("table") or "").strip("`")
            if re.match(r"^USING\b", rest, re.IGNORECASE):
                item["reason"] = "Doris 不支持多表 DELETE (DELETE ... USING), 已跳过"
            elif re.search(r"\bORDER\s+BY\b", rest, re.IGNORECASE):
                item["reason"] = (
                    "Doris 的 DELETE 不支持 ORDER BY (删的行无法与源库对齐), 已跳过"
                )
            else:
                item["supported"] = True
                item["rest"] = rest
            result.append(item)
            continue

        # --- 3. 其它语句 ---
        alt = _ALTER_PATTERN.match(cleaned)
        if alt:
            item["table"] = (alt.group("table") or "").strip("`")
            item["reason"] = "Doris 侧只同步 ADD COLUMN 与 DELETE, 该 ALTER 语句已跳过"
        elif _CREATE_INDEX_PATTERN.match(cleaned):
            # 把表名也记上 —— DBA 在 history 里要看到「哪张表的索引被跳过了」,
            # 记成 "(未识别)" 等于没线索
            m_idx = _CREATE_INDEX_PATTERN.match(cleaned)
            item["table"] = (m_idx.group("table") or "").strip("`")
            item["reason"] = (
                "Doris 的 CREATE INDEX 建的是 inverted index, "
                "与 MySQL B-tree 索引语义不同, 已跳过"
            )
        else:
            # CUSTOM-MODIFIED: 2026-11-23 补表名 (UPDATE/DROP/INSERT/CREATE) @ mavis
            # 关联: docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md
            # 只影响审计展示: 这类语句 supported=False, _should_sync 不会被调用
            item["table"] = _extract_statement_table(cleaned)
            item["reason"] = "Doris 侧只同步 ADD COLUMN 与 DELETE, 该语句已跳过"
        result.append(item)
    return result


# ===== Doris ADD COLUMN 的 AFTER 引用检测 =====
## CUSTOM-MODIFIED: 2026-12-15 @ mavis
## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
## 业务: 产品负责人指出 —— 一条 ALTER 里 "ADD COLUMN `equity_servicefee_id` ..." 后面
##       "modify COLUMN `service_fee_discount` ... AFTER `equity_servicefee_id`",
##       被引用的列在**该子句执行时**还不存在 (本语句后面才新增, 或目标表压根没有)。
##       MySQL 允许这种写法, Doris 不允许 (134 dev 真 Doris 4.0.8 实测):
##         AFTER 指向后面子句才 ADD 的列 -> "Column[c2] does not found"
##         AFTER 指向目标表没有的列     -> "Column[no_such_col] does not found"
##       而 Doris 的 ALTER 是**原子**的 -> 整条回滚, 一个列都加不上。
## 判据: AFTER 引用的列必须在**该子句执行时**已存在
##       = 目标表已有 ∪ 本语句**前面**子句已 ADD ∪ 本镜像工单**前面语句**已 ADD。
## 违规时的动作: 剥掉 AFTER (列追加到末尾, Doris 实测接受), 原因写进转换说明。
##               **不整条跳过** —— 列必须加上, 否则下游缺列;
##               ODS 镜像表的**列顺序**不影响数据正确性。

_DORIS_AFTER_ORDER_REASON = (
    "AFTER 引用的列 `%s` 是本语句**后面**的子句才新增的 —— "
    "Doris 按顺序应用子句, 执行到本子句时该列还不存在"
)

_DORIS_AFTER_MISSING_REASON = (
    "AFTER 引用的列 `%s` 在 Doris 目标表 `%s` 里不存在"
)


def _doris_clause_column(part: str):
    """裸列定义 -> 列名 (取不到返回 None)。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
    """
    m = re.match(r"^\s*`?(?P<name>[A-Za-z_][\w$]*)`?(?![A-Za-z0-9_$])", part or "")
    return m.group("name") if m else None


def _doris_after_clause(part: str):
    """列定义**末尾**的 AFTER <列名> -> (列名, 起始下标); 没有则 None。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
    ##
    ## 只认**顶层** (不在引号里、不在括号里) 且在**末尾**的 AFTER:
    ##   - COMMENT 'xxx AFTER yyy' / DEFAULT 'AFTER' 是字样, 不是列位置引用;
    ##   - MySQL 语法里 AFTER 就在列定义末尾, 后面还跟东西的一律不认。
    """
    text = part or ""
    quote = None
    depth = 0
    positions = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote:
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            continue
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth -= 1
            i += 1
            continue
        if depth == 0 and (ch.isalpha() or ch == "_"):
            # ⚠ ch.isalpha() 对**中文字符**也成立 -> 正则可能匹配不到 (只认 ASCII 词)
            m = re.match(r"[A-Za-z_][\w$]*", text[i:])
            if m:
                word = m.group(0)
                if word.upper() == "AFTER":
                    positions.append(i)
                i += len(word)
                continue
        i += 1
    if not positions:
        return None
    pos = positions[-1]
    m = re.match(
        r"AFTER\s+(?P<col>`[^`]+`|[A-Za-z_][\w$]*)\s*$", text[pos:], re.IGNORECASE
    )
    if not m:
        return None
    return m.group("col").strip("`"), pos


def _strip_doris_after(part: str) -> str:
    """剥掉列定义末尾的 AFTER <列名> -> 新片段 (没有 AFTER 原样返回)。"""
    info = _doris_after_clause(part)
    if not info:
        return part
    return part[: info[1]].rstrip()


def _doris_after_ref_plan(parts, target_table: str, meta_fetcher=None,
                          known_columns=None):
    """判定每个「新增列」子句的 AFTER 引用是否合法。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
    ##
    ## 合法 = 引用列在该子句**执行时**已存在:
    ##   1. 本语句**前面**的子句已经 ADD (Doris 按顺序应用子句, 实测接受);
    ##   2. 目标 Doris 表已有;
    ##   3. 本镜像工单**前面语句**已经 ADD (同一工单多条 ALTER 顺序执行) ->
    ##      由 known_columns 传入 (Doris 目标表结构快照是转换时刻的,
    ##      查不到还没执行的语句刚加的列);
    ##   4. known_columns —— 调用方告知「本工单前面语句已 ADD 的列」。
    ##
    ## Returns:
    ##     {子句序号: (引用列, 原因)}  有值的 = 非法 (要剥掉 AFTER)
    """
    plan = {}
    adds = []          # [(子句序号, 新增列名, AFTER 引用)]
    for idx, part in enumerate(parts):
        if _doris_unsupported_part(part) or _is_mysql_only_part(part):
            continue
        norm = re.sub(r"^ADD\b\s+(?:COLUMN\b\s+)?", "", part,
                      flags=re.IGNORECASE).strip()
        if not norm:
            continue
        col = _doris_clause_column(norm)
        if not col:
            continue
        adds.append((idx, col, _doris_after_clause(norm)))
    known = set(known_columns or ())
    for pos, (idx, col, after) in enumerate(adds):
        if not after:
            continue
        ref = after[0]
        earlier = set(c for (_i, c, _a) in adds[:pos])
        later = set(c for (_i, c, _a) in adds[pos + 1:])
        if ref in earlier or ref in known:
            continue                       # 执行到本子句时该列已存在 -> 合法
        exists = None
        if meta_fetcher is not None:
            try:
                exists = meta_fetcher(target_table, ref)
            except Exception:  # noqa: BLE001
                exists = None
        if exists is None:
            # Doris 查不动目标表结构 -> 只按语句级顺序判;
            # 无法证实非法就**不动** (宁可让 Doris 报错, 也不做无法证实的改动)
            if ref in later:
                plan[idx] = (ref, _DORIS_AFTER_ORDER_REASON % ref)
            continue
        if exists is False:
            if ref in later:
                plan[idx] = (ref, _DORIS_AFTER_ORDER_REASON % ref)
            else:
                plan[idx] = (ref, _DORIS_AFTER_MISSING_REASON % (ref, target_table))
            continue
        # exists 是 dict -> 目标表已有该列 -> 合法
    return plan


# ===== Doris ADD COLUMN: 目标表「已有该列」的幂等处理 =====
## CUSTOM-MODIFIED: 2026-12-15 @ mavis
## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-existing-column.md
## 业务: 镜像表不是源表结构的影子, 是**独立演进**的实体 ——
##       可以在源工单过审之后才被创建 / 同一源工单重新触发同步 / 同一镜像工单里
##       多条语句重复 ADD 同一列。翻译层对此**没有任何检查** -> 无条件发 ADD COLUMN
##       -> Doris 拒 "Can not add column which already exists in base table: xxx",
##       而 Doris 的 ALTER 是**原子**的 -> 同一条 ALTER 里的其它列也一起加不上。
## 动作: 目标表已有该列时
##       1. 类型一致 + 注释一致       -> 跳过该列 (幂等, 无需变更)
##       2. 类型一致 + 注释不一致     -> 只同步注释 (复用 2026-12-14 的 comment-only 路径)
##       3. 类型不一致               -> 跳过 + 留痕 (Doris 的类型变更受限, 不自动改)
##       4. Doris 查不动目标表结构   -> 正常 ADD (不做无法证实的改动)


def _doris_declared_type(part: str):
    """列定义里声明的类型 (取不到返回 "")。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-existing-column.md
    """
    m = re.match(
        r"^\s*`?(?:[A-Za-z_][\w$]*)`?\s+(?P<type>[A-Za-z]+(?:\s*\(\s*[^)]*\))?)",
        part or "")
    return re.sub(r"\s+", "", m.group("type")) if m else ""


def _doris_declared_comment(part: str):
    """列定义里声明的注释 (**没声明**返回 None —— 与「声明了空注释」要区分开)。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-existing-column.md
    """
    m = _DORIS_COL_COMMENT_RE.search(part or "")
    if not m:
        return None
    raw = m.group("s")
    if raw is None:
        raw = m.group("d") or ""
    return raw.replace("''", "'")


def _doris_type_equal(a: str, b: str) -> bool:
    """两个类型是否一致 —— 只比小写 + 去空白, **保留**括号里的长度/精度。

    ## CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-existing-column.md
    ## ⚠ 不能用现成的 _normalize_type —— 它把括号里的内容整个剥掉,
    ##   会把 varchar(20) 和 varchar(65533) 判成同一个 -> 掩盖截断风险。
    """
    return (re.sub(r"\s+", "", (a or "").lower())
            == re.sub(r"\s+", "", (b or "").lower()))



def _widen_varchar_to_doris_max(part: str) -> tuple:
    """列定义里的 varchar(n) / char(n) -> varchar(65533)。

    只认**段首**的「列名 + 类型」, 只改 VARCHAR / CHAR 两类;
    COMMENT / DEFAULT 里的字样不动 (那是数据, 不是类型)。
    DECIMAL(10,2) / ENUM(...) / TEXT / BINARY(16) / VARBINARY(16) / DATETIME 一律不动。

    ## CUSTOM-MODIFIED: 2026-11-27 @ mavis
    ## 关联: docs/changelogs/2026-11-27_ddl-sync-doris-varchar-65533.md

    Returns:
        (新片段, 转换说明)  说明为空 = 没改
    """
    m = _DORIS_WIDEN_VARCHAR_RE.match(part)
    if not m:
        return part, ""
    old_type = m.group("type").upper()
    old_len = m.group("len")
    head, tail = m.group("head"), m.group("tail")

    # CHAR(n) BINARY / VARCHAR(n) BINARY: BINARY 是 MySQL 的 CHAR/VARCHAR 属性
    # (定长转变长), Doris 没有这个概念 -> 一并剥掉, 否则 Doris 语法错
    new_tail = re.sub(r"^\s+BINARY\b", "", tail, flags=re.IGNORECASE)
    dropped_binary = new_tail != tail

    note = "%s(%s) -> VARCHAR(%d)" % (old_type, old_len, _DORIS_VARCHAR_MAX_LEN)
    if dropped_binary:
        note += " (并剥掉 MySQL 专有的 BINARY 属性)"
    return "%sVARCHAR(%d)%s" % (head, _DORIS_VARCHAR_MAX_LEN, new_tail), note


def _convert_doris_add_column(coldef: str, target_table: str, meta_fetcher=None,
                              source_comment_fetcher=None, source_table: str = "",
                              known_columns=None) -> dict:
    """MySQL ADD COLUMN -> Doris ADD COLUMN (结构化结果)。

    ## CUSTOM-MODIFIED: 2026-12-14 MODIFY COLUMN 只同步 comment @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ## meta_fetcher: callable(target_table, column) -> Doris 列定义 dict | None
    ##   (类型/默认值照抄 Doris 侧现值)
    ## source_comment_fetcher: callable(source_table, column) -> 源库当前注释 | None
    ##   (判定「这条 ALTER 改没改注释」的基准)
    ##   两个都传了就启用 MODIFY COLUMN 分流
    ##   (注释变了 -> 只同步注释; 没变 -> 丢弃);
    ##   不传 (None) -> 行为与 2026-12-10 方案 A **完全一致** (整段剥离)。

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

    ## CUSTOM-MODIFIED: 2026-12-15 AFTER 引用检测 @ mavis
    ## 关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
    ## known_columns: 本镜像工单**前面语句**已经 ADD 的列 (同一工单多条 ALTER 顺序执行,
    ##   而 Doris 目标表结构快照是转换时刻的 -> 查不到还没执行的语句刚加的列)。
    ## AFTER 引用的列若在**该子句执行时**还不存在 -> Doris 拒 "Column[x] does not found",
    ##   而 Doris 的 ALTER 是原子的 -> 整条回滚, 一个列都加不上。
    ##   这种情况**剥掉 AFTER** (列照加, 追加到末尾), 原因写进 note + after_fixed。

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
    modify_parts = []
    modify_notes = []
    after_fixed = []
    added_columns = []
    already_existing = []
    ## 本语句前面子句已经 ADD 过的列 (同一语句里重复 ADD 也要拦)
    added_in_stmt = set()
    ## ★ AFTER 引用检测 (2026-12-15): 要判断「引用的列是不是本语句**后面**才 ADD 的」,
    ##   必须先知道后面有哪些子句 -> 先预扫一遍, 再进主循环。
    ##   CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ##   关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
    after_plan = _doris_after_ref_plan(
        parts, target_table, meta_fetcher=meta_fetcher, known_columns=known_columns)
    for part_idx, part in enumerate(parts):
        # ★ 列级子句 (MODIFY/CHANGE/DROP/ALTER COLUMN, ADD INDEX/KEY/...) 整段剥掉
        unsupported = _doris_unsupported_part(part)
        if unsupported:
            # ★ MODIFY COLUMN: 拆开看注释变没变 (2026-12-14)
            #   判定基准 = 源库当前 (改动前) 的注释 -> 两个 fetcher 都要
            if (unsupported == "MODIFY" and meta_fetcher is not None
                    and source_comment_fetcher is not None):
                action, frag, reason = _handle_doris_modify_column(
                    part, target_table, meta_fetcher,
                    source_comment_fetcher=source_comment_fetcher,
                    source_table=source_table)
                if action == "comment_sync":
                    modify_parts.append(frag)
                    modify_notes.append(reason)
                    continue
                if action == "drop":
                    dropped_parts.append((part, reason))
                    continue
                # action == "unknown" -> 落到下面按原逻辑整段剥离
            dropped_parts.append((part, _doris_unsupported_part_reason(unsupported)))
            continue
        if _is_mysql_only_part(part):
            dropped.append(part)
            continue
        # ★ 归一化: 剥掉片段自带的 "ADD [COLUMN]" 关键字, 让每个 kept 片段
        #   都是**裸列定义** (拼装处逐个补前缀, 见下方 clause 拼接)。
        #   CUSTOM-MODIFIED: 2026-12-15 @ mavis
        #   关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-column-duplicated.md
        #   根因: kept 片段里「有没有 ADD COLUMN 前缀」取决于**入口 + 位置**, 不可靠 ——
        #     - 分支 1 (纯 ADD COLUMN): 正则的 colkw 组只剥掉**第一个** ADD COLUMN,
        #       第 2、3 个子句仍自带关键字;
        #     - 分支 1b (MODIFY + ADD COLUMN 混合, 2026-12-14 新增): 片段是**原样文本**,
        #       自带关键字, 而它前面的 MODIFY 子句又被丢弃 -> kept 里第一个片段自带前缀;
        #     - 裸 coldef 风格 (单测直接传 coldef): 片段都不带前缀。
        #   拼装处无条件再加一次前缀 -> 有的入口就拼成 "ADD COLUMN ADD COLUMN"
        #   (生产镜像工单 #5275, Doris 报 no viable alternative at input 'ADD COLUMN ADD')。
        #   在**片段收口处**统一归一化, 三个症状一起消失:
        #     1) MODIFY 混合 ALTER 不再拼出两遍 ADD COLUMN;
        #     2) 裸 coldef 风格的多列不再是「只有第一列带 ADD COLUMN」;
        #     3) 片段以列名开头 -> _DORIS_WIDEN_VARCHAR_RE 匹配得上,
        #        原先带前缀的第 2、3 个 varchar 列也能放大到 65533
        #        (Doris 的 VARCHAR 长度是**字节数**, MySQL 是字符数 -> 不放大有截断风险)。
        #   ⚠ 必须排在 varchar 放大**之前** (顺序反了放大就匹配不上)。
        #   用 ADD\b 而不是 ADD: 列名恰好叫 address / added_at 时不会被误剥。
        part = re.sub(r"^ADD\b\s+(?:COLUMN\b\s+)?", "", part, flags=re.IGNORECASE).strip()
        # FIRST 是**列位置** (Doris 不支持把值列加到第一列:
        #   "Can't add value column as First column"), 它跟在列定义里,
        #   不是逗号分隔的独立一段 -> 要在段内剥掉
        new_part = re.sub(r"\s+FIRST\b", "", part, flags=re.IGNORECASE).strip()
        if new_part != part:
            dropped.append("FIRST")
            part = new_part
        # ★ AFTER 引用无效 -> 剥掉 AFTER (列照加, 追加到末尾)
        #   CUSTOM-MODIFIED: 2026-12-15 @ mavis
        #   关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
        #   134 dev 真 Doris 实测: 引用执行时还不存在的列 -> Doris 拒
        #   "Column[x] does not found", 而 Doris 的 ALTER 是原子的 -> 整条回滚。
        #   **不整条跳过**: 列必须加上, 否则下游缺列;
        #   ODS 镜像表的**列顺序**不影响数据正确性。
        if part_idx in after_plan:
            ref_col, why = after_plan[part_idx]
            after_fixed.append((_doris_clause_column(part) or "", ref_col, why))
            part = _strip_doris_after(part)
        # ★ varchar(n)/char(n) -> varchar(65533)
        #   ⚠ 幂等判定必须排在放大**之后** —— 放大的结果才是「最终要发给 Doris 的类型」
        part, widen_note = _widen_varchar_to_doris_max(part)
        if widen_note:
            widened.append(widen_note)
        if not part:
            continue
        # ★ 幂等: 这一列**已经有了** -> 不重复 ADD
        #   CUSTOM-MODIFIED: 2026-12-15 @ mavis
        #   关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-existing-column.md
        _col = _doris_clause_column(part)
        if _col:
            if _col in (known_columns or ()):
                already_existing.append((
                    _col,
                    "本镜像工单前面语句已新增该列, 重复 ADD 会被 Doris 拒 "
                    "(Can not add column which already exists), 已跳过"))
                continue
            if _col in added_in_stmt:
                already_existing.append((
                    _col, "本语句前面的子句已新增该列, 重复 ADD 会被 Doris 拒, 已跳过"))
                continue
            _existing = None
            if meta_fetcher is not None:
                try:
                    _existing = meta_fetcher(target_table, _col)
                except Exception:  # noqa: BLE001
                    _existing = None
            if isinstance(_existing, dict):
                # 目标表**已有**这一列
                _src_type = _doris_declared_type(part)
                _dst_type = _existing.get("type") or ""
                if not _doris_type_equal(_src_type, _dst_type):
                    already_existing.append((
                        _col,
                        "目标表已有该列但**类型不一致** (目标表 %s vs 本次 %s), "
                        "Doris 的类型变更受限, 已跳过" % (_dst_type or "(未知)",
                                                   _src_type or "(未知)")))
                    continue
                _src_comment = _doris_declared_comment(part)
                _dst_comment = _existing.get("comment") or ""
                if _src_comment is None or _src_comment == _dst_comment:
                    already_existing.append((
                        _col, "目标表已有该列且结构一致, 无需变更, 已跳过"))
                    continue
                # 只同步注释 (Doris 支持只改 comment; 2026-12-14 已验证)
                _frag = _doris_comment_only_modify(
                    {"column": _col, "comment": _src_comment}, _existing)
                if _frag:
                    modify_parts.append(_frag)
                    modify_notes.append(
                        "目标表已有该列 `%s`, 仅同步 COMMENT "
                        "(Doris 支持只改 comment)" % _col)
                    continue
                already_existing.append((_col, "目标表已有该列, 已跳过"))
                continue
        kept.append(part)
        if _col:
            added_columns.append(_col)
            added_in_stmt.add(_col)
    if not kept and not modify_parts:
        if already_existing:
            # 整条语句的列**全部**已在目标表里 -> 幂等空跑, 不产生任何 Doris 变更
            note = "目标表已有所列的列, 无需变更: %s" % "; ".join(
                "列 `%s` —— %s" % (c, r) for c, r in already_existing)
            if dropped or dropped_parts:
                note += "; 其余子句未同步到 Doris"
                if dropped:
                    note += " (MySQL 专有子句: %s)" % ", ".join(dropped)
                if dropped_parts:
                    note += "; " + "; ".join(
                        "%s —— %s" % (p, r) for p, r in dropped_parts)
        else:
            note = "列定义全是 MySQL 专有/不支持的子句"
            if dropped:
                note += " (%s)" % ", ".join(dropped)
            note += ", 无法转换"
            if dropped_parts:
                note += "; " + "; ".join(
                    "%s —— %s" % (p, r) for p, r in dropped_parts)
        return {
            "sql": "",
            "note": note,
            "dropped_parts": dropped_parts,
            "after_fixed": after_fixed,
            "added_columns": added_columns,
            "already_existing": already_existing,
        }
    # ★ ADD COLUMN 与只改注释的 MODIFY COLUMN 合成**同一条** ALTER:
    #   Doris 的 schema change 是异步的, 变更期间表状态是 SCHEMA_CHANGE,
    #   期间再发任何 ALTER 都会被拒 -> 能合成一条就只触发一次 schema change。
    #   每个 kept 片段都是**裸列定义** (入口处已归一化, 见上方注释),
    #   所以这里**逐个**补前缀: "ADD COLUMN " + ", ADD COLUMN ".join(kept)
    #   —— 不能用 ", ".join(kept), 否则只有第一列带 ADD COLUMN。
    if kept:
        clause = "ADD COLUMN " + ", ADD COLUMN ".join(kept)
        if modify_parts:
            clause += ", " + ", ".join(modify_parts)
    else:
        clause = ", ".join(modify_parts)
    sql = "ALTER TABLE `%s` %s;" % (target_table, clause)
    note = ""
    if dropped:
        note = "已剥离 MySQL 专有子句: %s" % ", ".join(dropped)
    if dropped_parts:
        note = (note + "; " if note else "") + "已跳过 Doris 侧不支持的列级子句: %s" % (
            "; ".join(p for p, _r in dropped_parts))
    if modify_notes:
        note = (note + "; " if note else "") + "; ".join(modify_notes)
    if widened:
        note = (note + "; " if note else "") + "字符列长度统一放大到 Doris 上限: %s" % "; ".join(widened)
    if after_fixed:
        note = (note + "; " if note else "") + (
            "已忽略无效的 AFTER 列位置引用 (列已同步, 但列顺序与源库不同): %s"
            % "; ".join("列 `%s` AFTER `%s` —— %s" % (c, r, w) for c, r, w in after_fixed)
        )
    if already_existing:
        note = (note + "; " if note else "") + (
            "目标表已有所列的列, 未重复 ADD: %s"
            % "; ".join("列 `%s` —— %s" % (c, r) for c, r in already_existing)
        )
    return {
        "sql": sql,
        "note": note,
        "dropped_parts": dropped_parts,
        "after_fixed": after_fixed,
        "added_columns": added_columns,
        "already_existing": already_existing,
    }


def _to_doris_add_column(coldef: str, target_table: str, meta_fetcher=None,
                         source_comment_fetcher=None, source_table: str = "",
                         known_columns=None) -> tuple:
    """MySQL ADD COLUMN -> Doris ADD COLUMN (兼容入口, 只返回 (sql, note))。

    剥掉 MySQL 专有子句 (ALGORITHM/LOCK/ENGINE/ROW_FORMAT/CHARSET/COLLATE/FIRST ...)
    与 Doris 侧不支持的列级子句 (MODIFY/CHANGE/DROP/ALTER COLUMN, ADD INDEX/KEY/...),
    保留 COMMENT / AFTER / NOT NULL / DEFAULT。

    meta_fetcher / source_comment_fetcher 见 _convert_doris_add_column() 的说明。

    Returns:
        (sql, note)  sql 空串 = 转换失败;  note = 转换说明 (写日志用)
    """
    result = _convert_doris_add_column(
        coldef, target_table,
        meta_fetcher=meta_fetcher,
        source_comment_fetcher=source_comment_fetcher,
        source_table=source_table,
        known_columns=known_columns,
    )
    return result["sql"], result["note"]


def _to_doris_delete(rest: str, target_table: str) -> tuple:
    """MySQL DELETE -> Doris DELETE。

    剥掉 LIMIT —— 两边都是「任意 N 行」, 命中的行可能不同, 带着 LIMIT 同步会删错行。

    Returns:
        (sql, note)
    """
    note = ""
    new_rest = rest or ""
    m = re.search(r"\s+LIMIT\s+\d+(\s+OFFSET\s+\d+)?\s*$", new_rest, re.IGNORECASE)
    if m:
        new_rest = new_rest[: m.start()]
        note = "已剥离 LIMIT (MySQL 与 Doris 的「任意 N 行」命中可能不同)"
    tail = new_rest.strip()
    sql = "DELETE FROM `%s`%s;" % (target_table, (" " + tail) if tail else "")
    return sql, note


def _doris_target_candidates(pair, table_name: str) -> tuple:
    """算这张源表对应的 Doris 候选表名。

    表级覆盖优先 (DdlSyncTable.target_table_name), 否则按
    ods_<库简称>_<源表名>_<后缀> 规则拼候选。

    Returns:
        (candidates, reason)  reason 非空 = 推不出来
    """
    from ..models import DdlSyncTable
    override = ""
    try:
        for name in DdlSyncTable.objects.filter(
            pair=pair, table_name=table_name
        ).values_list("target_table_name", flat=True):
            if name:
                override = name.strip()
                break
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "ddl_sync: 读表级覆盖失败 pair=%s table=%s: %s", pair.id, table_name, exc
        )
    if override:
        return [override], ""

    prefix = (getattr(pair, "target_table_prefix", "") or "").strip()
    if not prefix:
        return [], "库对没配 Doris 库简称 (target_table_prefix), 推不出 Doris 表名"
    raw = (getattr(pair, "target_table_suffixes", "") or "").strip()
    suffixes = [s.strip() for s in raw.split(",") if s.strip()] or ["df", "di"]
    return [
        "%s_%s_%s_%s" % (_DORIS_TABLE_PREFIX, prefix, table_name, sfx)
        for sfx in suffixes
    ], ""


def _doris_existing_tables(pair, candidates: list) -> tuple:
    """查 Doris 目标库里哪些候选表**真实存在**。

    生产 ods 库实测: 每个源表只对应一张 Doris 表 (严格 1:1), 所以这里取交集后
    通常只剩 1 个。目标表不存在是常态 (源表覆盖率只有 20%), 要跳过不是报错。

    Returns:
        (existing, reason)  reason 非空 = 查不动 (保守跳过)
    """
    if not candidates:
        return [], "没有候选表名"
    try:
        import pymysql
        ti = pair.target_instance
        user, password = ti.get_username_password()
        conn = pymysql.connect(
            host=ti.host, port=ti.port, user=user, password=password,
            database=pair.target_db, connect_timeout=5, autocommit=True,
            charset="utf8mb4",
        )
        try:
            with conn.cursor() as cur:
                ph = ", ".join(["%s"] * len(candidates))
                cur.execute(
                    "SELECT TABLE_NAME FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA=%%s AND TABLE_TYPE='BASE TABLE' "
                    "AND TABLE_NAME IN (%s)" % ph,
                    [pair.target_db] + list(candidates),
                )
                found = {r[0] for r in cur.fetchall()}
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "ddl_sync: 查 Doris 目标表失败 pair=%s db=%s: %s",
            getattr(pair, "id", "?"), getattr(pair, "target_db", "?"), exc,
        )
        return [], (
            "查 Doris 目标库 %s 失败 (%s), 保守跳过同步"
            % (getattr(pair, "target_db", "?"), str(exc)[:120])
        )
    return [c for c in candidates if c in found], ""


def _sync_doris_pair(instance, pair, statements: list) -> None:
    """Doris 分支: 名单判定 -> 目标表映射 -> 语法转换 -> 建镜像工单 -> 写 history。

    ## CUSTOM-MODIFIED: Doris 目标库支持 @ 2026-11-20 @ mavis
    ## 关联: docs/designs/2026-11-20_doris-sync-design.md §5.3
    ##
    ## 跟 MySQL 分支的差别:
    ##   - 只放行 ADD COLUMN / DELETE (其余语句 skipped + 写明原因)
    ##   - 目标表名按 ods_<简称>_<表名>_<后缀> 映射 (还要查目标库确认存在)
    ##   - SQL 要转成 Doris 能吃的语法 (剥 MySQL 专有子句 / 剥 LIMIT)
    ##   - 镜像工单强制 enable_gh_ost=False (gh-ost 是 MySQL 专用, Doris 会炸)
    """
    kept = []       # [(源表, 目标表, doris_sql, 源sql, note)]
    skipped = []    # [(源表, 源sql, 原因)]
    ## CUSTOM-MODIFIED: 2026-12-14 MODIFY COLUMN 只同步 comment @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    ## 每个同步对建一次 fetcher (按目标表缓存列定义) -> MODIFY COLUMN 能判断
    ## 「注释变没变」, 而不是无脑整段剥掉。
    meta_fetcher = _make_doris_column_meta_fetcher(pair)
    ## 判定基准 = 源库当前 (改动前) 的注释 -> 另建一个按源表缓存的取值器。
    ## CUSTOM-MODIFIED: 2026-12-14 @ mavis
    ## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md
    source_comment_fetcher = _make_source_column_comment_fetcher(pair)
    ## ★ 同一镜像工单里多条 ALTER 顺序执行 -> 前面语句已 ADD 的列, 对后面的语句来说「已存在」
    ##   (Doris 目标表结构快照是**转换时刻**的, 查不到还没执行的语句刚加的列)
    ##   CUSTOM-MODIFIED: 2026-12-15 @ mavis
    ##   关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
    known_added = {}

    for stmt in statements:
        table = stmt.get("table") or ""
        if not stmt.get("supported"):
            skipped.append((
                table, stmt.get("full", ""),
                stmt.get("reason") or "该语句不支持同步到 Doris",
            ))
            continue
        if not _should_sync(pair, table):
            skipped.append((table, stmt.get("full", ""), "白/黑名单不匹配 (orphan)"))
            continue

        candidates, reason = _doris_target_candidates(pair, table)
        if not candidates:
            skipped.append((table, stmt.get("full", ""), reason))
            continue

        existing, reason = _doris_existing_tables(pair, candidates)
        if not existing:
            reason = reason or (
                "Doris 目标库 %s 无对应表 (候选: %s)"
                % (getattr(pair, "target_db", "?"), ", ".join(candidates))
            )
            skipped.append((table, stmt.get("full", ""), reason))
            continue

        for target_table in existing:
            dropped_parts = []
            after_fixed = []
            added_columns = []
            already_existing = []
            if stmt["kind"] == "add_column":
                ## CUSTOM-MODIFIED: 2026-12-10 用结构化转换结果 @ mavis
                ## 关联: docs/changelogs/2026-12-10_ddl-sync-doris-modify-column-strip.md
                ## 要拿到「被剥掉的列级子句」, 好单独留一条 skipped 审计 ——
                ## DBA 得能看到「这张表有一段子句没同步到 Doris」,
                ## 而不是只看到 synced 就以为两边结构完全一致。
                _conv = _convert_doris_add_column(
                    stmt["coldef"], target_table,
                    meta_fetcher=meta_fetcher,
                    source_comment_fetcher=source_comment_fetcher,
                    source_table=table,
                    known_columns=known_added.get(target_table))
                sql, note = _conv["sql"], _conv["note"]
                dropped_parts = _conv["dropped_parts"]
                after_fixed = _conv["after_fixed"]
                added_columns = _conv["added_columns"]
                already_existing = _conv["already_existing"]
            else:
                sql, note = _to_doris_delete(stmt.get("rest", ""), target_table)
            if not sql:
                skipped.append((table, stmt.get("full", ""), note or "语句转换失败"))
                continue
            ## 本条语句新增的列 -> 记进累加器 (同一工单后面的语句可以引用)
            known_added.setdefault(target_table, set()).update(added_columns)
            kept.append((table, target_table, sql, stmt.get("full", ""), note))
            ## ★ AFTER 列位置引用无效 -> 单独留一条审计 (DBA 要能看到
            ##   「这一列的列顺序与源库不同」, 而不是只看到 synced 就以为两边完全一致)
            ##   CUSTOM-MODIFIED: 2026-12-15 @ mavis
            ##   关联: docs/changelogs/2026-12-15_ddl-sync-doris-after-ref-check.md
            if after_fixed:
                skipped.append((
                    table, stmt.get("full", ""),
                    "以下 AFTER 列位置引用无效, 已忽略 (列已同步到 Doris, 列顺序与源库不同): %s" % "; ".join(
                        "列 `%s` AFTER `%s` —— %s" % (c, r, w) for c, r, w in after_fixed),
                ))
            ## ★ 幂等处置单独留一条审计 (DBA 要能看到「这一列本来就在, 没重复加」)
            ##   CUSTOM-MODIFIED: 2026-12-15 @ mavis
            ##   关联: docs/changelogs/2026-12-15_ddl-sync-doris-add-existing-column.md
            if already_existing:
                skipped.append((
                    table, stmt.get("full", ""),
                    "以下列在 Doris 目标表已存在, 已跳过 (未重复 ADD): %s" % "; ".join(
                        "列 `%s` —— %s" % (c, r) for c, r in already_existing),
                ))
            ## CUSTOM-MODIFIED: 2026-12-10 被剥掉的列级子句单独留审计 @ mavis
            ## 关联: docs/changelogs/2026-12-10_ddl-sync-doris-modify-column-strip.md
            if dropped_parts:
                skipped.append((
                    table, stmt.get("full", ""),
                    "以下子句未同步到 Doris (其余子句已同步): %s" % "; ".join(
                        "%s —— %s" % (p, r) for p, r in dropped_parts),
                ))

    # 1. skipped 写 history (DBA 排查用)
    for table, src_sql, reason in skipped:
        DdlSyncHistory.objects.create(
            pair=pair,
            source_workflow=instance,
            table_name=table or "(未识别)",
            ddl_text=src_sql,
            sync_status="skipped",
            error_message=reason,
            finished_at=timezone.now(),
        )

    if not kept:
        return

    # 2. 拼镜像工单 SQL (一个源工单 -> 一个镜像工单, 多条语句都放进去)
    kept_sql = "\n".join([k[2] for k in kept])

    try:
        target_workflow = create_target_workflow(instance, pair, kept_sql)
    except Exception as e:  # noqa: BLE001
        logger.exception(
            "ddl_sync._sync_doris_pair: 创建镜像工单失败 pair=%s kept_count=%s",
            pair.id, len(kept),
        )
        for table, target_table, sql, src_sql, note in kept:
            DdlSyncHistory.objects.create(
                pair=pair,
                source_workflow=instance,
                table_name=table or "(未识别)",
                ddl_text=src_sql,
                transformed_ddl_text=sql,
                sync_status="failed",
                error_message="创建镜像工单失败: %s" % e,
                finished_at=timezone.now(),
            )
        return

    # 3. 写 syncing history (转换说明只进日志, 不污染 error_message —— D25 语义)
    for table, target_table, sql, src_sql, note in kept:
        DdlSyncHistory.objects.create(
            pair=pair,
            source_workflow=instance,
            target_workflow=target_workflow,
            table_name=table or "(未识别)",
            ddl_text=src_sql,
            transformed_ddl_text=sql,
            sync_status="syncing",
        )
        if note:
            logger.info(
                "ddl_sync._sync_doris_pair: 语句转换说明 pair=%s %s -> %s: %s",
                pair.id, table, target_table, note,
            )
    logger.info(
        "ddl_sync._sync_doris_pair: 镜像工单创建成功 pair=%s kept=%s skipped=%s target_wf=%s",
        pair.id, len(kept), len(skipped), target_workflow.id,
    )


# ===== 创建镜像工单 =====

@transaction.atomic
def create_target_workflow(source_workflow: SqlWorkflow, pair: DdlSyncPair, transformed_ddl_text: str) -> SqlWorkflow:
    """R3 镜像工单 - 业务库 DDL PASSED → 创建历史库镜像工单 + 走 audit_setting 自动配置.

    ## CUSTOM-MODIFIED: D22 镜像工单 group_id 改走 pair.target_group (历史库组) @ 2026-09-03 @ mavis
    ## 业务: 镜像工单审批流必须走历史库组, 不是业务组
    ## 根因: D9 实战 group_id=source_workflow.group_id, Instance 是 M2M ResourceGroup 没 group_id 字段,
    ##       fallback 用业务组 → wf#121 走 group 25 "测试组" audit_auth_groups='14,3',
    ##       不是用户期望的 group 22 "prod core for 历史库" '3'
    ## 修法: pair.target_group 必填 (DBA 配库对时显式选), create_target_workflow 走 pair.target_group.group_id
    ## 关联: docs/changelogs/2026-09-03_ddl-sync-w2-d22-mirror-target-group.md

    ## CUSTOM-MODIFIED: R3 create_target_workflow @ 2026-09-01 @ mavis
    实战要点 (W1-D3 §5.1 拍板 + 8/27 实战):
    - group_id/group_name 走 pair.target_group (历史库组, D22 改)
    - audit_auth_groups="" 占位, create_audit() 会从 WorkflowAuditSetting 自动配
    - status="workflow_manreviewing" 默认走人工审核 (W1-D3 §5.2 8/27 避坑: 镜像工单不自动跑)
    - SqlWorkflowContent 跟 SqlWorkflow 是 OneToOne, 必建 (W1-D3 §5.1 实战补)
    - D22: pair.target_group 必填, 没配 reject 抛 TargetGroupNotConfiguredError
    """
    # D22: pair.target_group 必填, 没配直接抛错 (DBA 拍板 A 方案: 强制配, 不 fallback 走业务组)
    if not pair.target_group:
        raise TargetGroupNotConfiguredError(
            f"DdlSyncPair id={pair.id} ({pair.name}) 没配 target_group, "
            f"镜像工单不能走业务组 (违反 D22 设计), "
            f"请 DBA 在配库对页 pair_form.html 显式选镜像工单审批组 (如 'prod core for 历史库')"
        )
    target_group = pair.target_group  # ResourceGroup object

    ## CUSTOM-MODIFIED: Doris 目标库强制禁用 gh-ost @ 2026-11-20 @ mavis
    ## 关联: docs/designs/2026-11-20_doris-sync-design.md §5.3
    ## 根因: 镜像工单原本从源工单继承 enable_gh_ost —— 但 gh-ost 是 **MySQL 专用**工具
    ##       (依赖 mysqlbinlog / InnoDB 在线 DDL), 在 Doris 上跑必然失败
    ##       (Doris 是 MPP 引擎, 有自己的 schema change 机制)
    ## 修法: Doris 目标库一律 enable_gh_ost=False
    enable_gh_ost = (
        False if _is_doris_pair(pair)
        else getattr(source_workflow, "enable_gh_ost", False)
    )

    target_workflow = SqlWorkflow.objects.create(
        workflow_name=f"[镜像] {source_workflow.workflow_name}",
        group_id=target_group.group_id,           # D22: 改走历史库组
        group_name=target_group.group_name,       # D22: 改走历史库组
        engineer=source_workflow.engineer,
        engineer_display=source_workflow.engineer_display or "",
        audit_auth_groups="",  # 占位, create_audit() 会从 WorkflowAuditSetting 自动配
        status="workflow_manreviewing",  # 默认走人工审核 (W1-D3 §5.2 8/27 避坑)
        syntax_type=source_workflow.syntax_type,
        is_backup=source_workflow.is_backup,
        instance=pair.target_instance,
        db_name=pair.target_db,
        ## CUSTOM-MODIFIED: DBA-bug-13 镜像工单继承源工单 enable_gh_ost + gh_ost_mode @ 2026-09-22 @ mavis
        ## 关联: docs/changelogs/2026-09-22_dba-bug-13-mirror-ef-loop-button.md
        ## 根因: 镜像工单 enable_gh_ost=0 (默认值), 业务方/管理员需要再次点 "启用 gh-ost" 按钮
        ##       才能触发 gh-ost 流程 (跟源工单已经走完的流程重复)
        ## 业务 (9/22 wf#4877→wf#4878): 业务方源工单走完 gh-ost (task #33 success),
        ##       DDL-Sync 触发镜像工单 wf#4878, 但 enable_gh_ost=0 → 镜像工单详情页显示"启用 gh-ost"按钮
        ## 修法: 复制 enable_gh_ost + gh_ost_mode 字段
        ##       配合 views.py:640-660 lazy auto-enable 逻辑 (enable_gh_ost=True + review_pass + 无 task → 自动 _enable_ghost_for_workflow)
        ##       下次业务方打开镜像工单详情页时自动创建 DdlGhostTask, detail.html 显示进度面板, 不再显示"启用 gh-ost"按钮
        enable_gh_ost=enable_gh_ost,
        gh_ost_mode=getattr(source_workflow, "gh_ost_mode", "smart") or "smart",
    )
    # OneToOne 关联 sql_content (W1-D3 §5.1 实战补, 不建会报 DoesNotExist)
    ## CUSTOM-MODIFIED: D21 镜像工单 review_content 填 placeholder (9/3 11:25 实战) @ 2026-09-03 @ mavis
    ## 业务: 业务 RD 拿到镜像工单想知道 SQL, Archery detail.html "工单详情" tab 主表依赖 review_content
    ## 根因: D9 阶段 1 review_content="[]" (空 list) → detail_content 端点 json.loads 后 loaded_rows=[] → 主表空, 子表展不开
    ## 修法: 镜像工单创建时填 1 行 placeholder (ReviewSet json 格式 [dict]), 走 Archery 原本设计
    ##       老的镜像工单 (D9-D20 期间) review_content="[]" 走 D20 8/26 inline 区域 SQL 块兜底
    ## 关联 changelog: docs/changelogs/2026-09-03_ddl-sync-w2-d21-mirror-review-content-placeholder.md
    placeholder_review_content = json.dumps([{
        "id": 0,
        "stage": "自动同步",
        "errlevel": 0,
        "stagestatus": "镜像工单已生成, 等待人工审核",
        "errormessage": (
            f"DDL 跨库同步自动生成的镜像工单 (源工单 #{source_workflow.id})"
            " · 走当前配置审批流 · "
            "DBA 审过+执行, 历史库自动同步"
        ),
        "sql": transformed_ddl_text,
        "affected_rows": 0,
        "sequence": "0",
        "backup_dbname": "",
        "execute_time": "",
        "sqlsha1": "",
        "backup_time": "",
        "actual_affected_rows": "",
    }], ensure_ascii=False)
    SqlWorkflowContent.objects.create(
        workflow=target_workflow,
        sql_content=transformed_ddl_text,
        review_content=placeholder_review_content,
        execute_result="",
    )
    # 走 audit_setting 自动配置 (从 WorkflowAuditSetting 拿当前 group_id + workflow_type=SQL_REVIEW 的 audit_auth_groups)
    try:
        audit_handler = get_auditor(workflow=target_workflow)
        audit_handler.create_audit()
    except AuditException as e:
        # audit_setting 没配的 fallback: 留空 audit_auth_groups, 等 DBA 兜底配
        logger.warning(
            "ddl_sync.create_target_workflow: audit_setting 配失败, fallback 留空: %s",
            e,
        )
    return target_workflow


# ===== Signal handler =====

@receiver(post_save, sender=SqlWorkflow)
def workflow_passed_handler(sender, instance, created, **kwargs):
    """Signal handler: 业务库 SqlWorkflow 状态变 PASSED → 触发同步.

    ## CUSTOM-MODIFIED: R3 workflow_passed_handler @ 2026-09-01 @ mavis
    避坑 (W1-D3 §9.3 实战 5):
    1. **异常兜底**: 整个 try/except, 异常不能阻塞业务库 DDL 主流程
    2. **post_save 触发频繁**: 只在 status=workflow_review_pass (audit PASSED) 时触发
    3. **disabled 跳过**: pair.enabled=False 不创建 history
    4. **orphan 跳过**: 表名不在白/黑名单 → skipped 记录 (DBA 排查)

    ## CUSTOM-MODIFIED: DBA-bug 51 防重三层 @ 2026-10-28 @ mavis
    ## 关联: docs/changelogs/2026-10-28_dba-bug-51-duplicate-mirror-workflow.md
    ## 根因 (10/28 wf#5023 → 产出 wf#5027 + wf#5028 两个完全相同的镜像工单):
    ##   post_save 对**每一次 save()** 都会触发, 而原判据只有 "status == workflow_review_pass",
    ##   它回答的是"这个工单现在是不是已过审", 不是"这次 save 是不是把状态**改成**了已过审"。
    ##   → 工单一旦进入 workflow_review_pass, 之后任何一次 save (哪怕只改
    ##     native_alter_results 这种跟同步毫不相干的字段) 都会重跑一遍完整同步流程
    ##     → 再建一个镜像工单 + 再写一条 history。
    ##   实证触发源 (生产 10:47:04 时间线, 两次间隔 153ms):
    ##     第 1 次 = 审批通过 save(status)
    ##     第 2 次 = ddl_gh_ost/views.py:540 save(update_fields=["native_alter_results"])
    ##              (lazy auto-enable → _enable_ghost_for_workflow 写分流结果)
    ##   ⚠ 老注释写的 "DdlSyncHistory.sync_status='syncing' 唯一约束防重" 是**空头支票**:
    ##     models.py 里 DdlSyncHistory 只有 indexes, 从来没有 unique 约束, 防重从未落地。
    ## 修法 (三层, 缺一不可):
    ##   1. 源头: update_fields 明确不含 status → 本次保存与同步判定无关 → 直接 return
    ##   2. 幂等: 该 (source_workflow, pair) 已有 DdlSyncHistory 记录 → 跳过整个 pair
    ##      (一个源工单对一个库对最多一个镜像工单, 与 create_target_workflow 调用粒度一致)
    ##   3. 并发: transaction.atomic() + select_for_update() 锁源工单行, 把同一源工单的
    ##      并发触发串行化 (等价于唯一约束, 但**零 schema 变更** ——
    ##      加 UniqueConstraint(source_workflow, pair, table_name) 会撞"同表多 ALTER"合法场景,
    ##      详见 changelog §3.3)
    """
    # 9/1 W1-D3 §9.3 实战 1: 整个 try/except 兜底, 异常不能阻塞业务库 DDL 主流程
    try:
        # 1. 只在 audit PASSED 时触发 (created 不触发, workflow_review_pass 才触发)
        if created:
            return
        if instance.status != "workflow_review_pass":
            return

        ## CUSTOM-MODIFIED: DBA-bug 51 第 1 层 · 源头消除二次触发 @ 2026-10-28 @ mavis
        ## 关联: docs/changelogs/2026-10-28_dba-bug-51-duplicate-mirror-workflow.md
        ## Django 的 post_save 会把 save(update_fields=[...]) 的 update_fields 原样传下来。
        ## 当本次保存明确只更新了**非 status** 字段时 (典型: gh-ost lazy auto-enable 写
        ## native_alter_results), 这次 save 跟"工单刚通过审核"毫无关系, 不该触发同步。
        ## 不影响: save(update_fields=["status", ...]) / 全量 save() (update_fields=None)。
        update_fields = kwargs.get("update_fields")
        if update_fields and "status" not in update_fields:
            logger.debug(
                "ddl_sync.workflow_passed_handler: 本次保存未涉及 status (update_fields=%s), "
                "跳过同步触发 instance=%s",
                update_fields, getattr(instance, "id", "?"),
            )
            return

        # 双重保险: audit.current_status = PASSED 才算
        audit = instance.get_audit()
        if not audit or audit.current_status != WorkflowStatus.PASSED:
            return

        # 2. 拿 sql_content (OneToOne 关联, 没有就跳过)
        try:
            sql_content = instance.sqlworkflowcontent.sql_content or ""
        except SqlWorkflowContent.DoesNotExist:
            return

        # 3. 找匹配库对 (DBA 配的 enabled 库对)
        pairs = DdlSyncPair.objects.filter(
            source_instance=instance.instance,
            source_db=instance.db_name,
            enabled=True,
        )
        if not pairs.exists():
            return
        pairs = list(pairs)

        ## CUSTOM-MODIFIED: Doris 目标库对走新分支 @ 2026-11-20 @ mavis
        ## 关联: docs/designs/2026-11-20_doris-sync-design.md §5.3
        ## MySQL 目标: 原有逻辑 (所有 ALTER 都同步) —— **一行不改**
        ## Doris 目标: 新分支 (只放行 ADD COLUMN / DELETE, 且要做表名映射 + 语法转换)
        doris_pairs = [p for p in pairs if _is_doris_pair(p)]
        mysql_pairs = [p for p in pairs if not _is_doris_pair(p)]

        # 4. CUSTOM-MODIFIED: 9/17 DDL-Sync-Bug-A 提取所有 ALTER (不只第一个) @ 2026-09-17 @ mavis
        # 关联: docs/changelogs/2026-09-17_ddl-sync-multi-alter-mixed-blacklist.md
        # 老逻辑: table_name = _extract_table_name(sql_content) 只返第一个 ALTER
        # 新逻辑: 扫所有 ALTER, 每个独立判定白/黑名单
        all_alters = _extract_all_alters(sql_content) if mysql_pairs else []
        # ★ Doris 分支: 只认 ADD COLUMN / DELETE (其它语句 skipped + 写明原因)
        doris_statements = _extract_doris_statements(sql_content) if doris_pairs else []
        if not all_alters and not doris_statements:
            return  # 没 ALTER / 没可同步语句, 不触发 (Phase 2 加 CREATE/DROP/RENAME)

        ## CUSTOM-MODIFIED: DBA-bug 51 第 2+3 层 · 幂等 + 并发串行 @ 2026-10-28 @ mavis
        ## 关联: docs/changelogs/2026-10-28_dba-bug-51-duplicate-mirror-workflow.md
        ## 第 2 层 (幂等): 一个源工单对一个库对最多产出一个镜像工单 ——
        ##   与 create_target_workflow() 的调用粒度一致 (pair 循环里每个 pair 只调一次)。
        ##   查该 (source_workflow, pair) 是否已有 DdlSyncHistory 记录, 有 → 跳过整个 pair。
        ##   判据取"任意状态"而不是只查 syncing/synced:
        ##     - skipped (黑名单不匹配 / 目标库无表) 同样代表"已判定过", 不该每次触发重判重写
        ##     - failed (镜像工单创建失败) 不该自动无限重试, 失败原因已落库, DBA 人工介入
        ## 第 3 层 (并发): select_for_update 锁源工单行, 把同一源工单的并发触发串行化;
        ##   否则两个请求同时进入时都查不到记录 → 都建工单 (先查后写 race)。
        ##   等价于唯一约束, 但**零 schema 变更** (加 UniqueConstraint 会撞"同表多 ALTER"合法场景)。
        ## 第 3 层 (并发): 事务块 + 锁源工单行, 把同一源工单的并发触发串行化
        ##   只有真实 SqlWorkflow 才进事务块 —— 单元测试用的替身对象 (FakeWorkflow 等) 不碰 DB,
        ##   走 nullcontext 无事务路径 (加锁与幂等查询同步跳过, 见下方 isinstance 判断)。
        ##   进事务失败不能阻断同步 (handler 的兜底原则) —— 退化为"无锁幂等"模式。
        if isinstance(instance, SqlWorkflow):
            tx_ctx = transaction.atomic()
        else:
            tx_ctx = nullcontext()
        with tx_ctx:
            # 第 3 层 (并发): 锁住源工单行, 把同一源工单的并发触发串行化
            #   (SQLite 后端不支持 select_for_update, Django 会静默忽略)
            #   加锁失败不能阻断同步 (handler 的兜底原则) —— 退化为"无锁幂等"模式。
            if isinstance(instance, SqlWorkflow):
                try:
                    locked_wf = SqlWorkflow.objects.select_for_update().filter(
                        pk=instance.pk
                    ).first()
                    if locked_wf is None:
                        logger.warning(
                            "ddl_sync.workflow_passed_handler: 源工单已不存在, 跳过 instance=%s",
                            instance.pk,
                        )
                        return
                except Exception:
                    logger.warning(
                        "ddl_sync.workflow_passed_handler: 加锁失败, 退化为无锁幂等模式 "
                        "instance=%s",
                        getattr(instance, "id", "?"), exc_info=True,
                    )

            # 5. 对每个匹配库对触发同步 (循环每个 pair, 每个 ALTER 独立判定)
            for pair in pairs:
                # 第 2 层 (幂等): 该 (源工单, 库对) 已处理过 → 跳过, 绝不重复生成镜像工单
                already_done = False
                if isinstance(instance, SqlWorkflow):
                    try:
                        already_done = DdlSyncHistory.objects.filter(
                            source_workflow_id=instance.pk,
                            pair_id=pair.id,
                        ).exists()
                    except Exception:
                        logger.warning(
                            "ddl_sync.workflow_passed_handler: 幂等检查失败, 继续执行 "
                            "instance=%s pair=%s",
                            getattr(instance, "id", "?"), pair.id, exc_info=True,
                        )
                if already_done:
                    logger.info(
                        "ddl_sync.workflow_passed_handler: (源工单, 库对) 已处理过, 跳过重复同步 "
                        "src_wf=%s pair=%s",
                        instance.pk, pair.id,
                    )
                    continue

                ## ★ CUSTOM-MODIFIED: Doris 目标库走新分支 @ 2026-11-20 @ mavis
                ## 关联: docs/designs/2026-11-20_doris-sync-design.md §5.3
                ## (只放行 ADD COLUMN / DELETE; 目标表名要映射; SQL 要转 Doris 语法)
                if _is_doris_pair(pair):
                    _sync_doris_pair(instance, pair, doris_statements)
                    continue

                kept_alters = []       # 通过 _should_sync 的 ALTER
                skipped_alters = []    # 没通过的 ALTER (DBA 排查)

                # 5.1 对每个 ALTER 独立判定白/黑名单
                for alter in all_alters:
                    if _should_sync(pair, alter["table"]):
                        kept_alters.append(alter)
                    else:
                        skipped_alters.append(alter)

                # 5.2 写 skipped history (每个 skipped ALTER 一条, DBA 排查用)
                for alter in skipped_alters:
                    DdlSyncHistory.objects.create(
                        pair=pair,
                        source_workflow=instance,
                        table_name=alter["table"],
                        ddl_text=alter["full"],
                        sync_status="skipped",
                        error_message="白/黑名单不匹配 (orphan) - 9/17 DDL-Sync-Bug-A 多 ALTER split",
                        finished_at=timezone.now(),
                    )

                # 5.3 没 kept ALTER → 不创建镜像工单 (但已写 skipped history, 给 DBA 排查)
                if not kept_alters:
                    continue

                ## CUSTOM-MODIFIED: DBA-bug-49 目标库表存在性预检 @ 2026-10-27 @ mavis
                ## 关联: docs/changelogs/2026-10-27_dba-bug-49-ddl-sync-whitelist-and-target-precheck.md
                ## 业务: 历史库是定期归档的快照, 源库新表在历史库**不存在**。
                ##       这类表生成镜像工单后执行必然失败 (10/27 wf#5021 实例:
                ##       "表 'hly_whitebar.deduct_way_change_record' 不存在")。
                ##       历史库同步的前提是**两边有对应的表**, 所以生成工单前先确认。
                ## 修法: 目标库没这张表 → 不生成镜像工单, 记 skipped + 明确原因。
                ##       查不动 (连不上/权限不足) → 同样跳过 (保守: 不能确认就不生成)。
                ## BUGFIX (10/27 E2E 抓到): 初版写成 `kept_alters, target_missing_alters = [], []`,
                ##       先把 kept_alters 清空再 for 遍历 → 遍历空列表 → kept 永远为空
                ##       → `if not kept_alters: continue` → **一个镜像工单都不会生成** (100% 静默失效)。
                ##       修法: 用新变量 still_kept 收集, 最后再赋回 kept_alters。
                target_missing_alters = []
                still_kept = []
                for alter in kept_alters:
                    _exists, _reason = _target_table_exists(pair, alter["table"])
                    if _exists:
                        still_kept.append(alter)
                    else:
                        target_missing_alters.append((alter, _reason))
                kept_alters = still_kept

                for alter, _reason in target_missing_alters:
                    DdlSyncHistory.objects.create(
                        pair=pair,
                        source_workflow=instance,
                        table_name=alter["table"],
                        ddl_text=alter["full"],
                        sync_status="skipped",
                        error_message=_reason,
                        finished_at=timezone.now(),
                    )
                    logger.info(
                        "ddl_sync: 目标库无此表, 跳过同步 pair=%s table=%s: %s",
                        pair.id, alter["table"], _reason,
                    )

                if not kept_alters:
                    continue

                # 5.4 拼 kept 的 sql_content (只含通过名单的 ALTER, 不是全文)
                kept_sql = "\n".join([alter["full"] for alter in kept_alters])

                # 5.5 应用 transform_rule (Phase 1-2 简化: 原样返回)
                transformed_ddl = _apply_transform_rule(kept_sql, pair, kept_alters[0]["table"])

                # 5.6 创建镜像工单 + 走 audit_setting
                try:
                    target_workflow = create_target_workflow(instance, pair, transformed_ddl)
                except Exception as e:
                    # 镜像工单创建失败 (FK/group/audit 错), 标 failed 不阻塞主流程
                    logger.exception(
                        "ddl_sync.workflow_passed_handler: create_target_workflow 失败 pair=%s kept_count=%s",
                        pair.id, len(kept_alters),
                    )
                    # failed 记录 (每个 kept 一条)
                    for alter in kept_alters:
                        DdlSyncHistory.objects.create(
                            pair=pair,
                            source_workflow=instance,
                            table_name=alter["table"],
                            ddl_text=alter["full"],
                            transformed_ddl_text=transformed_ddl,
                            sync_status="failed",
                            error_message=f"创建镜像工单失败: {e}",
                            finished_at=timezone.now(),
                        )
                    continue

                # 5.7 写 syncing history (每个 kept 一条, target_workflow 共享)
                for alter in kept_alters:
                    DdlSyncHistory.objects.create(
                        pair=pair,
                        source_workflow=instance,
                        target_workflow=target_workflow,
                        table_name=alter["table"],
                        ddl_text=alter["full"],
                        transformed_ddl_text=transformed_ddl,
                        sync_status="syncing",
                    )
                logger.info(
                    "ddl_sync.workflow_passed_handler: 镜像工单创建成功 pair=%s kept_count=%s skipped_count=%s target_wf=%s",
                    pair.id, len(kept_alters), len(skipped_alters), target_workflow.id,
                )
    except Exception as e:
        # 9/1 W1-D3 §9.3 实战 1: 整个 try/except 兜底, 异常不能阻塞业务库 DDL 主流程
        logger.exception(
            "ddl_sync.workflow_passed_handler: 兜底异常 (不能阻塞主流程) instance=%s err=%s",
            getattr(instance, "id", "?"), e,
        )


# ===== 源工单终止 → 联动镜像工单 =====
# CUSTOM-MODIFIED: 9/2 D11 hotfix 实战设计漏洞修补 @ 2026-09-02 @ mavis
# 关联: docs/changelogs/2026-09-02_ddl-sync-w2-d11-cascade-handler.md
# 实战: 9/2 用户演练 #109 workflow_exception 实战 #110 还在待执行
#       实战设计: 源工单终止 (workflow_reject / workflow_abort / workflow_exception)
#       → 联动镜像工单同样终止, DdlSyncHistory 切 failed/skipped
# 实战: 跟 R3 workflow_passed_handler 对称, 实战 post_save signal
# 实战: 整个 try/except 兜底, 不能阻塞源工单状态变更主流程

@receiver(post_save, sender=SqlWorkflow)
def workflow_terminal_handler(sender, instance, created, **kwargs):
    """源工单终止 → 联动镜像工单同样终止 + DdlSyncHistory 切终态.

    ## CUSTOM-MODIFIED: 9/2 D11 hotfix 实战设计漏洞 @ 2026-09-02 @ mavis
    实战: 9/2 #109 workflow_exception 实战 #110 还在待执行
    修法: post_save signal 监听源工单 status 变 workflow_reject / workflow_abort / workflow_exception
          → 找 sync_status=syncing 的 DdlSyncHistory → 联动 target_workflow 同样终止
          → DdlSyncHistory 切 failed (workflow_exception) 或 skipped (workflow_reject / workflow_abort)
          → error_message 记录联动原因
    实战: 实战整个 try/except 兜底, 异常不能阻塞源工单状态变更主流程
    """
    try:
        # 1. created 不触发 (R3 signal handler 套路)
        if created:
            return

        # 2. 只在终态触发
        terminal_statuses = ('workflow_reject', 'workflow_abort', 'workflow_exception')
        if instance.status not in terminal_statuses:
            return

        # 3. 找 DdlSyncHistory(sync_status=syncing) 联动 target_workflow
        histories = DdlSyncHistory.objects.filter(
            source_workflow=instance,
            sync_status='syncing',
            target_workflow__isnull=False,
        )
        if not histories.exists():
            return

        # 4. 联动终止
        for h in histories:
            try:
                # 镜像工单状态 = 源工单状态 (workflow_reject / workflow_abort / workflow_exception)
                h.target_workflow.status = instance.status
                h.target_workflow.save(update_fields=['status'])

                ## CUSTOM-MODIFIED: 9/15 D7 联动 target_workflow audit.current_status (DBA-bug-7) @ 2026-09-15 @ mavis
                ## 关联: docs/changelogs/2026-09-15_todo-list-final-state-wf.md
                ## 根因 (9/15 18:30): 老逻辑只联动 wf.status + DdlSyncHistory, 没联动 audit, 导致
                ##       待办列表 (common/workflow.py:32) 过滤 audit.current_status=WAITING 时
                ##       还能命中终态 wf, 业务方待办列表里有 workflow_abort wf (马克群反馈)
                ## 修法: 把 target_workflow 的 audit.current_status 也联动到对应终态 (跟 wf.status 同步),
                ##       D25 思路一致 (联动所有相关表, 别只联动一两个)
                ## 实战新发现 (跨项目可复用): wf.status 联动必同时联动 audit.current_status
                from sql.models import WorkflowAudit
                from common.utils.const import WorkflowStatus as _WFStatus
                audit_status_map = {
                    'workflow_reject': _WFStatus.REJECTED,
                    'workflow_abort': _WFStatus.ABORTED,
                    'workflow_exception': _WFStatus.ABORTED,  # exception 也归 ABORTED (上游设计如此)
                }
                target_audits = WorkflowAudit.objects.filter(workflow_id=h.target_workflow_id)
                for ta in target_audits:
                    ta.current_status = audit_status_map.get(instance.status, _WFStatus.ABORTED)
                    ta.next_audit = "-1"
                    ta.save()

                # DdlSyncHistory 切终态
                if instance.status == 'workflow_exception':
                    h.sync_status = 'failed'
                else:
                    # workflow_reject / workflow_abort
                    h.sync_status = 'skipped'

                h.error_message = (
                    f'源工单 #{instance.id} {instance.status} → 联动终止镜像工单 #{h.target_workflow_id}'
                )
                h.finished_at = timezone.now()
                h.save()

                logger.info(
                    "ddl_sync.workflow_terminal_handler: 联动终止 pair=%s source_wf=%s target_wf=%s status=%s (含 audit 联动)",
                    h.pair_id, instance.id, h.target_workflow_id, instance.status,
                )
            except Exception as e:
                # 单条 history 处理失败, 不影响其他 history
                logger.exception(
                    "ddl_sync.workflow_terminal_handler: 联动失败 history=%s err=%s",
                    h.id, e,
                )
    except Exception as e:
        # 9/1 W1-D3 §9.3 实战 1 兜底: 异常不能阻塞源工单状态变更主流程
        logger.exception(
            "ddl_sync.workflow_terminal_handler: 兜底异常 (不能阻塞主流程) instance=%s err=%s",
            getattr(instance, "id", "?"), e,
        )


# ===== 镜像工单状态联动 DdlSyncHistory (D23 新加) =====
# CUSTOM-MODIFIED: 9/3 D23 镜像工单 status 变终态/完成 → 联动 DdlSyncHistory 切 synced/failed/skipped @ 2026-09-03 @ mavis
# 业务: 业务方期望业务库执行结束后, 镜像工单 status 联动到 DdlSyncHistory,
#       alert 块显示"已同步"而不是"同步中 (镜像工单已生成, 还没执行)"
# 根因: D11 hotfix 只修"源工单终止→联动镜像工单终止 + DdlSyncHistory 切终态",
#       缺"镜像工单自己执行完→联动 DdlSyncHistory"
#       实战: 9/3 14:42 用户演练 wf#128 alert 块显示"同步中", 
#             排查发现 wf#125 镜像工单 status=workflow_finish (DBA 已手动执行完),
#             DdlSyncHistory id=11 sync_status='syncing' 没人联动
# 实战: 跟 D11 workflow_terminal_handler 互补 — D11 管"源工单终止→镜像工单",
#       D23 管"镜像工单自己终态→DdlSyncHistory"
# 实战: 整个 try/except 兜底, 异常不能阻塞镜像工单状态变更主流程

def _extract_target_failure_reason(target_workflow) -> str:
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
    """镜像工单 status 变化 → 联动 DdlSyncHistory 切终态.

    ## CUSTOM-MODIFIED: 9/3 D23 镜像工单 status 联动 DdlSyncHistory @ 2026-09-03 @ mavis
    关联: docs/changelogs/2026-09-03_ddl-sync-w2-d23-mirror-target-workflow-sync-status.md

    监听 status:
      - workflow_finish → DdlSyncHistory.sync_status = 'synced' (DBA 手动审+执行成功)
      - workflow_reject / workflow_abort → 'skipped' (DBA 拒绝/中止)
      - workflow_exception → 'failed' (执行异常)

    跟 D11 workflow_terminal_handler 互补 (不冲突):
      - D11: instance 是 source_workflow, 找 DdlSyncHistory(source_workflow=instance)
      - D23: instance 是 target_workflow, 找 DdlSyncHistory(target_workflow=instance)
      - D11 触发的 target_workflow.save() 会触发 D23, 但 D11 已经切过 DdlSyncHistory.sync_status
        (不再是 'syncing'), D23 filter sync_status='syncing' 查不到, 不会重复切
    """
    try:
        # 1. created 不触发 (D11 套路)
        if created:
            return

        # 2. 只在终态/完成态触发
        final_statuses = (
            'workflow_finish', 'workflow_reject', 'workflow_abort', 'workflow_exception',
        )
        if instance.status not in final_statuses:
            return

        # 3. 找 DdlSyncHistory(sync_status=syncing, target_workflow=instance) 联动
        histories = DdlSyncHistory.objects.filter(
            target_workflow=instance,
            sync_status='syncing',
        )
        if not histories.exists():
            return

        # 4. 联动切终态
        for h in histories:
            try:
                if instance.status == 'workflow_finish':
                    new_sync_status = 'synced'
                elif instance.status == 'workflow_exception':
                    new_sync_status = 'failed'
                else:  # workflow_reject / workflow_abort
                    new_sync_status = 'skipped'

                h.sync_status = new_sync_status
                h.finished_at = timezone.now()
                # D25 修 error_message 字段语义: 只在 failed/skipped 时写原因,
                # synced 成功联动不污染 error_message 字段 (业务方会误以为出错了)
                # 关联: docs/changelogs/2026-09-03_ddl-sync-w2-d25-error-message-semantics.md
                ## CUSTOM-MODIFIED: 2026-12-10 error_message 写真实失败原因 @ mavis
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

                ## CUSTOM-MODIFIED: 9/15 D7 联动 audit.current_status (DBA-bug-7) @ 2026-09-15 @ mavis
                ## 关联: docs/changelogs/2026-09-15_todo-list-final-state-wf.md
                ## 根因 (9/15 18:30): 老 D23 handler 只联动 DdlSyncHistory, 没联动 audit, 导致
                ##       待办列表 (common/workflow.py:32) 过滤 audit.current_status=WAITING 时
                ##       还能命中终态 wf (D11 hotfix 联动也不全, 漏 audit)
                ## 修法: 终态联动 audit.current_status (workflow_reject/abort/exception),
                ##       workflow_finish 不动 (DBA 手动审+执行成功, audit 早就被 operate_pass 联动到 PASSED)
                if instance.status != 'workflow_finish':
                    from sql.models import WorkflowAudit
                    from common.utils.const import WorkflowStatus as _WFStatus
                    audit_status_map = {
                        'workflow_reject': _WFStatus.REJECTED,
                        'workflow_abort': _WFStatus.ABORTED,
                        'workflow_exception': _WFStatus.ABORTED,
                    }
                    instance_audits = WorkflowAudit.objects.filter(workflow_id=instance.id)
                    for ia in instance_audits:
                        ia.current_status = audit_status_map.get(instance.status, _WFStatus.ABORTED)
                        ia.next_audit = "-1"
                        ia.save()

                h.save()

                logger.info(
                    "ddl_sync.target_workflow_status_handler: 联动 history=%s target_wf=%s status=%s → sync_status=%s",
                    h.id, instance.id, instance.status, new_sync_status,
                )
            except Exception as e:
                # 单条 history 处理失败, 不影响其他 history
                logger.exception(
                    "ddl_sync.target_workflow_status_handler: 联动失败 history=%s err=%s",
                    h.id, e,
                )
    except Exception as e:
        # 9/1 W1-D3 §9.3 实战 1 兜底: 异常不能阻塞镜像工单状态变更主流程
        logger.exception(
            "ddl_sync.target_workflow_status_handler: 兜底异常 (不能阻塞主流程) target_wf=%s err=%s",
            getattr(instance, "id", "?"), e,
        )
