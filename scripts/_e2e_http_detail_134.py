"""HTTP 层验证: 修复后工单详情页「立即执行」按钮是否回来 (134 dev)

## 关联: docs/changelogs/2026-11-30_ddl-instant-shape-gate-multicolumn.md

走 Django test client (完整 WSGI 栈: middleware + view + template),
请求真实 /detail/<id>/ 页面, 断言按钮显隐。

## 断言
H1 大表 + 多列末尾 ADD COLUMN -> 详情页**出现**「立即执行」按钮 (btnExecuteOnly)
H2 同上 -> 详情页**不出现** gh-ost 面板 (没有进 gh-ost 队列)
H3 大表 + AFTER -> 详情页**不出现**「立即执行」(有 active ghost task, 防呆)
H4 大表 + AFTER -> 详情页**出现** gh-ost 面板 (走了 gh-ost 路线)
H5 清理: 测试工单 / ghost task 归零
"""
import json
import time

from django.test import Client
from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users
from sql.extensions.ddl_gh_ost.models import DdlGhostTask

INST_ID = 1
DB = "archery"
TABLE = "t_shape_gate_e2e"
A = []
wf_ids = []


def ck(name, cond, detail=""):
    A.append({"name": name, "ok": bool(cond), "detail": str(detail)[:300]})


SQL_MULTI = (
    "ALTER TABLE t_shape_gate_e2e\n"
    "    ADD sg_a int          NULL DEFAULT NULL COMMENT '下游类型',\n"
    "    ADD sg_b bigint       NULL DEFAULT NULL COMMENT '下游id',\n"
    "    ADD sg_c varchar(100) NULL DEFAULT NULL COMMENT '下游名称',\n"
    "    ADD sg_d decimal(15, 2) NULL DEFAULT NULL COMMENT '金额'"
)
SQL_AFTER = "ALTER TABLE t_shape_gate_e2e ADD sg_f int NULL DEFAULT NULL AFTER id"


def make_wf(sql_text, suffix):
    rg = ResourceGroup.objects.first()
    inst = Instance.objects.get(pk=INST_ID)
    wf = SqlWorkflow.objects.create(
        workflow_name="[e2e-http-%s] %s" % (suffix, int(time.time())),
        group_id=rg.group_id, group_name=rg.group_name,
        engineer="archery", engineer_display="archery",
        audit_auth_groups="DBA", status="workflow_review_pass",
        is_backup=True, instance=inst, db_name=DB, syntax_type=1,
        enable_gh_ost=True, gh_ost_mode="smart",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content=sql_text, review_content="{}",
    )
    wf_ids.append(wf.id)
    return wf


try:
    user = Users.objects.get(username="archery")
    c = Client()
    c.force_login(user)

    # ---------- 前置: 造一张 >50MB 且统计新鲜的表 (否则预检失败建 precheck_failed task) ----------
    from sql.engines import get_engine
    inst = Instance.objects.get(pk=INST_ID)
    engine = get_engine(instance=inst)
    engine.execute(db_name=DB, sql="DROP TABLE IF EXISTS `%s`" % TABLE, close_conn=True)
    engine.execute(
        db_name=DB,
        sql="CREATE TABLE `%s` (id bigint NOT NULL AUTO_INCREMENT PRIMARY KEY, "
            "pad varchar(255) NOT NULL DEFAULT '') ENGINE=InnoDB" % TABLE,
        close_conn=True,
    )
    engine.execute(
        db_name=DB,
        sql="INSERT INTO `%s` (pad) SELECT REPEAT('x',250) FROM information_schema.columns a, "
            "information_schema.columns b LIMIT 250000" % TABLE,
        close_conn=True,
    )
    engine.execute(db_name=DB, sql="ANALYZE TABLE `%s`" % TABLE, close_conn=True)
    from sql.extensions.ddl_gh_ost.services import table_risk as _tr
    size = _tr.fetch_table_size(inst, DB, TABLE)
    ck("H0 前置: 测试表 > 50MB 且统计新鲜",
       size is not None and size["size_mb"] > 50, "size=%s" % (size,))

    # ---------- 工单 1: 多列末尾 ADD COLUMN ----------
    wf1 = make_wf(SQL_MULTI, "multi")
    resp = c.get("/detail/%s/" % wf1.id, HTTP_HOST="127.0.0.1")
    html = resp.content.decode("utf-8", "replace")
    # 断言用**按钮元素本身** (value="立即执行"), 不用 id 字符串 ——
    # 模板里的 JS 也有 $("#btnExecuteOnly") 引用, 用 id 会假阳性
    ck("H1 多列工单详情页出现「立即执行」按钮",
       resp.status_code == 200 and 'value="立即执行"' in html,
       "status=%s len=%d 含按钮=%s" % (resp.status_code, len(html),
                                      'value="立即执行"' in html))
    ck("H2 多列工单详情页不出现 gh-ost 面板",
       'id="gh-ost-panel"' not in html,
       "含 gh-ost-panel=%s" % ('id="gh-ost-panel"' in html))
    ck("H2b 多列工单没有建 ghost task",
       DdlGhostTask.objects.filter(workflow=wf1).count() == 0,
       "tasks=%d" % DdlGhostTask.objects.filter(workflow=wf1).count())

    # ---------- 工单 2: AFTER (防呆对照) ----------
    wf2 = make_wf(SQL_AFTER, "after")
    resp2 = c.get("/detail/%s/" % wf2.id, HTTP_HOST="127.0.0.1")
    html2 = resp2.content.decode("utf-8", "replace")
    ck("H3 AFTER 工单详情页无「立即执行」按钮",
       resp2.status_code == 200 and 'value="立即执行"' not in html2,
       "status=%s 含按钮=%s" % (resp2.status_code, 'value="立即执行"' in html2))
    ck("H4 AFTER 工单详情页有 gh-ost 面板",
       'id="gh-ost-panel"' in html2,
       "含面板=%s" % ('id="gh-ost-panel"' in html2))

    # ---------- 清理 ----------
    for wid in wf_ids:
        SqlWorkflow.objects.filter(pk=wid).delete()
    engine.execute(db_name=DB, sql="DROP TABLE IF EXISTS `%s`" % TABLE, close_conn=True)
    left_wf = SqlWorkflow.objects.filter(pk__in=wf_ids).count()
    left_task = DdlGhostTask.objects.filter(workflow_id__in=wf_ids).count()
    ck("H5 清理干净 (工单/task/表归零)", left_wf == 0 and left_task == 0,
       "wf=%s task=%s" % (left_wf, left_task))

    ok = sum(1 for a in A if a["ok"])
    print("###JSON###")
    print(json.dumps({"passed": ok, "total": len(A), "assertions": A},
                     ensure_ascii=False, default=str, indent=1))
except Exception as exc:
    import traceback
    traceback.print_exc()
    print("###JSON###")
    print(json.dumps({"passed": sum(1 for a in A if a["ok"]), "total": len(A),
                      "fatal": str(exc)[:500], "assertions": A},
                     ensure_ascii=False, default=str, indent=1))
