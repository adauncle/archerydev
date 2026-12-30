# -*- coding: utf-8 -*-
"""慢查日志「立即采集慢日志」（手动触发 DB 侧封口 + 分析）单元测试。

## CUSTOM-MODIFIED: 2026-12-30 新增 @ mavis
## 关联设计: docs/designs/2026-12-30_slowquery-collect-now-design.md §8
## 关联变更: docs/changelogs/2026-12-30_slowquery-collect-now.md

覆盖（对应设计稿 §8 的"单测"那一行）：

* **命令拼装**：只由代码里的常量 + 配置拼出来，**前端传什么都不影响**
  （端点级断言：POST 带上 ``command=`` / ``script=`` 之类的参数，
  实际执行的命令仍必须是那两个固定脚本）；
* **先切后析**：封口 rc≠0 ⇒ 抛错且**绝不**继续跑分析；
* **输出解析**：从脚本固定文案里取计数；
* **凭据缺失**：既没私钥路径也没口令 ⇒ 明确报错，不静默降级；
* **权限**：无 ``sql.slowquery_collect`` ⇒ 403（用**非超管**用户验证 ——
  超管对所有权限短路，用超管测权限等于没测）；
* **端点**：preview / start / status / tasks；
* **worker 纪律**：后台任务失败**不外抛**，失败写进任务记录。
"""

import pytest
from django.contrib.contenttypes.models import ContentType
from django.contrib.auth.models import Permission
from django.test import override_settings

from sql.extensions.slowquery_analyzer.models import SlowQueryCollectTask
from sql.extensions.slowquery_analyzer.services import collect as collect_service
from sql.extensions.slowquery_analyzer.services import remote as remote_service


# ---------------------------------------------------------------- 配置与夹具

COLLECT_CFG = {
    "CUSTOM_SLOWQUERY_COLLECT_ENABLED": True,
    "CUSTOM_SLOWQUERY_COLLECT_HOST": "172.20.2.205",
    "CUSTOM_SLOWQUERY_COLLECT_PORT": 22,
    "CUSTOM_SLOWQUERY_COLLECT_USER": "root",
    "CUSTOM_SLOWQUERY_COLLECT_KEY_PATH": "/tmp/fake_id_rsa",
    "CUSTOM_SLOWQUERY_COLLECT_PASSWORD": "",
    "CUSTOM_SLOWQUERY_COLLECT_SCRIPT_DIR": "/dbdata/scripts",
    "CUSTOM_SLOWQUERY_COLLECT_TIMEOUT": 1800,
    "CUSTOM_SLOWQUERY_COLLECT_CUT_TIMEOUT": 120,
}

#: analyze_slowlog.sh 的真实收尾文案（从 prod 脚本 log() 里抄的固定格式）
ANALYZE_OK_OUTPUT = (
    "INFO: 完成 slow-2026-12-30_010000.log  事件=284655  指纹=547  截断=0\n"
    "INFO: 完成：新分析 3 个（其中降级 1 个），已处理跳过 8 个，失败 0 个\n"
)

#: ★ prod 任务 #1 的**真实** analyze 输出（2026-12-30 14:10:57）
#:
#: 远端脚本的 ``parse_unique`` 对 pt-query-digest 3.5.2 的紧凑计数（``1.44k unique``）
#: 解析失效 ⇒ 把整行文本塞进了「指纹=」后面 ⇒ 原来的单条正则整条失配，
#: 事件数与指纹数双双变成 0。
#: 详见 docs/changelogs/2026-12-30_slowquery-collect-count-parse-fix.md
ANALYZE_PROD_BROKEN_FP_OUTPUT = (
    "[2026-12-30 13:50:29] INFO: 实例=172.20.2.205:3306  Archery=172.20.2.110:3306/archery\n"
    "[2026-12-30 13:50:29] INFO: 待处理 1 个文件：slow-2026-12-30_135026.log \n"
    "[2026-12-30 14:10:57] WARN: 对账不平 slow-2026-12-30_135026.log  日志事件=5007768  "
    "pt计入=5  差=5007763（容差=25038）\n"
    "[2026-12-30 14:10:57] INFO: 完成 slow-2026-12-30_135026.log  事件=5007768  "
    "指纹=# Overall: 5.01M total, 1.44k unique, 108.34 QPS, 2.89x concurrency ______  截断=0\n"
    "[2026-12-30 14:10:57] INFO: 完成：新分析 1 个（其中降级 0 个），已处理跳过 8 个，失败 0 个\n"
)

