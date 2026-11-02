# -*- coding: utf-8 -*-
"""DBA-bug 53 回归测试: 数据导出工单「资源组 / 审批组」选错。

关联: docs/changelogs/2026-11-02_sql-export-audit-group-pick-fix.md

背景 (110 prod 实战):
    数据导出工单提交时, 后端在**两份拷贝**的逻辑里「按 group_id 升序取第一个
    配了数据导出审批流的资源组」。实例「ETC-本地查询」关联 4 个资源组, 其中 3 个
    都配了导出审批流 -> 永远选中 group_id 最小的「prod 业务部」-> 审批流走成
    「大数据组」(该组只有 1 个人) = **审批权限绕过风险**。

核心覆盖:
1. _export_group_match_score: 实例名切词匹配资源组名 (决定默认选中谁)
2. list_export_group_candidates: 只返回配了 SQL_EXPORT 审批流的组; 按 score 降序排
3. resolve_export_group:
   - 0 候选  -> 报错 (不再静默兜底)
   - 1 候选  -> 自动用
   - >1 候选 + 未指定 -> 报错 (★ 不再静默取 group_id 最小的)
   - >1 候选 + 指定合法 -> 用它
   - >1 候选 + 指定不在候选集合 -> 报错 (防越权: 不能塞进没配审批流的组)
4. ★ 回归断言: 老行为「按 group_id 升序取第一个」已彻底消失
5. API /sqlexportsubmit_groups/ 返回候选 + 权限校验
6. 模板回归: 不再有把 hidden group_id 重置成 0 的 trigger('change')
"""
import io
import os
import re

import pytest
from django.contrib.auth.models import Group as AuthGroup
from django.contrib.auth.models import Permission
from django.test import Client

from common.utils.const import WorkflowType
from sql import views
from sql.models import (
    Instance,
    InstanceTag,
    ResourceGroup,
    Users,
    WorkflowAuditSetting,
)
from sql.utils.sql_export import (
    ExportGroupError,
    _export_group_match_score,
    list_export_group_candidates,
    resolve_export_group,
)

pytestmark = pytest.mark.django_db

TPL_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "sql", "templates", "sqlexportsubmit_v0.html",
)


# ===========================================================================
# fixtures
# ===========================================================================
@pytest.fixture
def scene(db):
    """造一个「多候选」现场 (复刻 110 prod 实例「ETC-本地查询」)。

    资源组:
        prod 业务部            (group_id 小)  审批流 -> 大数据组
        prod core for etc 本地查询 (名字最像)  审批流 -> 研发组长->副总
        prod 无审流组          (没配 type=4)  -> 不该出现在候选里
    """
    # 权限组 (Archery 的 AuthGroup 就是 django.contrib.auth.models.Group)
    bigdata = AuthGroup.objects.create(name="b53 大数据组")
    leader = AuthGroup.objects.create(name="b53 研发组长")
    vice = AuthGroup.objects.create(name="b53 副总")

    inst = Instance.objects.create(
        instance_name="b53 ETC-本地查询",
        type="master", db_type="mysql", host="127.0.0.1",
        port=3306, user="root", password="",
    )
    tag = InstanceTag.objects.get_or_create(
        tag_code="can_read", defaults=dict(tag_name="可读", active=True),
    )[0]
    inst.instance_tag.add(tag)

    grp_biz = ResourceGroup.objects.create(group_name="b53 prod 业务部")
    grp_core = ResourceGroup.objects.create(group_name="b53 prod core for etc 本地查询")
    grp_none = ResourceGroup.objects.create(group_name="b53 prod 无审流组")
    inst.resource_group.add(grp_biz, grp_core, grp_none)

    WorkflowAuditSetting.objects.create(
        workflow_type=WorkflowType.SQL_EXPORT, group_id=grp_biz.group_id,
        group_name=grp_biz.group_name, audit_auth_groups=str(bigdata.id),
    )
    WorkflowAuditSetting.objects.create(
        workflow_type=WorkflowType.SQL_EXPORT, group_id=grp_core.group_id,
        group_name=grp_core.group_name,
        audit_auth_groups="%s,%s" % (leader.id, vice.id),
    )
    # grp_none 故意不配 type=4 -> 必须在候选外

    return dict(
        inst=inst, grp_biz=grp_biz, grp_core=grp_core, grp_none=grp_none,
        bigdata=bigdata, leader=leader, vice=vice,
    )


# ===========================================================================
# 1) 匹配打分 (纯函数)
# ===========================================================================
def test_match_score_prefers_name_closest_to_instance():
    """实例名「ETC-本地查询」跟「prod core for etc 本地查询」两个词都命中 -> 得分最高"""
    score_core = _export_group_match_score("ETC-本地查询", "prod core for etc 本地查询")
    score_biz = _export_group_match_score("ETC-本地查询", "prod 业务部")
    assert score_core == 2, "两个词都该命中, 实际 %s" % score_core
    assert score_biz == 0, "一个词都不该命中, 实际 %s" % score_biz
    assert score_core > score_biz


