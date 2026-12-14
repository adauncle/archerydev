# -*- coding: utf-8 -*-
"""134 dev E2E —— Doris 跨库同步: MODIFY COLUMN 只同步 comment (注释没变就过滤)

真连 134 dev 自带 Doris 4.0.8 (实例 id=13, 172.20.2.134:9030) + 134 dev MySQL 8.0.22
(实例 id=1) —— 不做 dry-run。

★ 判定基准 = **源库当前 (改动前) 的注释** -> E2E 必须有**真实的源表**:
   源工单在镜像工单生成时尚未执行, 源库还是旧注释 => 源库当前值 = 改动前值。

验证项:
  E0  准备: 删残留 + 建源表 (MySQL) + 建 Doris 表
  E1  翻译层: 注释**没变** (源库当前 == 工单声明) -> 该子句被整段过滤 (sql 空)
  E2  翻译层: 注释**变了** -> 只同步注释 (带 Doris 目标列现值类型, 绝不带 NOT NULL)
  E3  ★ 真在 Doris 上执行 E2 生成的语句 -> 必须成功, 且 DESC 确认 comment 真的落地
  E4  ★ 真在 Doris 上执行「ADD COLUMN + 只改注释」合并成的一条 ALTER -> 两个都生效
  E5  ★ 端到端 (走 _sync_doris_pair): 整条只有 MODIFY 且注释没变 -> **不产生镜像工单**
  E6  ★ 端到端: 整条只有 MODIFY 且注释变了 -> 产生镜像工单, SQL 只含 MODIFY, 且能在 Doris 跑通
  E7  清理: 源表/Doris 表/工单/审计/库对/白名单/组全部删净, 复查残留 0

A/B 对照: 把 134 dev 的 sync_trigger.py 换回改动前版本跑**同一套**脚本,
E2/E3/E4/E6 必须 FAIL (注释变更被整段丢弃) —— 这就是「改动前复现」。

用法:
    python scripts/_probe_run.py 134 scripts/_e2e_doris_modify_comment_134.py 900
"""
import inspect
import time

from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users
from sql.extensions.ddl_sync.models import (
    DdlSyncHistory, DdlSyncPair, DdlSyncTable,
)
from sql.extensions.ddl_sync.services import sync_trigger as st

# ============================================================ 生产真实形态
REAL_COMMENT = "结算状态：0待结算/不可提现 1已结算/可提现 -1不可提现/不结算 2提现中 3已提现"
NEW_COMMENT = REAL_COMMENT + " 4新增结算方式"
MODIFY_SAME = (
    "MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0 COMMENT '%s'" % REAL_COMMENT
)
MODIFY_CHANGED = (
    "MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0 COMMENT '%s'" % NEW_COMMENT
)

DORIS_DB = "ods"
DORIS_TBL = "ods_accard_t1_df"
SRC_DB = "archery"
SRC_TBL = "e2e_modify_comment_t1"

results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok), str(detail)[:600]))
    print("### %s %s :: %s" % ("PASS" if ok else "FAIL", name, str(detail)[:300]))
    return bool(ok)


def run(eng, sql, db=None):
    try:
        r = eng.query(db_name=db, sql=sql)
    except Exception as exc:
        return False, str(exc)[:500], []
    err = getattr(r, "error", None)
    if err:
        return False, str(err)[:500], []
    raw = getattr(r, "rows", r)
    return True, "", [[str(x) for x in row] for row in (raw or [])]


doris_inst = Instance.objects.filter(db_type="doris").first()
mysql_inst = Instance.objects.filter(id=1).first()
doris_eng = Instance.objects  # 占位, 下面用 get_engine
from sql.engines import get_engine  # noqa: E402

doris_eng = get_engine(instance=doris_inst)
print("### DORIS: id=%s %s %s:%s" % (
    doris_inst.id, doris_inst.instance_name, doris_inst.host, doris_inst.port))
print("### MYSQL: id=%s %s %s:%s db=%s" % (
    mysql_inst.id, mysql_inst.instance_name, mysql_inst.host, mysql_inst.port, SRC_DB))

# 代码版本探测: 新版有 source_comment_fetcher, 旧版没有
_sig = inspect.signature(st._convert_doris_add_column).parameters
_has_meta = "meta_fetcher" in _sig
_has_src = "source_comment_fetcher" in _sig
print("### 代码版本: %s" % (
    "新版(带源库判据)" if _has_src else
    ("中间版(仅 Doris 判据)" if _has_meta else "旧版(A/B 对照)")))