CUT_OK_OUTPUT = "INFO: 当前文件=/dbdata/mysql/log/slow.log\nINFO: 将归档为 slow-2026-12-30_104926.log\n"


def _perm(codename="slowquery_collect"):
    """取（必要时建）``sql.slowquery_collect`` 权限行。

    正常情况下由 ``sql/migrations/0009_v0_slowquery_collect_perm.py`` 建好；
    这里再兜一层，测试不依赖迁移是否已跑。
    """
    ct, _ = ContentType.objects.get_or_create(app_label="sql", model="permission")
    perm, _ = Permission.objects.get_or_create(
        codename=codename,
        content_type=ct,
        defaults={"name": "手动触发慢查日志采集"},
    )
    return perm


@pytest.fixture
def collect_user(django_user_model):
    """**非超管**且带 ``sql.slowquery_collect`` 权限的用户。

    ★ 必须用非超管：超管对所有权限短路 ⇒ 用超管测权限等于没测。
    """
    user = django_user_model.objects.create(
        username="collect_user", display="采集员", is_active=True
    )
    user.user_permissions.add(_perm())
    yield user
    user.delete()


@pytest.fixture
def no_perm_user(django_user_model):
    """非超管、**无**采集权限的用户。"""
    user = django_user_model.objects.create(
        username="no_collect_user", display="普通用户", is_active=True
    )
    yield user
    user.delete()


def _url(name, args=None):
    """取端点 URL；app 未启用时**跳过**而不是静默通过。

    ★ 带路径参数的端点（如 ``collect_status`` 的 ``<int:task_id>``）
      **必须**把 args 传进来 —— 否则 reverse 抛 NoReverseMatch，
      用例会被当成"app 未启用"悄悄跳过（看着像过了，其实没跑）。
    """
    from django.urls import NoReverseMatch, reverse

    try:
        return reverse("slowquery_analyzer:" + name, args=args or [])
    except NoReverseMatch:  # pragma: no cover - 环境未启用
        pytest.skip("慢查分析 app 未启用（CUSTOM_SLOWQUERY_ANALYZER_ENABLED=False）")


# ---------------------------------------------------------------- 命令拼装：前端不能注入

def test_command_is_built_from_constants_only():
    """命令 = 常量脚本名 + 配置目录；**只有两种形态**。"""
    with override_settings(**COLLECT_CFG):
        assert collect_service._command(collect_service.CUT_SCRIPT) == (
            "bash /dbdata/scripts/cut_slow_log.sh"
        )
        assert collect_service._command(collect_service.ANALYZE_SCRIPT) == (
            "bash /dbdata/scripts/analyze_slowlog.sh"
        )
        assert collect_service._command(collect_service.CUT_SCRIPT, dry_run=True) == (
            "bash /dbdata/scripts/cut_slow_log.sh --dry-run"
        )
        assert collect_service._command(collect_service.ANALYZE_SCRIPT, dry_run=True) == (
            "bash /dbdata/scripts/analyze_slowlog.sh --dry-run"
        )


def test_script_dir_comes_from_settings_not_hardcoded():
    """脚本目录来自配置 —— 换机器只改 env，不改代码。"""
    cfg = dict(COLLECT_CFG)
    cfg["CUSTOM_SLOWQUERY_COLLECT_SCRIPT_DIR"] = "/opt/scripts"
    with override_settings(**cfg):
        assert collect_service._command(collect_service.CUT_SCRIPT) == (
            "bash /opt/scripts/cut_slow_log.sh"
        )


def test_preview_ignores_anything_but_the_two_fixed_scripts(monkeypatch):
    """preview 只能跑那两个脚本的 --dry-run，没有任何别的入口。"""
    calls = []

    def fake_run(command, timeout=None):
        calls.append(command)
        return {"rc": 0, "output": CUT_OK_OUTPUT}

    monkeypatch.setattr(collect_service.remote, "run", fake_run)
    with override_settings(**COLLECT_CFG):
        collect_service.preview()
    assert calls == [
        "bash /dbdata/scripts/cut_slow_log.sh --dry-run",
        "bash /dbdata/scripts/analyze_slowlog.sh --dry-run",
    ]


# ---------------------------------------------------------------- 先切后析