def test_match_score_is_case_insensitive():
    assert _export_group_match_score("ETC-本地查询", "PROD CORE FOR ETC 本地查询") == 2


def test_match_score_empty_inputs():
    assert _export_group_match_score("", "任意组") == 0
    assert _export_group_match_score("ABC", "") == 0
    assert _export_group_match_score(None, None) == 0


# ===========================================================================
# 2) 候选列表
# ===========================================================================
def test_candidates_only_include_groups_with_export_audit_flow(scene):
    """没配 type=4 的资源组必须被排除 (老逻辑会兜底取它, 然后提工单才报"未配置审流")"""
    cands = list_export_group_candidates(scene["inst"])
    ids = [c["group_id"] for c in cands]
    assert scene["grp_none"].group_id not in ids, "没配导出审批流的组不该进候选"
    assert set(ids) == {scene["grp_biz"].group_id, scene["grp_core"].group_id}


def test_candidates_sorted_by_score_desc(scene):
    """最像实例名的排第一 —— 老逻辑按 group_id 升序, 会选到「prod 业务部」"""
    cands = list_export_group_candidates(scene["inst"])
    assert cands[0]["group_id"] == scene["grp_core"].group_id, (
        "默认应选名字最匹配的组, 实际选了 group_id=%s (%s)"
        % (cands[0]["group_id"], cands[0]["group_name"])
    )
    scores = [c["score"] for c in cands]
    assert scores == sorted(scores, reverse=True), "候选必须按 score 降序"


def test_candidate_carries_readable_audit_flow(scene):
    """候选里要带可读的审批流程名 (业务方要能看懂会送给谁审)"""
    cands = list_export_group_candidates(scene["inst"])
    by_id = {c["group_id"]: c for c in cands}
    core = by_id[scene["grp_core"].group_id]
    assert core["audit_flow"] == "b53 研发组长->b53 副总", core["audit_flow"]
    biz = by_id[scene["grp_biz"].group_id]
    assert biz["audit_flow"] == "b53 大数据组", biz["audit_flow"]


def test_candidate_tolerates_deleted_auth_group(scene):
    """权限组被删了也不能炸 —— 展示成 id=N, 提交时再报错"""
    WorkflowAuditSetting.objects.filter(
        workflow_type=WorkflowType.SQL_EXPORT, group_id=scene["grp_biz"].group_id,
    ).update(audit_auth_groups="999999")
    cands = list_export_group_candidates(scene["inst"])
    by_id = {c["group_id"]: c for c in cands}
    assert "999999" in by_id[scene["grp_biz"].group_id]["audit_flow"]


# ===========================================================================
# 3) resolve_export_group
# ===========================================================================
def test_resolve_zero_candidates_raises(scene):
    """一个候选都没有 -> 必须明确报错, 不能静默兜底"""
    WorkflowAuditSetting.objects.filter(
        workflow_type=WorkflowType.SQL_EXPORT,
    ).delete()
    with pytest.raises(ExportGroupError) as exc:
        resolve_export_group(scene["inst"], None)
    assert "审批流" in str(exc.value)


def test_resolve_single_candidate_auto_uses_it(scene):
    """只有一个候选 -> 自动用, 忽略传入值"""
    WorkflowAuditSetting.objects.filter(
        workflow_type=WorkflowType.SQL_EXPORT, group_id=scene["grp_core"].group_id,
    ).delete()
    chosen, cands = resolve_export_group(scene["inst"], "999")
    assert len(cands) == 1
    assert chosen["group_id"] == scene["grp_biz"].group_id


def test_resolve_multiple_candidates_requires_explicit_choice(scene):
    """★ 多候选必须显式指定 —— 这是本次 bug 的核心回归点"""
    with pytest.raises(ExportGroupError) as exc:
        resolve_export_group(scene["inst"], None)
    msg = str(exc.value)
    assert "多个资源组" in msg
    # 报错信息里要把候选列出来, 让用户知道有哪些选项
    assert "b53 prod core for etc 本地查询" in msg
    assert "b53 prod 业务部" in msg


def test_resolve_blank_group_id_treated_as_unspecified(scene):
    """前端传空串 / '0' 等价于没指定"""
    for blank in ("", "0", None):
        with pytest.raises(ExportGroupError):
            resolve_export_group(scene["inst"], blank)


