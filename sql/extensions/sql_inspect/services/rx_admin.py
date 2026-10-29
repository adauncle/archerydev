"""RaccoonX 管理员会话管理 (给「巡检项启停」这类写操作用)。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 2 @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md
##
## 为什么需要它 (实测):
##   `PUT /api/inspection/queries/<id>` 的写操作**要求 RaccoonX 管理员会话** ——
##   无 session → 403「只有管理员才能执行此操作」; 带 admin session → 200。
##   而我们平时用的是 `X-API-Key`(只对 /api/v1/* 生效), 拿不到 admin 会话。
##
## 凭据来源优先级 (决策 5):
##   1. 环境变量 `CUSTOM_SQL_INSPECT_RX_ADMIN_USER` / `CUSTOM_SQL_INSPECT_RX_ADMIN_PASSWORD`
##   2. 文件 `CUSTOM_SQL_INSPECT_RX_ADMIN_PWD_FILE` (内容 = 口令, 用户名默认 admin)
##      → 134 dev 上指向 `/opt/archery/prod/.raccoonx_admin_pwd`
##        （Archery 服务以 archery 用户跑，读不到 /root/ 下 0600 root 的文件，
##          必须 install -o archery -g archery -m 600 复制一份给它）
##   3. 都没有 → **该功能降级为只读**, 页面给出明确提示, 不报错
##
## ⚠️ 安全约定
##   - 凭据**不落 git**、**不进日志**、**不回显到前端**
##   - session 只在内存里缓存, 带 TTL, 过期重新登录
##   - 只在**真的要写**的时候才登录 (读操作走 API Key 即可)
"""

import logging
import threading
import time

import requests
from django.conf import settings

logger = logging.getLogger("default")

# session 缓存有效期 (秒) —— Flask session cookie 本身不过期, 但定期重登更安全
_SESSION_TTL = 1800


class RaccoonXAdminError(Exception):
    """管理员会话相关错误。"""


_lock = threading.Lock()
_session_cache = {"session": None, "expires_at": 0.0}


def _setting(name, default=""):
    return getattr(settings, name, default) or default


def get_admin_creds():
    """取 RaccoonX 管理员凭据。

    Returns:
        tuple[str, str] | None —— (username, password); 拿不到返回 None。
    """
    user = _setting("CUSTOM_SQL_INSPECT_RX_ADMIN_USER")
    password = _setting("CUSTOM_SQL_INSPECT_RX_ADMIN_PASSWORD")
    if user and password:
        return user, password

    pwd_file = _setting("CUSTOM_SQL_INSPECT_RX_ADMIN_PWD_FILE")
    if pwd_file:
        try:
            with open(pwd_file, "r", encoding="utf-8") as fh:
                text = fh.read().strip()
            if text:
                return (user or "admin"), text
        except Exception as exc:  # noqa: BLE001
            logger.warning("读 RaccoonX 管理员口令文件失败: %s", exc)

    return None


def has_admin_creds():
    """是否配置了管理员凭据 (页面据此决定是只读还是可写)。"""
    return get_admin_creds() is not None


def _base_url():
    return _setting("RACCOONX_API_URL", "http://127.0.0.1:5003").rstrip("/")


def _timeout():
    return int(_setting("CUSTOM_SQL_INSPECT_TIMEOUT", 30) or 30)


def login_admin():
    """登录 RaccoonX 拿管理员会话。

    Returns:
        requests.Session

    Raises:
        RaccoonXAdminError —— 没配凭据 / 登录失败。
    """
    creds = get_admin_creds()
    if not creds:
        raise RaccoonXAdminError("未配置 RaccoonX 管理员凭据, 该功能为只读模式")

    user, password = creds
    session = requests.Session()
    try:
        resp = session.post(
            "%s/api/um/auth/login" % _base_url(),
            json={"username": user, "password": password},
            timeout=_timeout(),
        )
    except Exception as exc:  # noqa: BLE001
        raise RaccoonXAdminError("连接 RaccoonX 失败: %s" % exc) from exc

    if resp.status_code != 200:
        raise RaccoonXAdminError("RaccoonX 管理员登录失败 (HTTP %s)" % resp.status_code)

    try:
        payload = resp.json()
    except ValueError as exc:
        raise RaccoonXAdminError("RaccoonX 登录响应不是合法 JSON") from exc

    if payload.get("code") != 0:
        raise RaccoonXAdminError("RaccoonX 管理员登录失败: %s" % payload.get("msg"))

    return session


def get_admin_session():
    """拿一个可用的管理员会话 (带 TTL 缓存)。"""
    with _lock:
        now = time.time()
        cached = _session_cache.get("session")
        if cached is not None and now < _session_cache.get("expires_at", 0):
            return cached
        session = login_admin()
        _session_cache["session"] = session
        _session_cache["expires_at"] = now + _SESSION_TTL
        return session


def invalidate_session():
    """清掉缓存的会话 (登录后被判 403 时调用, 下次重新登录)。"""
    with _lock:
        session = _session_cache.get("session")
        _session_cache["session"] = None
        _session_cache["expires_at"] = 0.0
    if session is not None:
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass


def admin_request(method, path, json_body=None):
    """以管理员身份请求 RaccoonX。

    Args:
        method: HTTP 方法
        path: 以 / 开头的路径
        json_body: 可选 JSON body

    Returns:
        dict —— 解析后的 JSON

    Raises:
        RaccoonXAdminError —— 失败时抛出, 消息里**不含凭据**。
    """
    session = get_admin_session()
    url = "%s%s" % (_base_url(), path)
    try:
        resp = session.request(
            method, url, json=json_body, timeout=_timeout(),
            headers={"Content-Type": "application/json"},
        )
    except Exception as exc:  # noqa: BLE001
        invalidate_session()
        raise RaccoonXAdminError("请求 RaccoonX 失败: %s" % exc) from exc

    if resp.status_code == 403:
        # 会话可能过期了 → 清缓存, 让下次重登
        invalidate_session()
        raise RaccoonXAdminError("RaccoonX 拒绝操作 (403), 请检查管理员凭据")

    try:
        return resp.json()
    except ValueError:
        raise RaccoonXAdminError(
            "RaccoonX 返回非 JSON (HTTP %s)" % resp.status_code
        )
