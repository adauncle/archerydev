"""E2E: INSTANT 形态门修复后的真实工单链路真跑 (134 dev)

## 关联: docs/changelogs/2026-11-30_ddl-instant-shape-gate-multicolumn.md

## 目标: 用**真实链路**证明「大表 + 多列末尾 ADD COLUMN」不再进 gh-ost 队列,
##       回到「立即执行」按钮路径, 且原生执行确实是 INSTANT 秒级。

## 断言清单
A1  测试表 > 50MB (真实触发 INPLACE 阈值, 不能靠改阈值作弊)
A2  A/B 对照: 老逻辑 (裸逗号判多子句) 判非纯 -> 降级 inplace -> 大表走 gh-ost
A3  A/B 对照: 新逻辑判 INSTANT 形态
A4  新逻辑 evaluate_ddl_risk: use_ghost=False / threshold_source=instant
A5  真实工单链路 (_enable_ghost_for_workflow): **0 个 DdlGhostTask**
    -> 这就是工单页「立即执行」按钮重新出现的前提 (has_active_ghost_task=False)
A6  工单链路: small_alters 含该表, route_reason=instant
A7  真执行 (build_instant_alter_sql + engine.execute): 成功
A8  真执行耗时 < 5s (证明确实走 INSTANT, 不是 INPLACE 重写)
A9  DESC 回读: 4 个新列都在 (数据无损)
A10 单列 decimal(15,2) 在同一大表上也走原生 INSTANT (老代码会走 gh-ost)
A11 单列 decimal 真执行 + DESC 回读 sg_e 存在
A12 AFTER 仍走 gh-ost (防呆没被修坏)
A13 AFTER 工单链路确实创建了 1 个 DdlGhostTask (A5 的反向对照)
A14 分区表 (门 3 不过) 不判 INSTANT -> 保守降级
A15 清理: 测试表已删 / 测试工单已删
"""
import json
import re
import time

from sql.models import Instance, SqlWorkflow, SqlWorkflowContent, ResourceGroup
from sql.extensions.ddl_gh_ost.models import DdlGhostTask
from sql.extensions.ddl_gh_ost.services import table_risk
from sql.extensions.ddl_gh_ost.services.table_risk import evaluate_ddl_risk
from sql.extensions.ddl_gh_ost.services.instant_add_column import (
    build_instant_alter_sql,
    check_alter_shape,
)
from sql.extensions.ddl_gh_ost.views import _enable_ghost_for_workflow
from sql.engines import get_engine

INST_ID = 1
DB = "archery"
TABLE = "t_shape_gate_e2e"
PART_TABLE = "t_shape_gate_part"
A = []
created_wf_ids = []


def ck(name, cond, detail=""):
    A.append({"name": name, "ok": bool(cond), "detail": str(detail)[:300]})
    return bool(cond)


# ---- 2026-10-21 老逻辑 (裸逗号判多子句), 用于 A/B 对照 ----
_OLD_MULTI_CLAUSE_RE = re.compile(r",")
_OLD_HEAD_RE = re.compile(
    r"^\s*alter\s+table\s+(?:(?P<schema>`?\w+`?)\s*\.\s*)?`?(?P<table>\w+)`?\s+"
    r"(?P<body>.*)$", re.IGNORECASE | re.DOTALL,
)


def old_shape(alter_sql):
    """老逻辑: 裸逗号 => 判「非纯 ADD COLUMN」-> 降级 inplace。"""
    m = _OLD_HEAD_RE.match(alter_sql.strip().rstrip(";").strip())
    if not m:
        return False
    body = m.group("body") or ""
    return not _OLD_MULTI_CLAUSE_RE.search(body)


SQL_MULTI = (
    "ALTER TABLE t_shape_gate_e2e\n"
    "    ADD sg_a int          NULL DEFAULT NULL COMMENT '下游类型（1：自有司机 2：外调司机）',\n"
    "    ADD sg_b bigint       NULL DEFAULT NULL COMMENT '下游id',\n"
    "    ADD sg_c varchar(100) NULL DEFAULT NULL COMMENT '下游名称',\n"
    "    ADD sg_d decimal(15, 2) NULL DEFAULT NULL COMMENT '金额'"
)
SQL_DEC = (
    "ALTER TABLE t_shape_gate_e2e ADD sg_e decimal(15, 2) NULL DEFAULT NULL "
    "COMMENT '单列带逗号'"
)
SQL_AFTER = (
    "ALTER TABLE t_shape_gate_e2e ADD sg_f int NULL DEFAULT NULL AFTER id"
)
SQL_PART = (
    "ALTER TABLE t_shape_gate_part ADD sg_p int NULL DEFAULT NULL COMMENT '分区表加列'"
)