def test_run_collect_runs_cut_then_analyze(monkeypatch):
    """顺序必须是「先封口、后分析」，且两步都成功。"""
    calls = []

    def fake_run(command, timeout=None):
        calls.append(command)
        if "cut_slow_log.sh" in command:
            return {"rc": 0, "output": CUT_OK_OUTPUT}
        return {"rc": 0, "output": ANALYZE_OK_OUTPUT}

    monkeypatch.setattr(collect_service.remote, "run", fake_run)
    with override_settings(**COLLECT_CFG):
        result = collect_service.run_collect()

    assert calls == [
        "bash /dbdata/scripts/cut_slow_log.sh",
        "bash /dbdata/scripts/analyze_slowlog.sh",
    ]
    assert result["host"] == "172.20.2.205"
    assert result["parsed"]["files_analyzed"] == 3
    assert result["parsed"]["degraded"] == 1
    assert result["parsed"]["skipped"] == 8
    assert result["parsed"]["failed_files"] == 0
    assert result["parsed"]["events"] == 284655
    assert result["parsed"]["fingerprints"] == 547


def test_run_collect_aborts_when_cut_fails(monkeypatch):
    """★ 封口失败 ⇒ **中止**，分析一步都不能跑（顺序反了会漏数据）。"""
    calls = []

    def fake_run(command, timeout=None):
        calls.append(command)
        return {"rc": 1, "output": "ERROR: 封口失败"}

    monkeypatch.setattr(collect_service.remote, "run", fake_run)
    with override_settings(**COLLECT_CFG):
        with pytest.raises(collect_service.CollectError) as exc:
            collect_service.run_collect()

    assert calls == ["bash /dbdata/scripts/cut_slow_log.sh"]
    assert "封口失败" in str(exc.value)
    assert "未执行分析" in str(exc.value)


def test_run_collect_raises_when_not_enabled():
    """没配主机/没开开关 ⇒ 明确报错，不去连。"""
    cfg = dict(COLLECT_CFG)
    cfg["CUSTOM_SLOWQUERY_COLLECT_ENABLED"] = False
    with override_settings(**cfg):
        with pytest.raises(collect_service.CollectError):
            collect_service.run_collect()


# ---------------------------------------------------------------- 输出解析

def test_parse_analyze_output_counts():
    """从脚本固定文案里取计数。"""
    parsed = collect_service.parse_analyze_output(ANALYZE_OK_OUTPUT)
    assert parsed["files_analyzed"] == 3
    assert parsed["degraded"] == 1
    assert parsed["skipped"] == 8
    assert parsed["failed_files"] == 0
    assert parsed["events"] == 284655
    assert parsed["fingerprints"] == 547


def test_parse_analyze_output_handles_garbage():
    """输出不是预期文案时返回全 0（不能抛异常，也不能瞎猜）。"""
    parsed = collect_service.parse_analyze_output("catastrophe: something broke")
    assert parsed == {
        "files_analyzed": 0,
        "degraded": 0,
        "skipped": 0,
        "failed_files": 0,
        "events": 0,
        "fingerprints": 0,
    }


def test_parse_analyze_output_counts_multiple_files():
    """多个归档文件 ⇒ 事件/指纹**累加**。"""
    text = (
        "INFO: 完成 slow-2026-12-30_010000.log  事件=100  指纹=5  截断=0\n"
        "INFO: 完成 slow-2026-12-30_020000.log  事件=250  指纹=7  截断=0\n"
        "INFO: 完成：新分析 2 个（其中降级 0 个），已处理跳过 0 个，失败 0 个\n"
    )
    parsed = collect_service.parse_analyze_output(text)
    assert parsed["events"] == 350
    assert parsed["fingerprints"] == 12
    assert parsed["files_analyzed"] == 2


def test_parse_analyze_output_no_pending_files():
    """★ 没有待分析文件时脚本**不打**汇总行 —— 「已处理跳过 N 个」仍要能取到。

    真实文案（205 上 analyze_slowlog.sh 第 374 行）：
        INFO: 没有待分析的归档文件（已处理跳过 8 个）
    """
    text = (
        "[2026-12-30 11:47:26] INFO: 实例=172.20.2.205:3306  Archery=172.20.2.110:3306/archery\n"
        "[2026-12-30 11:47:26] INFO: 慢日志目录=/dbdata/mysql/log  已处理清单=... --limit=100%\n"
        "[2026-12-30 11:47:26] INFO: 没有待分析的归档文件（已处理跳过 8 个）\n"
    )
    parsed = collect_service.parse_analyze_output(text)
    assert parsed["skipped"] == 8
    assert parsed["files_analyzed"] == 0
    assert parsed["fingerprints"] == 0
    assert parsed["failed_files"] == 0