def convert(coldef, target_table=DORIS_TBL):
    """兼容新旧三版的转换入口"""
    if not _has_meta:
        return st._convert_doris_add_column(coldef, target_table)
    kwargs = {"meta_fetcher": st._make_doris_column_meta_fetcher(_PAIR)}
    if _has_src:
        kwargs["source_comment_fetcher"] = st._make_source_column_comment_fetcher(_PAIR)
        kwargs["source_table"] = SRC_TBL
    return st._convert_doris_add_column(coldef, target_table, **kwargs)


# ============================================================ 源库直连 (建源表/查注释)
import pymysql  # noqa: E402

_su, _sp = mysql_inst.get_username_password()


def src_conn(db=None):
    return pymysql.connect(
        host=mysql_inst.host, port=mysql_inst.port, user=_su, password=_sp,
        database=db, connect_timeout=5, autocommit=True, charset="utf8mb4",
    )


def src_query(sql, args=None):
    conn = src_conn(SRC_DB)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return list(cur.fetchall())
    finally:
        conn.close()


def src_exec(sql):
    conn = src_conn(SRC_DB)
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
    finally:
        conn.close()


def src_column_comment(table, column):
    rows = src_query(
        "SELECT COLUMN_COMMENT FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s AND COLUMN_NAME=%s",
        (SRC_DB, table, column))
    return rows[0][0] if rows else None


# ============================================================ E0 准备
print("\n=== E0 准备 ===")
# 1. 清源表
src_exec("DROP TABLE IF EXISTS `%s`" % SRC_TBL)
src_exec(
    "CREATE TABLE `%s` ("
    "`id` bigint NOT NULL, "
    "`settle_status` tinyint NULL COMMENT '%s', "
    "`c1` int NULL) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"
    % (SRC_TBL, REAL_COMMENT)
)
check("E0.1 源表已建 (MySQL, settle_status 注释=改动前值)",
      src_column_comment(SRC_TBL, "settle_status") == REAL_COMMENT,
      src_column_comment(SRC_TBL, "settle_status"))

# 2. 清 Doris 临时表
ok, err, _ = run(doris_eng, "DROP TABLE IF EXISTS `%s`.`%s`" % (DORIS_DB, DORIS_TBL))
check("E0.2 删旧 Doris 临时表", ok, err)
ok, err, _ = run(
    doris_eng,
    "CREATE TABLE `%s`.`%s` ("
    "`id` bigint NOT NULL, "
    "`settle_status` tinyint NULL COMMENT '%s', "
    "`settle_config_id` int NULL) "
    "ENGINE=OLAP UNIQUE KEY(`id`) "
    "DISTRIBUTED BY HASH(`id`) BUCKETS 3 "
    "PROPERTIES('replication_num'='1')" % (DORIS_DB, DORIS_TBL, REAL_COMMENT),
    DORIS_DB,
)
check("E0.3 建 Doris 临时表 (注释同源库)", ok, err)

# 3. 清上一轮残留工单/库对/组
_USER = Users.objects.filter(is_active=True).first() or Users.objects.first()
_stale = list(SqlWorkflow.objects.filter(workflow_name__startswith="[E2E]").values_list("id", flat=True))
_stale += list(SqlWorkflow.objects.filter(workflow_name__startswith="[镜像] [E2E]").values_list("id", flat=True))
if _stale:
    SqlWorkflowContent.objects.filter(workflow_id__in=_stale).delete()
    DdlSyncHistory.objects.filter(source_workflow_id__in=_stale).delete()
    DdlSyncHistory.objects.filter(target_workflow_id__in=_stale).delete()
    SqlWorkflow.objects.filter(id__in=_stale).delete()
    print("###   清理上一轮残留工单: %s" % _stale)
for _p in DdlSyncPair.objects.filter(name__startswith="[E2E]"):
    DdlSyncTable.objects.filter(pair=_p).delete()
    DdlSyncHistory.objects.filter(pair=_p).delete()
    _p.delete()
ResourceGroup.objects.filter(group_name__startswith="[E2E]").delete()