def test_resolve_multiple_candidates_with_valid_choice(scene):
    """显式指定合法候选 -> 用它"""
    chosen, cands = resolve_export_group(scene["inst"], scene["grp_biz"].group_id)
    assert chosen["group_id"] == scene["grp_biz"].group_id
    assert len(cands) == 2


def test_resolve_rejects_group_outside_candidates(scene):
    """★ 防越权: 不能把工单塞进「没配导出审批流」的组来绕过审批"""
    with pytest.raises(ExportGroupError) as exc:
        resolve_export_group(scene["inst"], scene["grp_none"].group_id)
    assert "不在本实例的可选范围内" in str(exc.value)


def test_resolve_rejects_non_numeric_group_id(scene):
    with pytest.raises(ExportGroupError):
        resolve_export_group(scene["inst"], "abc")


def test_resolve_accepts_string_group_id(scene):
    """前端表单传过来的是字符串"""
    chosen, _ = resolve_export_group(scene["inst"], str(scene["grp_core"].group_id))
    assert chosen["group_id"] == scene["grp_core"].group_id


# ===========================================================================
# 4) 老行为回归: 「按 group_id 升序取第一个」已消失
# ===========================================================================
def test_old_lowest_group_id_behaviour_is_gone(scene):
    """★ 老逻辑: for g in groups.order_by('group_id'): if 配了审流: break

    复刻现场: grp_biz.group_id < grp_core.group_id, 两个都配了审流。
    老逻辑必然选中 grp_biz (审批流 = 大数据组) —— 这就是 110 prod 送错组的现场。
    新逻辑必须要求显式指定。
    """
    assert scene["grp_biz"].group_id < scene["grp_core"].group_id, "现场前提不成立"
    with pytest.raises(ExportGroupError):
        resolve_export_group(scene["inst"], None)
    # 显式选「业务部」时, 审批流必须是「大数据组」(说明确实按人选的走, 不是自动挑)
    chosen, _ = resolve_export_group(scene["inst"], scene["grp_biz"].group_id)
    assert chosen["audit_flow"] == "b53 大数据组"


def test_no_stray_local_group_picking_logic_in_views():
    """sql/views.py 里不该再有「按 group_id 升序取第一个配了审流的组」的拷贝"""
    with io.open(
        os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "sql", "views.py",
        ),
        encoding="utf-8",
    ) as f:
        src = f.read()
    # 去掉整行注释再查, 免得注释里的说明文字造成误报
    code = "\n".join(
        ln for ln in src.splitlines() if not ln.strip().startswith("#")
    )
    # 老代码里的临时变量名, 两份拷贝都有 —— 全没了才算根治
    assert "selected_rg" not in code, "views.py 里还有旧的「选资源组」拷贝 (selected_rg)"
    assert "resolve_export_group(" in code, "views.py 该走公共函数 resolve_export_group()"


# ===========================================================================
# 5) API 端点 /sqlexportsubmit_groups/
# ===========================================================================
def _make_submitter(instance, resource_group):
    """造一个能提交导出工单、且对该实例有读权限的用户"""
    user = Users.objects.create_user(
        username="b53_submitter", password="b53_pwd", email="b53@test.local",
    )
    user.resource_group.add(resource_group)
    perm = Permission.objects.get(codename="sqlexport_submit")
    auth_g = AuthGroup.objects.create(name="b53 提交组")
    auth_g.permissions.add(perm)
    user.groups.add(auth_g)
    return user


def test_groups_api_returns_candidates(scene):
    grp = scene["grp_core"]
    user = _make_submitter(scene["inst"], grp)
    client = Client()
    client.force_login(user)

    resp = client.get("/sqlexportsubmit_groups/", {"instance_name": scene["inst"].instance_name})
    assert resp.status_code == 200, resp.status_code
    body = resp.json()
    assert body["status"] == 0, body
    ids = [c["group_id"] for c in body["data"]["candidates"]]
    assert scene["grp_core"].group_id in ids
    assert scene["grp_none"].group_id not in ids


def test_groups_api_rejects_instance_without_access(scene):
    """没有该实例读权限 -> 拒绝 (与提交端点同一套鉴权)"""
    other_rg = ResourceGroup.objects.create(group_name="b53 无关组")
    user = _make_submitter(scene["inst"], other_rg)
    client = Client()
    client.force_login(user)

    resp = client.get("/sqlexportsubmit_groups/", {"instance_name": scene["inst"].instance_name})
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == 1
    assert "未关联该实例" in body["msg"]