def test_parse_analyze_output_with_broken_fingerprint_value():
    """★ 线上「指纹=」后面不是数字时（远端脚本解析坏了），**事件数仍要取得到**。

    真实场景：110 prod 任务 #1（2026-12-30）。
    远端 ``parse_unique`` 对 pt-query-digest 3.5.2 的 ``1.44k unique`` 解析失效，
    把整行塞进了「指纹=」后面 ⇒ 原来的单条正则整条失配 ⇒ 指纹/事件双双变 0。
    """
    parsed = collect_service.parse_analyze_output(ANALYZE_PROD_BROKEN_FP_OUTPUT)
    # 事件数：不受「指纹=」坏值影响
    assert parsed["events"] == 5007768
    # 指纹数：从坏值里反解 "1.44k unique" ⇒ 1440
    assert parsed["fingerprints"] == 1440
    # 汇总行照旧
    assert parsed["files_analyzed"] == 1
    assert parsed["skipped"] == 8
    assert parsed["failed_files"] == 0
    assert parsed["degraded"] == 0


def test_parse_analyze_output_fingerprint_value_not_double_counted():
    """★ 坏值形态下指纹数**只算一次**（"1.44k unique" 里不能再多算一遍）。

    pt-query-digest 的 "# Overall:" 行里同时有 total 与 unique，
    容错解析必须只取 unique 那一个。
    """
    parsed = collect_service.parse_analyze_output(ANALYZE_PROD_BROKEN_FP_OUTPUT)
    # 5.01M total 是**事件数**，1.44k unique 才是指纹数 —— 不能混
    assert parsed["fingerprints"] == 1440
    assert parsed["events"] == 5007768


def test_parse_analyze_output_plain_fingerprint_still_works():
    """远端脚本修好后「指纹=1440」这种纯数字形态照旧能取到。"""
    text = (
        "[2026-12-30 14:10:57] INFO: 完成 slow-2026-12-30_135026.log  事件=5007768  "
        "指纹=1440  截断=0\n"
        "[2026-12-30 14:10:57] INFO: 完成：新分析 1 个（其中降级 0 个），已处理跳过 8 个，失败 0 个\n"
    )
    parsed = collect_service.parse_analyze_output(text)
    assert parsed["events"] == 5007768
    assert parsed["fingerprints"] == 1440


def test_parse_analyze_output_skips_reconciliation_line():
    """★ 对账那两行里也有「事件=」「指纹=」，**不能被当成完成行重复计数**。

    线上文案：
        WARN: 对账不平 ... 日志事件=5007768  pt计入=5  差=5007763
        INFO: 对账b 不平 ... 报告指纹=1440  history表本次落库=1441
    """
    text = (
        "[2026-12-30 14:10:57] WARN: 对账不平 slow.log  日志事件=5007768  pt计入=5  差=5007763\n"
        "[2026-12-30 14:10:57] INFO: 完成 slow-2026-12-30_135026.log  事件=5007768  指纹=1440  截断=0\n"
        "[2026-12-30 14:10:57] INFO: 完成：新分析 1 个（其中降级 0 个），已处理跳过 8 个，失败 0 个\n"
    )
    parsed = collect_service.parse_analyze_output(text)
    assert parsed["events"] == 5007768
    assert parsed["fingerprints"] == 1440


def test_scale_helper_units():
    """紧凑计数的单位换算。"""
    assert collect_service._scale("1.44", "k") == 1440
    assert collect_service._scale("5.01", "M") == 5010000
    assert collect_service._scale("547", "") == 547
    assert collect_service._scale("1.44", "K") == 1440
    assert collect_service._scale("1.44", "m") == 1440000
    # 解析不出来 ⇒ 0，不抛异常
    assert collect_service._scale("abc", "k") == 0
    assert collect_service._scale("", "") == 0


# ---------------------------------------------------------------- 凭据与配置