def make_wf(sql_text, suffix):
    rg = ResourceGroup.objects.first()
    inst = Instance.objects.get(pk=INST_ID)
    wf = SqlWorkflow.objects.create(
        workflow_name="[e2e-shape-gate-%s] %s" % (suffix, int(time.time())),
        group_id=rg.group_id, group_name=rg.group_name,
        engineer="archery", engineer_display="archery",
        audit_auth_groups="DBA", status="workflow_review_pass",
        is_backup=True, instance=inst, db_name=DB, syntax_type=1,
        enable_gh_ost=True, gh_ost_mode="smart",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content=sql_text, review_content="{}",
    )
    created_wf_ids.append(wf.id)
    return wf


def main():
    inst = Instance.objects.get(pk=INST_ID)
    engine = get_engine(instance=inst)

    # ---------- 0. 清理上一轮残留 ----------
    engine.execute(db_name=DB, sql="DROP TABLE IF EXISTS `%s`" % TABLE, close_conn=True)
    engine.execute(db_name=DB, sql="DROP TABLE IF EXISTS `%s`" % PART_TABLE, close_conn=True)

    # ---------- 1. 造 >50MB 的表 (真实阈值, 不改配置) ----------
    engine.execute(
        db_name=DB,
        sql="CREATE TABLE `%s` (id bigint NOT NULL AUTO_INCREMENT PRIMARY KEY, "
            "pad varchar(255) NOT NULL DEFAULT '') ENGINE=InnoDB" % TABLE,
        close_conn=True,
    )
    engine.execute(
        db_name=DB,
        sql="INSERT INTO `%s` (pad) SELECT REPEAT('x',250) FROM "
            "information_schema.columns a, information_schema.columns b LIMIT 250000" % TABLE,
        close_conn=True,
    )

    # ---- 1a. 统计陈旧时刻 (MySQL 8.0 的 DATA_LENGTH 24h 才刷新) ----
    stale = table_risk.fetch_table_size(inst, DB, TABLE)
    ck("A16 统计陈旧时被识别 (不把 16KB 当真值)",
       stale is None, "fetch_table_size=%s" % (stale,))
    d_stale = evaluate_ddl_risk(inst, DB, TABLE, SQL_MULTI)
    ck("A17 统计陈旧 -> 保守走 gh-ost (不误判成小表走原生)",
       d_stale["use_ghost"] is True and d_stale["degraded"] is True,
       "reason=%s degraded=%s" % (d_stale["reason"], d_stale["degraded"]))

    # ---- 1b. ANALYZE 刷新统计, 拿到真实大小 ----
    engine.execute(db_name=DB, sql="ANALYZE TABLE `%s`" % TABLE, close_conn=True)
    fresh = table_risk.fetch_table_size(inst, DB, TABLE)
    size_mb = fresh["size_mb"] if fresh else 0.0
    rows = fresh["rows"] if fresh else 0
    ck("A1 测试表 > 50MB (真实 INPLACE 阈值)", size_mb > 50,
       "rows=%d size=%.1fMB" % (rows, size_mb))

    # ---------- 2. 分区表 (门 3 不过 用) ----------
    engine.execute(
        db_name=DB,
        sql="CREATE TABLE `%s` (id bigint NOT NULL, sg_p int NULL) "
            "ENGINE=InnoDB PARTITION BY RANGE (id) "
            "(PARTITION p0 VALUES LESS THAN (100), PARTITION p1 VALUES LESS THAN MAXVALUE)" % PART_TABLE,
        close_conn=True,
    )

    # ---------- 3. A/B 对照: 新旧逻辑对同一条 SQL ----------
    ck("A2 老逻辑(裸逗号)判非纯 -> 会降级 inplace",
       old_shape(SQL_MULTI) is False, "old_shape=%s" % old_shape(SQL_MULTI))
    ok_shape, shape_msg, shape_ev = check_alter_shape(SQL_MULTI)
    ck("A3 新逻辑判 INSTANT 形态 (列数=%s)" % shape_ev.get("column_count"),
       ok_shape is True, shape_msg)

    # ---------- 4. 新逻辑风险评估 ----------
    d = evaluate_ddl_risk(inst, DB, TABLE, SQL_MULTI)
    ck("A4 大表多列 -> use_ghost=False / threshold_source=instant",
       d["use_ghost"] is False and d["threshold_source"] == "instant",
       "reason=%s risk=%s gate=%s" % (d["reason"], d["risk_level"], d.get("table_gate")))

    # ---------- 5. 真实工单链路 ----------
    wf = make_wf(SQL_MULTI, "multi")
    res = _enable_ghost_for_workflow(wf, created_by="e2e-shape-gate")
    ntask = DdlGhostTask.objects.filter(workflow=wf).count()
    ck("A5 工单链路 0 个 DdlGhostTask (立即执行按钮可回来)",
       ntask == 0, "tasks=%d ok=%s summary=%s" % (ntask, res.get("ok"), res.get("summary")))
    small = res.get("small_alters") or []
    ck("A6 small_alters 含该表且 route_reason=instant",
       len(small) == 1 and small[0].get("route_reason") == "instant",
       json.dumps(small, ensure_ascii=False)[:200])

    # ---------- 6. 真执行 (模拟 native 路径) ----------
    sql_exec = build_instant_alter_sql(SQL_MULTI)
    ck("A6b 执行 SQL 已追加 ALGORITHM=INSTANT",
       sql_exec.rstrip().endswith("ALGORITHM=INSTANT"), sql_exec[-80:])
    t0 = time.time()
    res_exec = engine.execute(db_name=DB, sql=sql_exec, close_conn=True)
    dt = time.time() - t0
    err = getattr(res_exec, "error", None)
    ck("A7 真执行成功", not err, "error=%s" % err)
    ck("A8 耗时 < 5s (证明走 INSTANT 秒级)", dt < 5.0, "%.3fs" % dt)

    # ---------- 7. DESC 回读 ----------
    r = engine.query(db_name=DB, sql="DESC `%s`" % TABLE)
    cols = [row[0] for row in r.rows]
    ck("A9 DESC 回读 4 个新列都在",
       all(c in cols for c in ["sg_a", "sg_b", "sg_c", "sg_d"]), str(cols))

    # ---------- 8. 单列 decimal(15,2) ----------
    d2 = evaluate_ddl_risk(inst, DB, TABLE, SQL_DEC)
    ck("A10 单列 decimal(15,2) 也走原生 INSTANT",
       d2["use_ghost"] is False and d2["threshold_source"] == "instant", d2["reason"])
    res2 = engine.execute(db_name=DB, sql=build_instant_alter_sql(SQL_DEC), close_conn=True)
    r = engine.query(db_name=DB, sql="DESC `%s`" % TABLE)
    ck("A11 单列 decimal 真执行 + DESC 回读 sg_e 存在",
       not getattr(res2, "error", None) and "sg_e" in [row[0] for row in r.rows],
       "error=%s" % getattr(res2, "error", None))

    # ---------- 9. AFTER 仍走 gh-ost (防呆) ----------
    d3 = evaluate_ddl_risk(inst, DB, TABLE, SQL_AFTER)
    ck("A12 AFTER 仍走 gh-ost (防呆没被修坏)", d3["use_ghost"] is True, d3["reason"])
    wf2 = make_wf(SQL_AFTER, "after")
    res4 = _enable_ghost_for_workflow(wf2, created_by="e2e-shape-gate")
    ntask2 = DdlGhostTask.objects.filter(workflow=wf2).count()
    ck("A13 AFTER 工单链路确实建了 1 个 DdlGhostTask",
       ntask2 == 1, "tasks=%d" % ntask2)
    # 取消掉这个排队 task, 不真跑 gh-ost (AFTER 在大表上是 INPLACE 重写, 不在演练里真做)
    DdlGhostTask.objects.filter(workflow=wf2).update(status="cancelled")

    # ---------- 10. 门 3: 分区表不能 INSTANT ----------
    d4 = evaluate_ddl_risk(inst, DB, PART_TABLE, SQL_PART)
    ck("A14 分区表 (门 3 不过) 不判 INSTANT -> 保守降级",
       d4.get("threshold_source") != "instant"
       and (d4.get("table_gate") or {}).get("passed") is False,
       "reason=%s gate=%s" % (d4["reason"], d4.get("table_gate")))

    # ---------- 11. 清理 ----------
    engine.execute(db_name=DB, sql="DROP TABLE IF EXISTS `%s`" % TABLE, close_conn=True)
    engine.execute(db_name=DB, sql="DROP TABLE IF EXISTS `%s`" % PART_TABLE, close_conn=True)
    for wid in created_wf_ids:
        SqlWorkflow.objects.filter(pk=wid).delete()
    left_tbl = engine.query(
        db_name=DB,
        sql="SELECT COUNT(*) FROM information_schema.TABLES WHERE TABLE_SCHEMA='%s' "
            "AND TABLE_NAME IN ('%s','%s')" % (DB, TABLE, PART_TABLE),
    )
    left_wf = SqlWorkflow.objects.filter(pk__in=created_wf_ids).count()
    left_task = DdlGhostTask.objects.filter(workflow_id__in=created_wf_ids).count()
    ck("A15 清理干净 (表/工单/task 归零)",
       int(left_tbl.rows[0][0]) == 0 and left_wf == 0 and left_task == 0,
       "tables=%s wf=%s task=%s" % (left_tbl.rows[0][0], left_wf, left_task))

    ok = sum(1 for a in A if a["ok"])
    print("###JSON###")
    print(json.dumps({"passed": ok, "total": len(A), "assertions": A},
                     ensure_ascii=False, default=str, indent=1))


try:
    main()
except Exception as exc:
    import traceback
    traceback.print_exc()
    print("###JSON###")
    print(json.dumps({"passed": sum(1 for a in A if a["ok"]), "total": len(A),
                      "fatal": str(exc)[:500], "assertions": A},
                     ensure_ascii=False, default=str, indent=1))