_GROUP, _ = ResourceGroup.objects.get_or_create(
    group_name="[E2E] doris modify comment",
    defaults={"is_deleted": False},
)
_PAIR = DdlSyncPair.objects.create(
    name="[E2E] doris modify comment",
    source_instance=mysql_inst,
    source_db=SRC_DB,
    target_instance=doris_inst,
    target_db=DORIS_DB,
    target_group=_GROUP,
    target_table_prefix="accard",
    target_table_suffixes="df",
    enabled=True,
    created_by=_USER,
)
DdlSyncTable.objects.create(
    pair=_PAIR, table_name=SRC_TBL, sync_type="whitelist",
    target_table_name=DORIS_TBL,
)
print("###   临时库对: pair=%s 白名单表=%s 源库=%s" % (_PAIR.id, SRC_TBL, SRC_DB))


def doris_comment():
    _, _, rows = run(
        doris_eng,
        "SELECT COLUMN_COMMENT FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA='%s' AND TABLE_NAME='%s' AND COLUMN_NAME='settle_status'"
        % (DORIS_DB, DORIS_TBL), DORIS_DB)
    return rows[0][0] if rows else None


def wait_doris_comment(want, tries=30):
    """等 Doris schema change 落地 (异步)"""
    for _ in range(tries):
        if doris_comment() == want:
            return True
        time.sleep(2)
    return doris_comment() == want


def reset_doris_comment():
    """把 Doris 注释改回「改动前」值, 模拟「上次同步还没落地新注释」。"""
    run(doris_eng,
        "ALTER TABLE `%s`.`%s` MODIFY COLUMN `settle_status` tinyint COMMENT '%s'"
        % (DORIS_DB, DORIS_TBL, REAL_COMMENT), DORIS_DB)
    return wait_doris_comment(REAL_COMMENT)


# ============================================================ E1 注释没变 -> 整段过滤
print("\n=== E1 翻译层: 注释没变 (源库当前 == 工单声明) ===")
conv_same = convert(MODIFY_SAME)
check("E1.1 注释没变 -> 生成空 SQL (不产生 Doris 变更)",
      conv_same["sql"] == "", conv_same["sql"])
check("E1.2 有审计原因 (COMMENT 未变更)",
      "COMMENT 未变更" in (conv_same.get("note") or ""), conv_same.get("note"))

# ============================================================ E2 注释变了 -> 只同步注释
print("\n=== E2 翻译层: 注释变了 ===")
conv_new = convert(MODIFY_CHANGED)
new_sql = conv_new["sql"]
print("###   生成: %s" % new_sql)
check("E2.1 生成了 ALTER", new_sql.startswith("ALTER TABLE"), new_sql)
check("E2.2 只含 MODIFY (没有 ADD COLUMN)",
      "ADD COLUMN" not in new_sql, new_sql)
check("E2.3 带 Doris 目标列现值类型 tinyint",
      "MODIFY COLUMN `settle_status` tinyint" in new_sql, new_sql)
check("E2.4 带新注释", NEW_COMMENT in new_sql, new_sql)
check("E2.5 绝不出现 NOT NULL", "NOT NULL" not in new_sql, new_sql)
check("E2.6 说明里写了只同步 COMMENT",
      "只同步 COMMENT" in (conv_new.get("note") or ""), conv_new.get("note"))

# ============================================================ E3 真在 Doris 上执行
print("\n=== E3 ★ 真在 Doris 上执行 (注释变了) ===")
ok, err, _ = run(doris_eng, new_sql, DORIS_DB)
check("E3.1 Doris 接受生成的语句", ok, err)
check("E3.2 comment 真的落地了 (DESC 确认)", wait_doris_comment(NEW_COMMENT),
      doris_comment())

# ============================================================ E4 混合 ALTER 真执行
print("\n=== E4 ★ 混合 ALTER 真执行 (ADD COLUMN + 只改注释) ===")
check("E4.0 先把 Doris 注释复位 (模拟上次同步后的状态)", reset_doris_comment(),
      doris_comment())
# 注: coldef 是「ADD COLUMN 之后」的文本 —— 首段是裸列定义, 后续段才带 ADD COLUMN 前缀
mixed = "`new_col` INT NULL COMMENT '新增列', " + MODIFY_CHANGED
conv_mixed = convert(mixed)
mixed_sql = conv_mixed["sql"]
print("###   生成: %s" % mixed_sql)
check("E4.1 合并成一条 ALTER (只触发一次 schema change)",
      mixed_sql.count("ALTER TABLE") == 1, mixed_sql)