def test_connect_without_credentials_raises():
    """既没私钥路径也没口令 ⇒ 明确报错，不静默降级。"""
    cfg = dict(COLLECT_CFG)
    cfg["CUSTOM_SLOWQUERY_COLLECT_KEY_PATH"] = ""
    cfg["CUSTOM_SLOWQUERY_COLLECT_PASSWORD"] = ""
    with override_settings(**cfg):
        with pytest.raises(remote_service.RemoteError) as exc:
            remote_service._connect(remote_service.config())
    assert "凭据" in str(exc.value)


def test_is_enabled_requires_switch_and_host():
    """总开关 + 目标主机，缺一不可。"""
    cfg = dict(COLLECT_CFG)
    cfg["CUSTOM_SLOWQUERY_COLLECT_ENABLED"] = False
    with override_settings(**cfg):
        assert collect_service.is_enabled() is False
    cfg["CUSTOM_SLOWQUERY_COLLECT_ENABLED"] = True
    cfg["CUSTOM_SLOWQUERY_COLLECT_HOST"] = ""
    with override_settings(**cfg):
        assert collect_service.is_enabled() is False


def test_config_does_not_leak_password_in_repr():
    """配置字典里带口令是正常的，但不能被日志打出来 —— 只断言它不在命令行里。"""
    cfg = dict(COLLECT_CFG)
    cfg["CUSTOM_SLOWQUERY_COLLECT_PASSWORD"] = "s3cr3t"
    with override_settings(**cfg):
        conf = remote_service.config()
        cmd = collect_service._command(collect_service.CUT_SCRIPT)
    assert conf["password"] == "s3cr3t"
    assert "s3cr3t" not in cmd


# ---------------------------------------------------------------- 端点

@pytest.mark.django_db
def test_preview_endpoint_requires_permission(rf, no_perm_user):
    """无权限 ⇒ PermissionDenied。

    ★ 这里**直接调 view 函数**而不是走 HTTP 403：134 dev 的 403 错误页渲染链
      会把 MySQL 连接掐断（报 2006 + 事务 broken）—— dev 的 MySQL 装了
      `connection_control` 插件，是 **dev 环境既有行为**
      （见 docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md §⑥），
      与本轮改动无关 ⇒ 绕开渲染链，只测守卫本身。
    """
    from django.core.exceptions import PermissionDenied

    from sql.extensions.slowquery_analyzer import views as sq_views

    request = rf.post("/slowquery/analysis/collect/preview/")
    request.user = no_perm_user
    with pytest.raises(PermissionDenied):
        sq_views.collect_preview(request)


@pytest.mark.django_db
def test_preview_endpoint_returns_dry_run(client, collect_user, monkeypatch):
    """有权限 ⇒ 跑 dry-run 并把两段输出带回。"""

    def fake_run(command, timeout=None):
        return {"rc": 0, "output": CUT_OK_OUTPUT}

    monkeypatch.setattr(collect_service.remote, "run", fake_run)
    client.force_login(collect_user)
    with override_settings(**COLLECT_CFG):
        resp = client.post(_url("collect_preview"))
    body = resp.json()
    assert body["status"] == 0
    assert body["data"]["host"] == "172.20.2.205"
    assert "slow.log" in body["data"]["cut_output"]


@pytest.mark.django_db
def test_preview_endpoint_reports_disabled(client, collect_user):
    """没启用 ⇒ 返回 status=1 + 明确话术（不是 500）。"""
    cfg = dict(COLLECT_CFG)
    cfg["CUSTOM_SLOWQUERY_COLLECT_ENABLED"] = False
    client.force_login(collect_user)
    with override_settings(**cfg):
        resp = client.post(_url("collect_preview"))
    body = resp.json()
    assert body["status"] == 1
    assert "未启用" in body["msg"]


