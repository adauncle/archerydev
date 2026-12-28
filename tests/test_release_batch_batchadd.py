# -*- coding: utf-8 -*-
"""上线批次 Phase 5 —— 工单列表页勾选批量加入工单。

## CUSTOM-MODIFIED: 2026-12-28 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-28_workflow-exec-order-phase5.md

覆盖：

* 服务层 ``add_members_batch``：按工单号升序追加、部分成功并逐条记原因、批次已中止拒绝；
* 视图层 ``add_members``：权限、空参数、无权查看的工单跳过；
* 视图层 ``create_with_items``：权限、批次名必填、一个事务（失败批次也不留下）；
* ``_parse_ids`` 的分隔符解析；
* 工单列表页：有 ``change_releasebatch`` ⇒ 出现批量加入控件；无 ⇒ 不出现。
"""

import json

import pytest
from django.contrib.auth.models import Permission

from sql.extensions.release_batch.models import ReleaseBatch, ReleaseBatchItem, ReleaseBatchLog
from sql.extensions.release_batch.services import reorder as reorder_service
from sql.models import Instance, ResourceGroup, SqlWorkflow, SqlWorkflowContent, Users

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _rb_env(settings):
    """单测环境：打开功能总开关 + 挂上 release_batch 路由（理由见 urls_for_tests.py）。"""
    settings.CUSTOM_RELEASE_BATCH_ENABLED = True
    settings.ROOT_URLCONF = "sql.extensions.release_batch.urls_for_tests"


@pytest.fixture
def env():
    inst = Instance.objects.create(
        instance_name="rb_p5_mysql", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    grp = ResourceGroup.objects.create(group_name="rb_p5_grp")
    su = Users.objects.create(username="rb_p5_su", display="超管", is_superuser=True)
    other = Users.objects.create(username="rb_p5_other", display="别人")
    return dict(inst=inst, grp=grp, su=su, other=other)


def _grant(user, codename):
    """授一个业务权限码（用 get_or_create：--reuse-db 时不会重跑 post_migrate）。"""
    from django.contrib.contenttypes.models import ContentType

    ct, _ = ContentType.objects.get_or_create(app_label="sql", model="permission")
    perm, _ = Permission.objects.get_or_create(
        codename=codename, content_type=ct, defaults={"name": codename}
    )
    user.user_permissions.add(perm)
    return Users.objects.get(pk=user.pk)


def _mk_wf(env, name, engineer=None, status="workflow_review_pass"):
    who = engineer or env["su"].username
    wf = SqlWorkflow.objects.create(
        workflow_name=name,
        group_id=env["grp"].group_id, group_name=env["grp"].group_name,
        engineer=who, engineer_display="rb",
        audit_auth_groups="", status=status,
        syntax_type=2, is_backup=0,
        instance=env["inst"], db_name="rb_p5_db",
    )
    SqlWorkflowContent.objects.create(
        workflow=wf, sql_content="select 1;", review_content="[]"
    )
    return wf


def _mk_batch(env, name="rb_p5 批次", created_by=None, **kw):
    base = dict(
        name=name,
        group_id=env["grp"].group_id,
        created_by=created_by or env["su"].username,
        created_by_display="创建人",
    )
    base.update(kw)
    return ReleaseBatch.objects.create(**base)


# ==============================================================================
# 服务层：add_members_batch
# ==============================================================================


def test_add_members_batch_appends_in_workflow_id_order(env):
    """★ 顺序 = 工单号升序（不是"用户勾选的先后"），seq 连续追加到队尾。"""
    batch = _mk_batch(env)
    wf_a = _mk_wf(env, "A")
    wf_b = _mk_wf(env, "B")
    wf_c = _mk_wf(env, "C")

    # 故意乱序传入
    result = reorder_service.add_members_batch(
        batch.id, [wf_c.id, wf_a.id, wf_b.id], "rb", "rb"
    )

    assert [a["workflow_id"] for a in result["added"]] == sorted(
        [wf_a.id, wf_b.id, wf_c.id]
    )
    assert [a["seq"] for a in result["added"]] == [1, 2, 3]
    assert batch.items.count() == 3


def test_add_members_batch_appends_after_existing_members(env):
    """已有成员 ⇒ 新成员接在队尾，seq 不与已有成员撞。"""
    batch = _mk_batch(env)
    old = _mk_wf(env, "老成员")
    ReleaseBatchItem.objects.create(batch=batch, workflow=old, seq=1)
    new = _mk_wf(env, "新成员")

    result = reorder_service.add_members_batch(batch.id, [new.id], "rb", "rb")

    assert result["added"][0]["seq"] == 2
    assert batch.items.count() == 2


def test_add_members_batch_partial_success(env):
    """★ 部分成功：不合格的跳过并记原因，其余照常加入（不是全批回滚）。"""
    batch = _mk_batch(env)
    good = _mk_wf(env, "好的")
    finished = _mk_wf(env, "已执行完", status="workflow_finish")
    other_batch = _mk_batch(env, name="别的批次")
    taken = _mk_wf(env, "已属于别的批次")
    ReleaseBatchItem.objects.create(batch=other_batch, workflow=taken, seq=1)

    result = reorder_service.add_members_batch(
        batch.id, [good.id, finished.id, taken.id, 999999], "rb", "rb"
    )

    assert [a["workflow_id"] for a in result["added"]] == [good.id]
    skipped = {s["workflow_id"]: s["reason"] for s in result["skipped"]}
    assert finished.id in skipped
    assert "状态是" in skipped[finished.id]
    assert taken.id in skipped
    assert "已属于上线批次" in skipped[taken.id]
    assert 999999 in skipped
    # 批次里只有合格的那个
    assert batch.items.count() == 1


def test_add_members_batch_rejects_aborted_batch(env):
    """批次已中止 ⇒ 抛业务错误，不加任何成员。"""
    batch = _mk_batch(env, is_aborted=True)
    wf = _mk_wf(env, "工单")

    with pytest.raises(reorder_service.BatchOperationError):
        reorder_service.add_members_batch(batch.id, [wf.id], "rb", "rb")

    assert batch.items.count() == 0


def test_add_members_batch_dedupes_ids(env):
    """重复传同一个 id ⇒ 只加一次。"""
    batch = _mk_batch(env)
    wf = _mk_wf(env, "工单")

    result = reorder_service.add_members_batch(
        batch.id, [wf.id, wf.id, str(wf.id)], "rb", "rb"
    )

    assert len(result["added"]) == 1
    assert batch.items.count() == 1


def test_add_members_batch_writes_one_log_per_item(env):
    """每个加入的工单一条 add_item 留痕。"""
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "一")
    wf2 = _mk_wf(env, "二")

    reorder_service.add_members_batch(batch.id, [wf1.id, wf2.id], "rb", "rb")

    logs = ReleaseBatchLog.objects.filter(batch=batch, operation_type="add_item")
    assert logs.count() == 2
    assert all(log.operator == "rb" for log in logs)