check("E4.2 ADD COLUMN 与 MODIFY 都在",
      "ADD COLUMN `new_col`" in mixed_sql and "MODIFY COLUMN `settle_status`" in mixed_sql,
      mixed_sql)
ok, err, _ = run(doris_eng, mixed_sql, DORIS_DB)
check("E4.3 Doris 接受混合 ALTER", ok, err)
for _ in range(30):
    _, _, rows = run(
        doris_eng,
        "SELECT COLUMN_NAME, COLUMN_COMMENT FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA='%s' AND TABLE_NAME='%s' ORDER BY ORDINAL_POSITION"
        % (DORIS_DB, DORIS_TBL), DORIS_DB)
    names = [r[0] for r in rows] if rows else []
    if "new_col" in names and any(r[1] == NEW_COMMENT for r in rows):
        break
    time.sleep(2)
check("E4.4 新列落地", "new_col" in names, names)
check("E4.5 注释也落地 (同一句 ALTER 里两个都生效)",
      any(r[1] == NEW_COMMENT for r in rows), rows)

# ============================================================ E5/E6 端到端: 镜像工单
print("\n=== E5/E6 ★ 端到端 (_sync_doris_pair) ===")


def make_source_wf(sql, tag):
    wf = SqlWorkflow.objects.create(
        workflow_name="[E2E] %s" % tag,
        group_id=_GROUP.group_id,
        group_name=_GROUP.group_name,
        engineer=_USER.username if _USER else "archery",
        audit_auth_groups="",
        status="workflow_review_pass",
        syntax_type=1,
        is_backup=False,
        instance=mysql_inst,
        db_name=SRC_DB,
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content=sql, review_content="[]", execute_result="",
    )
    return wf


def run_pair(sql, tag):
    wf = make_source_wf(sql, tag)
    st._sync_doris_pair(wf, _PAIR, st._extract_doris_statements(sql))
    mirrors = list(SqlWorkflow.objects.filter(
        workflow_name="[镜像] [E2E] %s" % tag).order_by("-id"))
    return wf, mirrors


# E5: 整条只有 MODIFY 且注释没变 -> 不产生镜像工单
wf5, mirrors5 = run_pair("ALTER TABLE `%s` %s;" % (SRC_TBL, MODIFY_SAME), "same")
check("E5.1 注释没变 -> 不产生镜像工单", len(mirrors5) == 0,
      [m.id for m in mirrors5])
hist5 = list(DdlSyncHistory.objects.filter(source_workflow=wf5))
check("E5.2 留了 skipped 审计", any(h.sync_status == "skipped" for h in hist5),
      [(h.sync_status, (h.error_message or "")[:80]) for h in hist5])
check("E5.3 审计原因写明 COMMENT 未变更",
      any("COMMENT 未变更" in (h.error_message or "") for h in hist5),
      [(h.sync_status, (h.error_message or "")[:120]) for h in hist5])

# E6: 整条只有 MODIFY 且注释变了 -> 产生镜像工单, SQL 只含 MODIFY
#     先把 Doris 注释复位 —— 目标侧还没同步过新注释
reset_doris_comment()
wf6, mirrors6 = run_pair("ALTER TABLE `%s` %s;" % (SRC_TBL, MODIFY_CHANGED), "changed")
check("E6.1 注释变了 -> 产生镜像工单", len(mirrors6) == 1, [m.id for m in mirrors6])
if mirrors6:
    content = SqlWorkflowContent.objects.filter(workflow=mirrors6[0]).first()
    mirror_sql = content.sql_content if content else ""
    print("###   镜像工单 SQL: %s" % mirror_sql)
    check("E6.2 镜像 SQL 只含 MODIFY",
          "MODIFY COLUMN `settle_status`" in mirror_sql
          and "ADD COLUMN" not in mirror_sql, mirror_sql)
    check("E6.3 镜像 SQL 不含 NOT NULL", "NOT NULL" not in mirror_sql, mirror_sql)
    check("E6.4 镜像 SQL 带新注释", NEW_COMMENT in mirror_sql, mirror_sql)
    # 真把镜像工单的 SQL 发给 Doris (端到端闭环)
    ok, err, _ = run(doris_eng, mirror_sql, DORIS_DB)
    check("E6.5 镜像工单的 SQL 真在 Doris 上执行成功", ok, err)
    check("E6.6 Doris 侧注释真的落地了", wait_doris_comment(NEW_COMMENT),
          doris_comment())
    hist6 = list(DdlSyncHistory.objects.filter(source_workflow=wf6))
    check("E6.7 写了一条 syncing 审计",
          any(h.sync_status == "syncing" for h in hist6),
          [(h.sync_status, (h.transformed_ddl_text or "")[:80]) for h in hist6])