def test_groups_api_requires_permission(scene):
    """没有 sql.sqlexport_submit 权限 -> PermissionDenied

    ⚠️ 不用 client.get() 断言 403: 本项目 403 错误页渲染链 (errors/403.html →
    base.html → global_info 上下文处理器查 DB) 会在 TestCase 的 atomic 块里
    撞 needs_rollback, 最后变成 500 (项目既有行为, 非本次改动引入)。
    """
    from django.core.exceptions import PermissionDenied
    from django.test import RequestFactory

    user = Users.objects.create_user(
        username="b53_noperm", password="b53_pwd", email="b53np@test.local",
    )
    user.resource_group.add(scene["grp_core"])

    rf = RequestFactory()
    request = rf.get("/sqlexportsubmit_groups/",
                     {"instance_name": scene["inst"].instance_name})
    request.user = user
    with pytest.raises(PermissionDenied):
        views.sqlexportsubmit_groups(request)


def test_groups_api_missing_instance_name(scene):
    user = _make_submitter(scene["inst"], scene["grp_core"])
    client = Client()
    client.force_login(user)
    resp = client.get("/sqlexportsubmit_groups/", {})
    assert resp.json()["status"] == 1


# ===========================================================================
# 6) 模板回归
# ===========================================================================
def _strip_js_comments(src):
    """去掉 JS 行注释 (// ...), 但别把 http:// 这种当注释砍掉。

    ⚠️ 必须去注释再查: 模板里解释「老代码为什么会把 group_id 重置成 0」的注释里
    会出现 trigger('change') 字样 —— 不去注释的话「查残留」类断言必误报。
    """
    out = []
    for ln in src.splitlines():
        if ln.lstrip().startswith("//"):
            continue
        cut = None
        idx = 0
        while True:
            idx = ln.find("//", idx)
            if idx == -1:
                break
            if idx > 0 and ln[idx - 1] == ":":
                idx += 2          # http:// 之类, 跳过
                continue
            cut = idx
            break
        out.append(ln if cut is None else ln[:cut])
    return "\n".join(out)


def test_template_has_no_group_name_trigger_change():
    """★ 老 JS: $('#group_name').trigger('change') 会把 hidden group_id 重置成 0

    老后端忽略这个参数所以没暴露; 新后端要校验合法性, 留着就必挂。
    """
    with io.open(TPL_PATH, encoding="utf-8") as f:
        tpl = f.read()
    code = _strip_js_comments(tpl)
    assert "group_name').trigger('change')" not in code, (
        "模板里还有把 hidden group_id 重置成 0 的 trigger('change')"
    )
    assert "$('#group_name').on('change'" not in code
    # 更本质的一条: 不能再有代码从 #group_name 的 option 反推 group_id
    assert "$('#group_name').find('option:selected')" not in code


def test_template_has_candidate_picker_and_api_call():
    with io.open(TPL_PATH, encoding="utf-8") as f:
        tpl = f.read()
    assert 'id="export_group_picker"' in tpl
    assert "/sqlexportsubmit_groups/" in tpl
    assert "export_group_candidates|json_script" in tpl
    # 下拉必须带上审批流程文案, 业务方要能看懂会送给谁审
    assert "data-audit-flow" in tpl


def test_detail_template_shows_resource_group():
    """详情页要显示工单落在哪个资源组 (排查"审批组送错组"时先看这行)"""
    dtl = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "sql", "templates", "sqlexportworkflow_detail.html",
    )
    with io.open(dtl, encoding="utf-8") as f:
        html = f.read()
    assert re.search(r"<th>\s*资源组\s*</th>", html), "详情页缺「资源组」行"
    assert "export.group_name" in html


# ===========================================================================
# 7) Django 模板注释不泄漏 (老坑: {# #} 只支持单行)
# ===========================================================================
def test_template_has_no_multiline_django_comment():
    """Django 的 {# #} 注释**只支持单行**, 跨行会被当普通文本原样渲染到页面上。

    (DBA-bug 50 实战踩坑: 多行 {# #} 被当普通文本渲染出来)
    """
    with io.open(TPL_PATH, encoding="utf-8") as f:
        tpl = f.read()
    for i, ln in enumerate(tpl.splitlines(), 1):
        if "{#" in ln and "#}" not in ln:
            raise AssertionError(
                "第 %d 行有跨行的 {# 注释 (Django 只支持单行): %s" % (i, ln.strip())
            )


def test_template_django_blocks_are_balanced():
    """{% block %} / {% endblock %} / {% comment %} 成对, 别漏 endxxx"""
    with io.open(TPL_PATH, encoding="utf-8") as f:
        tpl = f.read()
    for tag in ("block", "comment", "if", "for"):
        opens = len(re.findall(r"\{%\s*" + tag + r"\b", tpl))
        closes = len(re.findall(r"\{%\s*end" + tag + r"\b", tpl))
        assert opens == closes, "模板里 {%% %s %%} / {%% end%s %%} 不成对 (%d vs %d)" % (
            tag, tag, opens, closes,
        )
