"""RaccoonX REST 客户端。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.4
##           + §「Phase 1 路线修订（路 2）」§D
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md §3

## ⚠️ 唯一数据通道 = GET /api/reports (Phase 0 实测)
| 通道 | 实测 | 采用 |
|---|---|---|
| GET /api/v1/inspect/{id} 的 findings | **恒空** (上游 key 错配: collect_issues 放 auto_analyze, 解析层只找 findings/issues) | ❌ |
| GET /api/inspection/<task_id>/issues | API 触发的 task **查不到** (与 Web UI 两套 registry) | ❌ |
| GET /api/report_detail/<?> | 能取到, 但上游把 col1/col2/col3 语义搞反 | ❌ |
| **GET /api/reports** | 每条报告直接带完整 auto_analyze (JSON 字符串) | ✅ **采用** |

## ⚠️ /api/reports 不需要鉴权
实测: 无 key 200 / 错 key 200 → 部署红线: **只监听回环, 不反代, 不绑公网**。

## 契约容错原则
上游 API 漂移是常态 (实测过 3 个版本迭代)。客户端**不许因为字段缺失而崩**:
- 取值一律走 _pick(data, *keys) —— 多候选字段名, 第一个命中就用
- 拿不到就降级为 None / 空, 由上层决定是标 failed 还是记 0
- 原始返回整存到 task.raw_result, 便于离线重解析
"""

import json
import logging
import time

import requests
from django.conf import settings

logger = logging.getLogger("default")


# 多候选字段名 (第一个命中即用)
FIELD_ALIASES = {
    "task_id": ("task_id", "id", "data.task_id"),
    "status": ("status", "state", "data.status"),
    "message": ("message", "msg", "data.message"),
    "error": ("error", "err_msg", "detail", "data.error"),
    "report_url": ("report_url", "share_url", "share", "report"),
    "health_score": ("health_score", "score", "health"),
}