# ============================================================ E7 清理
print("\n=== E7 清理 ===")
# 0. 先删表 (Doris 临时表 + 源表) —— 放最前, 后面任何一步失败都不影响「不残留表」
try:
    run(doris_eng, "DROP TABLE IF EXISTS `%s`.`%s`" % (DORIS_DB, DORIS_TBL), DORIS_DB)
except Exception as exc:
    print("###   删 Doris 临时表异常: %s" % exc)
try:
    src_exec("DROP TABLE IF EXISTS `%s`" % SRC_TBL)
except Exception as exc:
    print("###   删源表异常: %s" % exc)
# 1. 工单与审计
try:
    mirror_ids = [m.id for m in list(SqlWorkflow.objects.filter(
        workflow_name__startswith="[镜像] [E2E]")) +
        list(SqlWorkflow.objects.filter(workflow_name__startswith="[E2E]"))]
    src_ids = list(SqlWorkflow.objects.filter(workflow_name__startswith="[E2E]").values_list("id", flat=True))
    all_ids = list(set(mirror_ids) | set(src_ids))
    SqlWorkflowContent.objects.filter(workflow_id__in=all_ids).delete()
    DdlSyncHistory.objects.filter(source_workflow_id__in=all_ids).delete()
    DdlSyncHistory.objects.filter(target_workflow_id__in=all_ids).delete()
    SqlWorkflow.objects.filter(id__in=all_ids).delete()
    print("###   删除工单: %s" % all_ids)
except Exception as exc:
    print("###   删工单异常: %s" % exc)
# 2. 库对 / 白名单 / 组
try:
    DdlSyncTable.objects.filter(pair=_PAIR).delete()
    DdlSyncPair.objects.filter(id=_PAIR.id).delete()
except Exception as exc:
    print("###   删库对异常: %s" % exc)
try:
    # ⚠ ResourceGroup 的主键是 group_id, 不是 id (2026-12-14 E2E 踩坑)
    ResourceGroup.objects.filter(group_id=_GROUP.group_id).delete()
except Exception as exc:
    print("###   删资源组异常: %s" % exc)

left_wf = SqlWorkflow.objects.filter(workflow_name__startswith="[E2E]").count()
left_pair = DdlSyncPair.objects.filter(name__startswith="[E2E]").count()
left_tbl = DdlSyncTable.objects.filter(pair__isnull=False).filter(
    target_table_name=DORIS_TBL).count()
_, _, left_doris = run(
    doris_eng,
    "SELECT COUNT(*) FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA='%s' AND TABLE_NAME='%s'" % (DORIS_DB, DORIS_TBL), DORIS_DB)
check("E7.1 无残留工单", left_wf == 0, left_wf)
check("E7.2 无残留库对", left_pair == 0, left_pair)
check("E7.3 无残留白名单", left_tbl == 0, left_tbl)
check("E7.4 Doris 临时表已删", left_doris and left_doris[0][0] == "0", left_doris)
check("E7.5 源表已删",
      not src_query(
          "SELECT TABLE_NAME FROM information_schema.TABLES "
          "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s", (SRC_DB, SRC_TBL)),
      "still there")

# ============================================================ 汇总
print("\n" + "=" * 72)
n_pass = sum(1 for _, ok, _ in results if ok)
n_fail = sum(1 for _, ok, _ in results if not ok)
print("### E2E 结果: %d PASS / %d FAIL" % (n_pass, n_fail))
for name, ok, detail in results:
    if not ok:
        print("###   FAIL: %s :: %s" % (name, detail))
print("=" * 72)
if n_fail:
    raise SystemExit(1)
print("### E2E_RESULT: PASS")
