"""从 Archery Instance 解出连接凭据, 交给 RaccoonX / 供 Archery 侧自算用。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.5
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md

## 8/21 设计稿写错了的地方
8/21 用的是 `AESDecryptor().decrypt(instance.password)` —— **错的**。
`sql/models.py::Instance` 用的是 django-mirage-field 的 `EncryptedCharField`,
正确入口是 `PasswordMixin.get_username_password()`。

## 8/31 踩过的坑: 端口转发
110 prod 有 6 个 instance 配的是 6446 端口 (SSH 隧道 / 端口转发),
MySQL 真实 listen 的是 3306。RaccoonX 走 pymysql 大概率没这么严,
但**我们探测真实端口再传, 避免它自己踩坑**。
探测逻辑复用 ddl_gh_ost/services/db.py 的思路, 探测失败 fallback 用 instance 配置的 port。

## 安全约定
| 项 | 做法 |
|---|---|
| 密码落盘 | ❌ 绝不。只在内存传给 RaccoonX 客户端, 请求结束即释放 |
| 密码进日志 | ❌ 绝不。logger 只打 host/port/user, **不打 password** |
| 密码进 raw_result | ❌ 绝不。原始返回里若有凭据, 解析时过滤 (见 issue_normalizer.sanitize) |
"""

import logging
from typing import Optional

import pymysql
from django.conf import settings
from pymysql.cursors import DictCursor

logger = logging.getLogger("default")


class CredentialError(Exception):
    """凭据获取失败。"""


def _detect_actual_mysql_port(host, port, user, password) -> Optional[int]:
    """探测 MySQL 真实 listen 端口 (短连接 + SELECT @@port)。失败返回 None。"""
    try:
        conn = pymysql.connect(
            host=host, port=port, user=user, password=password,
            connect_timeout=3, autocommit=True,
        )
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT @@port")
                row = cur.fetchone()
            if row:
                return int(row[0])
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("探测 MySQL 真实端口失败 %s:%s err=%s", host, port, exc)
    return None


def _dev_fallback_creds():
    """dev-only 凭据兜底 (仅用于 134 dev 演练)。

    134 dev 上部分 instance 的 user/password 是历史 mirage 加密密文,
    当前 SECRET_KEY 解不出来 → instance.get_username_password() 返回密文本身,
    MySQL 报 1045。配了下面这组 env 就用这套直连, 跳过 instance 解密。

    **仅 dev/演练用**; prod 必须保持空, 让它走 instance 标准路径。
    """
    host = getattr(settings, "CUSTOM_SQL_INSPECT_TARGET_HOST", "")
    if not host:
        return None
    return {
        "host": host,
        "port": int(getattr(settings, "CUSTOM_SQL_INSPECT_TARGET_PORT", 3306)),
        "user": getattr(settings, "CUSTOM_SQL_INSPECT_TARGET_USER", ""),
        "password": getattr(settings, "CUSTOM_SQL_INSPECT_TARGET_PASSWORD", ""),
    }


def get_inspect_creds(instance, detect_port=True):
    """取巡检用凭据。

    Returns:
        dict: {"host": str, "port": int, "user": str, "password": str}
    """
    fallback = _dev_fallback_creds()
    if fallback:
        logger.info(
            "sql_inspect using dev fallback creds (host=%s, user=%s) — dev-only",
            fallback["host"], fallback["user"],
        )
        return fallback

    try:
        user, password = instance.get_username_password()
    except Exception as exc:  # noqa: BLE001
        raise CredentialError(
            "instance %s 凭据解密失败: %s" % (instance.instance_name, exc)
        ) from exc

    host, port = instance.host, instance.port

    if detect_port:
        actual_port = _detect_actual_mysql_port(host, port, user, password)
        if actual_port and actual_port != port:
            logger.info(
                "instance %s 配置 port=%s 但 MySQL 实际 listen %s, 巡检用真实端口",
                instance.instance_name, port, actual_port,
            )
            port = actual_port
        elif actual_port is None:
            logger.warning(
                "instance %s 探测真实端口失败, fallback 用配置 port=%s",
                instance.instance_name, port,
            )

    return {"host": host, "port": port, "user": user, "password": password}


def connect_instance(instance, database=None):
    """连目标 MySQL 实例 (供 Archery 侧自算索引建议用)。

    不指定默认库 —— performance_schema 是实例级的。

    Returns:
        pymysql.Connection
    """
    creds = get_inspect_creds(instance)
    return pymysql.connect(
        host=creds["host"],
        port=creds["port"],
        user=creds["user"],
        password=creds["password"],
        database=database or None,
        connect_timeout=5,
        read_timeout=30,
        write_timeout=30,
        autocommit=True,
        charset="utf8mb4",
        cursorclass=DictCursor,
    )
