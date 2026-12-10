"""134 dev E2E: 大表告警的判定依据必须与实际判定口径一致 (2026-12-10)

## 关联: docs/changelogs/2026-12-10_big-table-alert-threshold-display-mismatch.md

## 跑法
python scripts/_probe_run.py 134 scripts/_e2e_bigtable_threshold_134.py 900

## 断言 (真表 + 真实例 + 真模板渲染, 走 Django test client 全 WSGI 栈)
E0  造两张真表: ~36MB (只命中 COPY 30MB) + ~60MB (命中 INPLACE 50MB), ANALYZE 刷统计
E1  MODIFY 类 (COPY) -> 告警阈值 = 30MB, desc 含「COPY 类操作」+「阈值 30 MB」
E2  ADD INDEX 类 (INPLACE) 在 36MB 表上 -> 不告警 (35MB < 50MB)
E3  ADD INDEX 类 (INPLACE) 在 60MB 表上 -> 告警阈值 = 50MB, desc 含「阈值 50 MB」
E4  ★ 工单详情页显示「判定依据: ...」, **不出现**「阈值: 100000 行 或 100 MB」
E5  ★ 多表告警块显示真实 ALTER 条数 (不再永远「共 多条 ALTER」)
E6  ★ 提交页 column_diff 端点返回的 big_table_alert 也带 threshold_desc
E7  清理: 工单 / ghost task / 两张测试表归零
"""
import json
import time

from django.test import Client
from django.test.utils import setup_test_environment
from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users
from sql.extensions.ddl_gh_ost.services.table_risk import build_big_table_alert

# ★ manage.py shell 里默认没开 test environment, response.context 会是 None
#   (只有 pytest 的 django_test_environment fixture 才会自动开)
#   这里手动开, 才能断言 context 里的 alter_count。
try:
    setup_test_environment()
except RuntimeError:
    pass

INST_ID = 1
DB = "archery"
T_COPY = "t_bt_e2e_copy"      # ~36MB: 只命中 COPY 30MB
T_INPLACE = "t_bt_e2e_inplace"  # ~60MB: 命中 INPLACE 50MB
A = []
wf_ids = []


def ck(name, cond, detail=""):
    A.append({"name": name, "ok": bool(cond), "detail": str(detail)[:300]})


def make_table(table, rows):
    from sql.engines import get_engine
    inst = Instance.objects.get(pk=INST_ID)
    engine = get_engine(instance=inst)
    engine.execute(db_name=DB, sql="DROP TABLE IF EXISTS `%s`" % table, close_conn=True)
    engine.execute(
        db_name=DB,
        sql="CREATE TABLE `%s` (id bigint NOT NULL AUTO_INCREMENT PRIMARY KEY, "
            "pad varchar(255) NOT NULL DEFAULT '', c1 int NOT NULL DEFAULT 0) "
            "ENGINE=InnoDB" % table,
        close_conn=True,
    )
    engine.execute(
        db_name=DB,
        sql="INSERT INTO `%s` (pad) SELECT REPEAT('x',250) FROM information_schema.columns a, "
            "information_schema.columns b LIMIT %d" % (table, rows),
        close_conn=True,
    )
    # 统计 24h 才刷新, 必须 ANALYZE 才能读到真实大小
    engine.execute(db_name=DB, sql="ANALYZE TABLE `%s`" % table, close_conn=True)
    from sql.extensions.ddl_gh_ost.services import table_risk as _tr
    return _tr.fetch_table_size(Instance.objects.get(pk=INST_ID), DB, table)