class RaccoonXError(Exception):
    """RaccoonX 调用失败。区分类型, 便于上层决定重试还是直接 failed。"""

    def __init__(self, message, *, status=None, retryable=False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


def _pick(data, *keys):
    """按候选字段名依次取值, 支持 'a.b' 嵌套路径。取不到返回 None。"""
    if not isinstance(data, dict):
        return None
    for key in keys:
        cur = data
        ok = True
        for part in key.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                ok = False
                break
        if ok and cur is not None:
            return cur
    return None


def _get_api_key():
    """API Key 取值链: SysConfig(加密存) → env → 空。

    关联 8/18 教训: 配置项用 SysConfig().set() 写, 自动加密, 不要 SQL UPDATE 明文。
    """
    try:
        from common.config import SysConfig
        value = SysConfig().get("raccoonx_api_key")
        if value:
            return value
    except Exception as exc:  # noqa: BLE001
        logger.debug("读 SysConfig raccoonx_api_key 失败: %s", exc)
    return getattr(settings, "RACCOONX_API_KEY", "") or ""


def build_inspector_token(task_id):
    """生成巡检标识: archery-<task_id>。

    RaccoonX 会把它拼进报告文件名 (实测: MySQL巡检报告_API-archery-probe-1793244638_20261029_113038.docx),
    之后在 /api/reports 里按这个 token 精确命中报告 → 取 auto_analyze。
    """
    return "archery-%s" % task_id


class RaccoonXClient:
    """RaccoonX REST API 客户端。"""

    def __init__(self, base_url=None, api_key=None, timeout=None):
        self.base_url = (
            base_url
            or getattr(settings, "RACCOONX_API_URL", "")
            or "http://127.0.0.1:5003"
        ).rstrip("/")
        self.api_key = api_key or _get_api_key()
        self.timeout = timeout or getattr(settings, "CUSTOM_SQL_INSPECT_TIMEOUT", 30)

    # ---------- 底层 ----------

    def _request(self, method, path, *, json_body=None, retries=2):
        headers = {"X-API-Key": self.api_key, "Content-Type": "application/json"}
        url = "%s%s" % (self.base_url, path)
        last_exc = None
        for attempt in range(retries + 1):
            try:
                resp = requests.request(
                    method, url, headers=headers, json=json_body,
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                last_exc = RaccoonXError("连接 RaccoonX 失败: %s" % exc, retryable=True)
                time.sleep(1 + attempt)
                continue
            if resp.status_code == 401:
                raise RaccoonXError("RaccoonX API Key 无效 (401)", status=401)
            if resp.status_code >= 500:
                last_exc = RaccoonXError(
                    "RaccoonX 5xx: %s" % resp.status_code,
                    status=resp.status_code, retryable=True,
                )
                time.sleep(1 + attempt)
                continue
            if resp.status_code >= 400:
                raise RaccoonXError(
                    "RaccoonX 4xx %s: %s" % (resp.status_code, resp.text[:500]),
                    status=resp.status_code,
                )
            try:
                return resp.json() if resp.text else {}
            except ValueError:
                return {"_raw_text": resp.text[:2000]}

        raise last_exc or RaccoonXError("RaccoonX 调用失败")

    # ---------- 端点 ----------

    def health(self):
        """GET /api/v1/health —— 体检用, 不带任何凭据。"""
        return self._request("GET", "/api/v1/health", retries=0)

    def trigger_inspect(self, creds, inspector="", mode="async"):
        """POST /api/v1/inspect —— 触发巡检。

        ⚠️ payload 字段名是 Phase 0 实测确定的, **不要再臆造**:
          - 有: db_type / host / port / user / password / inspector / mode
          - **无**: db_name (MySQL 是实例级巡检, database 字段对 mysql 无效)
          - **无**: section  (8/21 的"巡检章节/深度三档"是臆造概念)
        """
        body = {
            "db_type": "mysql",
            "host": creds.get("host"),
            "port": creds.get("port"),
            "user": creds.get("user"),
            "password": creds.get("password"),
            "mode": mode,
        }
        if inspector:
            body["inspector"] = inspector
        return self._request("POST", "/api/v1/inspect", json_body=body)

    def get_task(self, raccoonx_task_id):
        """GET /api/v1/inspect/{task_id} —— 查任务状态。"""
        return self._request("GET", "/api/v1/inspect/%s" % raccoonx_task_id)

    def list_tasks(self, limit=50):
        """GET /api/v1/inspects —— 近期任务列表 (排障用)。"""
        return self._request("GET", "/api/v1/inspects?limit=%d" % int(limit))

    def list_reports(self):
        """GET /api/reports —— 报告列表。

        ⚠️ **该端点未鉴权** (实测: 无 key 200 / 错 key 200)。
        返回体每条含 auto_analyze (JSON 字符串) —— 这是我们取 issue 的唯一通道。
        """
        data = self._request("GET", "/api/reports")
        files = _pick(data, "files", "reports", "data.files") or []
        if not isinstance(files, list):
            files = []
        return files

    def find_report_by_token(self, token):
        """按 inspector token 找报告。

        实测报告名形如:
            MySQL巡检报告_API-archery-probe-1793244638_20261029_113038.docx
        token = "archery-<task_id>" 唯一命中。

        Returns:
            dict —— 命中的报告条目; 没命中返回 None。
        """
        if not token:
            return None
        try:
            files = self.list_reports()
        except RaccoonXError as exc:
            logger.warning("拉取 /api/reports 失败: %s", exc)
            raise
        hits = [f for f in files if token in str(f.get("name") or "")]
        if not hits:
            return None
        # 多个命中时取最新 (mtime 最大)
        hits.sort(key=lambda f: f.get("mtime") or 0, reverse=True)
        return hits[0]

    def fetch_issues_by_report(self, report_name):
        """按报告名取 issue 清单。

        Returns:
            list[dict] —— 每条含 col1..col5 + fix_sql; 取不到返回 []。
        """
        if not report_name:
            return []
        for item in self.list_reports():
            if str(item.get("name") or "") != report_name:
                continue
            return _parse_auto_analyze(item.get("auto_analyze"))
        return []

    def fetch_issues_by_token(self, token):
        """按 inspector token 取 issue 清单 (一次请求搞定)。"""
        report = self.find_report_by_token(token)
        if not report:
            return [], None
        return _parse_auto_analyze(report.get("auto_analyze")), report


def _parse_auto_analyze(raw):
    """解析 auto_analyze 字段。

    实测它是 **JSON 字符串** (上游 collect_issues 把结果放 context['auto_analyze'],
    上层 json.dumps 成字符串塞进报告条目)。也兼容它本身就是 list 的情况。
    """
    if raw is None:
        return []
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            data = json.loads(text)
        except ValueError:
            logger.warning("auto_analyze 不是合法 JSON, 长度=%d", len(text))
            return []
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
        if isinstance(data, dict):
            for key in ("findings", "issues", "items", "results"):
                if isinstance(data.get(key), list):
                    return [x for x in data[key] if isinstance(x, dict)]
    return []