# ==============================================================================
# 视图层：add_members
# ==============================================================================


def test_add_members_view_ok(client, env):
    """批量加入已有批次 ⇒ JSON 回 added / skipped / batch_url。"""
    user = _grant(env["su"], "change_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env)
    wf1 = _mk_wf(env, "一")
    wf2 = _mk_wf(env, "二")

    resp = client.post(
        "/release_batch/%s/member/add_batch/" % batch.id,
        {"workflow_ids": "%s,%s" % (wf2.id, wf1.id)},
    )

    assert resp.status_code == 200
    data = json.loads(resp.content.decode())
    assert data["ok"] is True
    assert [a["workflow_id"] for a in data["added"]] == sorted([wf1.id, wf2.id])
    assert data["skipped"] == []
    assert "/release_batch/detail/%s/" % batch.id in data["batch_url"]
    assert batch.items.count() == 2


def test_add_members_view_empty_ids_returns_400(client, env):
    """没勾选任何工单 ⇒ 400，不落库。"""
    user = _grant(env["su"], "change_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env)

    resp = client.post(
        "/release_batch/%s/member/add_batch/" % batch.id, {"workflow_ids": ""}
    )

    assert resp.status_code == 400
    assert json.loads(resp.content.decode())["ok"] is False
    assert batch.items.count() == 0


def test_add_members_view_requires_permission(rf, env):
    """无 change_releasebatch ⇒ PermissionDenied（绕开 403 渲染链，理由见 views 测试）。"""
    from django.core.exceptions import PermissionDenied

    from sql.extensions.release_batch import views as rb_views

    request = rf.post("/release_batch/1/member/add_batch/", {"workflow_ids": "1"})
    request.user = env["other"]
    with pytest.raises(PermissionDenied):
        rb_views.add_members(request, 1)


def test_add_members_view_skips_workflow_without_view_permission(client, env):
    """★ 无权查看的工单 ⇒ 跳过并记原因，不影响其它工单加入。"""
    user = _grant(env["other"], "change_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env, created_by=env["other"].username)
    mine = _mk_wf(env, "我自己的", engineer=env["other"].username)
    theirs = _mk_wf(env, "别人的", engineer=env["su"].username)

    resp = client.post(
        "/release_batch/%s/member/add_batch/" % batch.id,
        {"workflow_ids": "%s,%s" % (mine.id, theirs.id)},
    )

    assert resp.status_code == 200
    data = json.loads(resp.content.decode())
    assert [a["workflow_id"] for a in data["added"]] == [mine.id]
    skipped = {s["workflow_id"]: s["reason"] for s in data["skipped"]}
    assert theirs.id in skipped
    assert "无权查看" in skipped[theirs.id]
    assert batch.items.count() == 1


# ==============================================================================
# 视图层：create_with_items
# ==============================================================================


def test_create_with_items_view_ok(client, env):
    """新建批次并加入 ⇒ 批次 + 成员 + 留痕，一次到位。"""
    user = _grant(env["su"], "add_releasebatch")
    user = _grant(user, "change_releasebatch")
    client.force_login(user)
    wf = _mk_wf(env, "工单")

    resp = client.post(
        "/release_batch/create_with_items/",
        {
            "name": "会员中心 v2 上线",
            "policy": "permissive",
            "group_id": env["grp"].group_id,
            "demand_url": "http://demand/9",
            "remark": "备注",
            "workflow_ids": str(wf.id),
        },
    )

    assert resp.status_code == 200
    data = json.loads(resp.content.decode())
    assert data["ok"] is True
    batch = ReleaseBatch.objects.get(name="会员中心 v2 上线")
    assert batch.id == data["batch_id"]
    assert batch.policy == "permissive"
    assert batch.group_id == env["grp"].group_id
    assert batch.items.count() == 1
    assert ReleaseBatchLog.objects.filter(batch=batch, operation_type="create").count() == 1


def test_create_with_items_view_requires_name(client, env):
    """批次名为空 ⇒ 400，批次不落库。"""
    user = _grant(env["su"], "add_releasebatch")
    user = _grant(user, "change_releasebatch")
    client.force_login(user)

    resp = client.post(
        "/release_batch/create_with_items/", {"name": "  ", "workflow_ids": "1"}
    )

    assert resp.status_code == 400
    assert not ReleaseBatch.objects.exists()


def test_create_with_items_view_requires_permission(rf, env):
    """无 add_releasebatch ⇒ PermissionDenied；只给 add 不给 change ⇒ 同样拒绝。"""
    from django.core.exceptions import PermissionDenied

    from sql.extensions.release_batch import views as rb_views

    request = rf.post("/release_batch/create_with_items/", {"name": "偷偷建批次"})
    request.user = env["other"]
    with pytest.raises(PermissionDenied):
        rb_views.create_with_items(request)

    only_add = _grant(env["other"], "add_releasebatch")
    request = rf.post("/release_batch/create_with_items/", {"name": "只给 add"})
    request.user = only_add
    with pytest.raises(PermissionDenied):
        rb_views.create_with_items(request)

    assert not ReleaseBatch.objects.filter(name="偷偷建批次").exists()


def test_create_with_items_rolls_back_batch_on_failure(client, env, monkeypatch):
    """★ 一个事务：加入失败 ⇒ 批次也不留下。"""

    def boom(*args, **kwargs):
        raise reorder_service.BatchOperationError("故意失败")

    monkeypatch.setattr(reorder_service, "add_members_batch", boom)

    user = _grant(env["su"], "add_releasebatch")
    user = _grant(user, "change_releasebatch")
    client.force_login(user)

    resp = client.post(
        "/release_batch/create_with_items/", {"name": "回滚批次", "workflow_ids": "1"}
    )

    assert resp.status_code == 400
    assert not ReleaseBatch.objects.filter(name="回滚批次").exists()


# ==============================================================================
# 参数解析
# ==============================================================================


def test_parse_ids_accepts_common_separators():
    """id 列表支持逗号 / 空格 / 换行，也支持重复参数；非数字丢弃。"""
    from sql.extensions.release_batch import views as rb_views

    assert rb_views._parse_ids("1,2,3") == [1, 2, 3]
    assert rb_views._parse_ids("1 2 3") == [1, 2, 3]
    assert rb_views._parse_ids("1\n2,3") == [1, 2, 3]
    assert rb_views._parse_ids(["1,2", "3"]) == [1, 2, 3]
    assert rb_views._parse_ids("1,abc,2") == [1, 2]
    assert rb_views._parse_ids("") == []
    assert rb_views._parse_ids(None) == []


# ==============================================================================
# 工单列表页
# ==============================================================================


def test_list_page_shows_batch_add_controls(client, env):
    """有 change_releasebatch ⇒ 出现勾选列、目标批次下拉与三个按钮。"""
    user = _grant(env["su"], "change_releasebatch")
    client.force_login(user)

    resp = client.get("/sqlworkflow/", HTTP_HOST="127.0.0.1")
    body = resp.content.decode()

    assert resp.status_code == 200
    assert "field: 'rb_pick'" in body
    assert 'id="rb-target-batch"' in body
    assert 'id="rb-add-batch"' in body
    assert 'id="rb-create-with-items"' in body
    assert 'id="rb-clear-picked"' in body
    assert 'id="rb-picked-panel"' in body
    assert "rbRestorePicks" in body


def test_list_page_hides_batch_add_controls_without_permission(client, env):
    """★ 无 change_releasebatch ⇒ 批量加入控件整个不出现（连 JS 都不渲染）。"""
    user = _grant(env["other"], "view_releasebatch")
    client.force_login(user)

    resp = client.get("/sqlworkflow/", HTTP_HOST="127.0.0.1")
    body = resp.content.decode()

    assert resp.status_code == 200
    assert "field: 'rb_pick'" not in body
    assert 'id="rb-add-batch"' not in body
    assert "rbRestorePicks" not in body


def test_list_page_no_batch_ui_when_feature_disabled(client, env, settings):
    """★ 总开关关 ⇒ 没有勾选列、没有批量加入控件（零侵入）。"""
    settings.CUSTOM_RELEASE_BATCH_ENABLED = False
    user = _grant(env["su"], "change_releasebatch")
    client.force_login(user)

    resp = client.get("/sqlworkflow/", HTTP_HOST="127.0.0.1")
    body = resp.content.decode()

    assert resp.status_code == 200
    assert "field: 'rb_pick'" not in body
    assert 'id="rb-add-batch"' not in body


# ==============================================================================
# 回归：内联 <script> 里不能出现 HTML 注释
# ==============================================================================


def _multiline_html_comments_in_scripts(body):
    """找出内联 ``<script>`` 里**跨行**的 HTML 注释。

    JS 里 ``<!--`` 是行级注释（只管到行尾）⇒ 注释在同一行内闭合才无害；
    跨行时，注释的**中间那些行**会被当成 JS 代码解析。
    """
    import re

    bad = []
    for m in re.finditer(r"<script[^>]*>(.*?)</script>", body, re.S):
        for c in re.finditer(r"<!--(.*?)(?:-->|$)", m.group(1), re.S):
            if "\n" in c.group(0):
                bad.append(c.group(0).replace("\n", " ")[:120])
    return bad


def _strip_js_noise(src):
    """把 JS 源码里的字符串 / 注释替换成等长空格（保留换行），好做括号扫描。"""
    out = []
    i, n = 0, len(src)
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if ch in "'\"":
            quote = ch
            out.append(" ")
            i += 1
            while i < n:
                if src[i] == "\\":
                    out.append(" ")
                    i += 1
                    if i < n:
                        out.append(" ")
                        i += 1
                    continue
                if src[i] == quote:
                    i += 1
                    break
                out.append("\n" if src[i] == "\n" else " ")
                i += 1
            continue
        if ch == "/" and nxt == "/":
            while i < n and src[i] != "\n":
                out.append(" ")
                i += 1
            continue
        if ch == "/" and nxt == "*":
            while i < n and not (src[i] == "*" and i + 1 < n and src[i + 1] == "/"):
                out.append("\n" if src[i] == "\n" else " ")
                i += 1
            out.append("  ")
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _columns_array_is_wellformed(src):
    """``columns: [ ... ]`` 数组的每个顶层元素都必须是完整的 ``{ ... }``。

    返回 (是否合法, 出错位置附近的文本)。

    两种坏形态都能抓到：

    1. **少了对象的闭合**：``field: 'x'`` 后面直接跟 ``, {`` ⇒ 上一层的 ``}`` 丢了；
    2. **元素悬空**：``},`` 后面直接跟 ``title: '...'`` ⇒ 下一个对象连 ``{`` 都没有。
    """
    import re

    clean = _strip_js_noise(src)
    m = re.search(r"columns\s*:\s*\[", clean)
    if not m:
        return True, ""   # 页面上没有 columns 数组 ⇒ 无从判起

    n = len(clean)
    i = m.end()
    depth = 0
    state = "expect"      # expect：等下一个元素的 '{'；in：元素内部；after：元素刚闭合
    while i < n:
        ch = clean[i]
        if ch.isspace():
            i += 1
            continue
        if state == "expect":
            if ch == "]":
                return True, ""
            if ch != "{":
                return False, clean[max(0, i - 80):i + 80]
            state = "in"
            depth = 0
            i += 1
            continue
        if state == "in":
            if depth == 0:
                if ch == ",":
                    # 元素内部顶层的 ',' 后面必须是属性名，不能是 '{'
                    # （是 '{' ⇒ 上一层的 '}' 丢了）
                    state = "expect_key"
                    i += 1
                    continue
                if ch == "}":
                    state = "after"
                    i += 1
                    continue
                if ch in "[{(":
                    depth = 1      # 属性值本身是个对象 / 数组
                    i += 1
                    continue
                i += 1
                continue
            if ch in "[{(":
                depth += 1
            elif ch in "]})":
                depth -= 1
            i += 1
            continue
        if state == "expect_key":
            if ch == "{":
                return False, clean[max(0, i - 80):i + 80]
            if ch == "}":
                state = "after"
                i += 1
                continue
            state = "in"
            continue
        if state == "after":
            if ch == ",":
                state = "expect"
                i += 1
                continue
            if ch == "]":
                return True, ""
            return False, clean[max(0, i - 80):i + 80]
    return True, ""


def test_columns_array_elements_are_wellformed(client, env):
    """★ ``columns`` 数组的每个顶层元素都必须以 ``{`` 开头。

    踩过一次：往 ``columns: [{`` 里插入勾选列时**没补 ``}, {``** ⇒
    第二个对象的属性悬空 ⇒ 浏览器报 "Unexpected token ':'" ⇒
    bootstrap-table 根本没初始化 ⇒ **SQL 上线页表格一片空白**（页面却 200）。

    字符串断言查不出这类错 ⇒ 按括号深度扫。
    """
    import re

    user = _grant(env["su"], "change_releasebatch")
    user = _grant(user, "view_releasebatch")
    client.force_login(user)

    resp = client.get("/sqlworkflow/", HTTP_HOST="127.0.0.1")
    assert resp.status_code == 200
    body = resp.content.decode()
    blocks = re.findall(r"<script[^>]*>(.*?)</script>", body, re.S)
    assert blocks, "页面里没有内联 script"

    for i, block in enumerate(blocks):
        ok, detail = _columns_array_is_wellformed(block)
        assert ok, "第 %d 段内联 script 的 columns 数组有悬空元素: %s" % (i, detail)


def test_no_multiline_html_comment_inside_inline_script(client, env):
    """★ 内联 ``<script>`` 里不能有**跨行**的 HTML 注释。

    JS 里 ``<!--`` 是**行级**注释（HTML 风格单行注释），只管到行尾 ⇒
    注释的**下一行**会被当成 JS 代码解析。
    踩过一次：在 ``columns:`` 数组里用 ``<!-- ... 2026-12-28_xxx.md ... -->``
    写注释，下一行 ``2026-12-28_xxx`` 被解析成数字字面量 ``28_`` ⇒
    报 "Numeric separators are not allowed at the end of numeric literals"
    ⇒ **整个 script 块语法错误** ⇒ bootstrap-table 没初始化 ⇒ 表格一片空白。

    （base.html 里 ``<!-- 解决CSRF-->`` 这种**单行**注释无害，不在此列。）
    """
    user = _grant(env["su"], "change_releasebatch")
    user = _grant(user, "view_releasebatch")
    client.force_login(user)
    batch = _mk_batch(env)

    urls = (
        "/sqlworkflow/",
        "/release_batch/list/",
        "/release_batch/detail/%s/" % batch.id,
    )
    for url in urls:
        resp = client.get(url, HTTP_HOST="127.0.0.1")
        assert resp.status_code == 200, url
        bad = _multiline_html_comments_in_scripts(resp.content.decode())
        assert not bad, "%s 的内联 script 里有跨行 HTML 注释: %s" % (url, bad)