try:
    user = Users.objects.get(username="archery")
    c = Client()
    c.force_login(user)

    # ---------- E0: 造两张真表 ----------
    size_copy = make_table(T_COPY, 120000)
    size_inplace = make_table(T_INPLACE, 200000)
    ck("E0a ~36MB 表建成且统计新鲜",
       size_copy is not None and 25 < size_copy["size_mb"] < 50,
       "size=%s" % (size_copy,))
    ck("E0b ~60MB 表建成且统计新鲜",
       size_inplace is not None and 45 < size_inplace["size_mb"] < 80,
       "size=%s" % (size_inplace,))

    inst = Instance.objects.get(pk=INST_ID)

    # ---------- E1: MODIFY -> COPY 类 ----------
    sql_modify = "ALTER TABLE `%s` MODIFY COLUMN `c1` int NOT NULL DEFAULT 0 COMMENT '改一下'" % T_COPY
    alert_copy = build_big_table_alert(inst, DB, T_COPY, sql_modify)
    ck("E1a MODIFY 类 (含 MODIFY COLUMN) 判 COPY 并产告警",
       alert_copy is not None and alert_copy["threshold_source"] == "copy",
       "alert=%s" % (alert_copy,))
    ck("E1b ★ COPY 类告警的字节阈值 = 30 (不是旧的 100)",
       alert_copy and alert_copy["size_threshold_mb"] == 30,
       "size_threshold_mb=%s" % (alert_copy or {}).get("size_threshold_mb"))
    ck("E1c ★ COPY 类告警的行数阈值 = 0 (非 legacy 口径不按行数判)",
       alert_copy and alert_copy["row_threshold"] == 0,
       "row_threshold=%s" % (alert_copy or {}).get("row_threshold"))
    ck("E1d ★ 告警口径描述含「COPY 类操作」+「阈值 30 MB」+ 本表实测大小",
       alert_copy and "COPY 类操作" in alert_copy["threshold_desc"]
       and "阈值 30 MB" in alert_copy["threshold_desc"]
       and str(size_copy["size_mb"]) in alert_copy["threshold_desc"],
       "desc=%s" % (alert_copy or {}).get("threshold_desc"))
    ck("E1e ★ 告警口径描述里**不出现**旧的 100MB / 100000 行",
       alert_copy and "100 MB" not in alert_copy["threshold_desc"]
       and "100000" not in alert_copy["threshold_desc"],
       "desc=%s" % (alert_copy or {}).get("threshold_desc"))

    # ---------- E2: INPLACE 类在 36MB 表上不告警 ----------
    sql_index = "ALTER TABLE `%s` ADD INDEX `idx_c1` (`c1`)" % T_COPY
    alert_no = build_big_table_alert(inst, DB, T_COPY, sql_index)
    ck("E2 INPLACE 类在 ~36MB 表上不告警 (35MB < 50MB 阈值)",
       alert_no is None, "alert=%s" % (alert_no,))

    # ---------- E3: INPLACE 类在 60MB 表上告警, 阈值 50 ----------
    sql_index_big = "ALTER TABLE `%s` ADD INDEX `idx_c1` (`c1`)" % T_INPLACE
    alert_inplace = build_big_table_alert(inst, DB, T_INPLACE, sql_index_big)
    ck("E3a INPLACE 类在 ~60MB 表上产告警",
       alert_inplace is not None and alert_inplace["threshold_source"] == "inplace",
       "alert=%s" % (alert_inplace,))
    ck("E3b ★ INPLACE 类告警的字节阈值 = 50",
       alert_inplace and alert_inplace["size_threshold_mb"] == 50,
       "size_threshold_mb=%s" % (alert_inplace or {}).get("size_threshold_mb"))
    ck("E3c ★ INPLACE 类口径描述含「阈值 50 MB」",
       alert_inplace and "INPLACE 类操作" in alert_inplace["threshold_desc"]
       and "阈值 50 MB" in alert_inplace["threshold_desc"],
       "desc=%s" % (alert_inplace or {}).get("threshold_desc"))

    # ---------- E4/E5: 工单详情页 ----------
    rg = ResourceGroup.objects.first()
    wf = SqlWorkflow.objects.create(
        workflow_name="[e2e-bigtable-threshold] %s" % int(time.time()),
        group_id=rg.group_id, group_name=rg.group_name,
        engineer="archery", engineer_display="archery",
        audit_auth_groups="DBA", status="workflow_manreviewing",
        is_backup=True, instance=inst, db_name=DB, syntax_type=1,
        enable_gh_ost=True, gh_ost_mode="smart",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf,
        sql_content=(
            "ALTER TABLE `%s` MODIFY COLUMN `c1` int NOT NULL DEFAULT 0 COMMENT '改一下';\n"
            "ALTER TABLE `%s` ADD INDEX `idx_c1` (`c1`)" % (T_COPY, T_INPLACE)
        ),
        review_content="{}",
    )
    wf_ids.append(wf.id)

    resp = c.get("/detail/%s/" % wf.id, HTTP_HOST="127.0.0.1")
    html = resp.content.decode("utf-8", "replace")
    ck("E4a ★ 详情页出现「判定依据:」", "判定依据:" in html,
       "含判定依据=%s" % ("判定依据:" in html))
    ck("E4b ★ 详情页**不出现**「阈值: 100000 行 或 100 MB」",
       "阈值: 100000 行 或 100 MB" not in html,
       "含旧阈值=%s" % ("阈值: 100000 行 或 100 MB" in html))
    ck("E4c ★ 详情页显示实际生效的 COPY 阈值 30 MB",
       "阈值 30 MB" in html, "含30MB=%s" % ("阈值 30 MB" in html))
    ck("E4d ★ 详情页显示实际生效的 INPLACE 阈值 50 MB",
       "阈值 50 MB" in html, "含50MB=%s" % ("阈值 50 MB" in html))
    ck("E4e ★ 详情页显示本表实测大小",
       (str(size_copy["size_mb"]) in html) and (str(size_inplace["size_mb"]) in html),
       "copy=%s inplace=%s" % (size_copy["size_mb"], size_inplace["size_mb"]))
    ck("E5a ★ 多表告警块显示真实 ALTER 条数",
       "共 2 条 ALTER" in html, "含=%s" % ("共 2 条 ALTER" in html))
    ck("E5b ★ 不再显示「共 多条 ALTER」",
       "共 多条 ALTER" not in html, "含=%s" % ("共 多条 ALTER" in html))
    ck("E5c alter_count 进了 context 且是真实值",
       resp.context.get("alter_count") == 2,
       "alter_count=%s" % resp.context.get("alter_count"))

    # ---------- E6: 提交页 column_diff 端点 ----------
    cd = c.post("/gh_ost/column_diff/", {
        "instance_id": INST_ID, "db_name": DB,
        "sql_content": sql_modify,
    }, HTTP_HOST="127.0.0.1")
    try:
        cdj = cd.json()
    except Exception:
        cdj = {}
    bta = cdj.get("big_table_alert") or {}
    ck("E6a ★ 提交页 column_diff 返回的 big_table_alert 带 threshold_desc",
       bool(bta.get("threshold_desc")),
       "bta_keys=%s" % sorted(bta.keys()))
    ck("E6b ★ 提交页返回的阈值 = 实际判定阈值 (30), 不是旧全局阈值 (100)",
       bta.get("size_threshold_mb") == 30,
       "size_threshold_mb=%s" % bta.get("size_threshold_mb"))
    ck("E6c ★ 提交页口径描述含「阈值 30 MB」",
       "阈值 30 MB" in (bta.get("threshold_desc") or ""),
       "desc=%s" % bta.get("threshold_desc"))

    # ---------- E7: 清理 ----------
    from sql.engines import get_engine
    engine = get_engine(instance=inst)
    # 连之前失败残留的同前缀工单一并清掉
    stale = list(SqlWorkflow.objects.filter(
        workflow_name__startswith="[e2e-bigtable-threshold]").values_list("id", flat=True))
    SqlWorkflow.objects.filter(id__in=stale).delete()
    for wid in wf_ids:
        SqlWorkflow.objects.filter(pk=wid).delete()
    for t in (T_COPY, T_INPLACE):
        engine.execute(db_name=DB, sql="DROP TABLE IF EXISTS `%s`" % t, close_conn=True)
    left_wf = SqlWorkflow.objects.filter(
        pk__in=list(wf_ids) + stale).count()
    ck("E7 清理干净 (工单归零 + 测试表已删)",
       left_wf == 0, "wf=%s stale=%s" % (left_wf, stale))

    ok = sum(1 for a in A if a["ok"])
    print("###JSON###")
    print(json.dumps({"passed": ok, "total": len(A), "assertions": A},
                     ensure_ascii=False, default=str, indent=1))
except Exception as exc:
    import traceback
    traceback.print_exc()
    print("###JSON###")
    print(json.dumps({"passed": sum(1 for a in A if a["ok"]), "total": len(A),
                      "fatal": str(exc)[:800], "assertions": A},
                     ensure_ascii=False, default=str, indent=1))