@pytest.mark.django_db
def test_start_endpoint_creates_task_and_ignores_injected_params(
    client, collect_user, monkeypatch
):
    """★ 前端传 ``command`` / ``script`` / ``host`` 之类**一律无效**。

    断言的是"实际执行的命令"—— 不看前端传了什么，只看后端拼出来的是什么。
    """
    captured = []

    def fake_run(command, timeout=None):
        captured.append(command)
        return {"rc": 0, "output": ANALYZE_OK_OUTPUT}

    monkeypatch.setattr(collect_service.remote, "run", fake_run)
    enqueued = []
    monkeypatch.setattr(
        collect_service, "enqueue", lambda task: enqueued.append(task.id)
    )

    client.force_login(collect_user)
    with override_settings(**COLLECT_CFG):
        resp = client.post(
            _url("collect_start"),
            {
                "command": "rm -rf /",
                "script": "/tmp/evil.sh",
                "host": "10.0.0.1",
                "extra": "'; DROP TABLE sql_users; --",
            },
        )
    body = resp.json()
    assert body["status"] == 0
    task_id = body["data"]["task_id"]
    assert enqueued == [task_id]

    task = SlowQueryCollectTask.objects.get(id=task_id)
    assert task.host == "172.20.2.205"
    assert task.created_by == collect_user.username

    # 后台真正跑的时候，用的仍然是那两个固定命令
    with override_settings(**COLLECT_CFG):
        collect_service.run_task(task_id)
    assert captured == [
        "bash /dbdata/scripts/cut_slow_log.sh",
        "bash /dbdata/scripts/analyze_slowlog.sh",
    ]


@pytest.mark.django_db
def test_start_endpoint_requires_permission(rf, no_perm_user):
    """无权限 ⇒ PermissionDenied，且**不建任务**。

    ★ 同上：直接调 view 函数，绕开 dev 的 403 渲染链（connection_control 掐连接）。
    """
    from django.core.exceptions import PermissionDenied

    from sql.extensions.slowquery_analyzer import views as sq_views

    request = rf.post("/slowquery/analysis/collect/start/")
    request.user = no_perm_user
    with pytest.raises(PermissionDenied):
        sq_views.collect_start(request)
    assert SlowQueryCollectTask.objects.count() == 0


@pytest.mark.django_db
def test_status_endpoint_returns_result(client, collect_user):
    """轮询端点能取到结果与计数。"""
    task = SlowQueryCollectTask.objects.create(
        host="172.20.2.205",
        status="success",
        files_analyzed=3,
        fingerprints=547,
        events=284655,
        skipped=8,
        failed_files=0,
        degraded=1,
        cut_output=CUT_OK_OUTPUT,
        analyze_output=ANALYZE_OK_OUTPUT,
        created_by="someone",
    )
    client.force_login(collect_user)
    resp = client.get(_url("collect_status", [task.id]))
    body = resp.json()
    assert body["status"] == 0
    d = body["data"]
    assert d["status"] == "success"
    assert d["files_analyzed"] == 3
    assert d["fingerprints"] == 547
    assert d["events"] == 284655
    assert d["failed_files"] == 0


@pytest.mark.django_db
def test_tasks_endpoint_lists_recent(client, collect_user):
    """最近采集记录端点。"""
    SlowQueryCollectTask.objects.create(host="h", status="success", files_analyzed=1)
    client.force_login(collect_user)
    resp = client.get(_url("collect_tasks"))
    body = resp.json()
    assert body["status"] == 0
    assert len(body["data"]["rows"]) == 1


# ---------------------------------------------------------------- worker 纪律

@pytest.mark.django_db
def test_run_task_records_failure_without_raising(monkeypatch):
    """★ 后台任务失败**不外抛**（django-q 会当失败重试），失败要写进任务记录。"""

    def boom(command, timeout=None):
        raise remote_service.RemoteError("SSH 连接失败：连接超时")

    monkeypatch.setattr(collect_service.remote, "run", boom)
    task = SlowQueryCollectTask.objects.create(host="172.20.2.205")
    with override_settings(**COLLECT_CFG):
        collect_service.run_task(task.id)  # 不抛

    task.refresh_from_db()
    assert task.status == "failed"
    assert "SSH 连接失败" in task.error_message
    assert task.finish_time is not None


@pytest.mark.django_db
def test_run_task_marks_failed_when_some_files_failed(monkeypatch):
    """分析阶段有文件失败 ⇒ 任务终态 failed，但计数要留下。"""

    def fake_run(command, timeout=None):
        if "cut_slow_log.sh" in command:
            return {"rc": 0, "output": CUT_OK_OUTPUT}
        return {
            "rc": 1,
            "output": "INFO: 完成：新分析 1 个（其中降级 0 个），已处理跳过 0 个，失败 2 个",
        }

    monkeypatch.setattr(collect_service.remote, "run", fake_run)
    task = SlowQueryCollectTask.objects.create(host="172.20.2.205")
    with override_settings(**COLLECT_CFG):
        collect_service.run_task(task.id)

    task.refresh_from_db()
    assert task.status == "failed"
    assert task.failed_files == 2
    assert task.files_analyzed == 1
