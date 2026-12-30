# -*- coding: utf-8 -*-
"""慢查日志 —— 远端执行器（paramiko SSH）。

## CUSTOM-MODIFIED: 2026-12-30 新增 @ mavis
## 关联设计: docs/designs/2026-12-30_slowquery-collect-now-design.md §2 / §3
## 关联变更: docs/changelogs/2026-12-30_slowquery-collect-now.md

## 本模块是**唯一**能在生产 DB 主机上执行命令的代码 —— 安全边界写死在这里

* **主机 / 端口 / 用户 / 凭据** 全部来自 ``settings.CUSTOM_SLOWQUERY_COLLECT_*``，
  **前端无法影响**（前端能传的只有"要不要执行"）；
* **要执行的命令** 由调用方（:mod:`services.collect`）用**代码里的常量**拼好 ——
  本模块**不接受任何来自请求的字符串**；
* 私钥只存**路径**（不入库），口令走环境变量。

## 为什么用 paramiko 而不是 subprocess 调 ssh

* 不依赖 ssh 客户端二进制与 known_hosts；
* 能用私钥文件直接认证（Archery 以 ``archery`` 用户运行，私钥路径由运维放到该用户下）；
* 超时可控（``exec_command`` 的 timeout 只管 IO 不管整体，这里用 channel 的 socket timeout）。

## 一个容易踩的坑：两个脚本的输出去向**不一样**

* ``cut_slow_log.sh`` 的 ``log()`` → **stdout**；
* ``analyze_slowlog.sh`` 的 ``log()`` → **stderr**（``echo ... >&2``）。

⇒ 本模块把两个流**合并**后返回（``set_combine_stderr(True)``），
调用方从合并输出里解析计数。
"""

import logging
import time

from django.conf import settings

logger = logging.getLogger("default")

#: 读取远端输出时的单次读取块大小
_CHUNK = 65536

#: 轮询间隔（秒）
_POLL_INTERVAL = 0.05


class RemoteError(Exception):
    """远端执行失败（连接不上 / 超时 / 认证失败等）"""


class RemoteTimeout(RemoteError):
    """远端执行超时"""


def _setting(name, default=""):
    """读配置（**兼容旧版 settings 里没有这些项的情况**）。"""
    return getattr(settings, name, default)


def is_enabled():
    """总开关 + 主机是否配全（缺一不可）。"""
    if not _setting("CUSTOM_SLOWQUERY_COLLECT_ENABLED", False):
        return False
    return bool(_setting("CUSTOM_SLOWQUERY_COLLECT_HOST", "").strip())


def config():
    """返回本次执行用的连接配置（**只读**，不落库、不打日志）。"""
    return {
        "host": _setting("CUSTOM_SLOWQUERY_COLLECT_HOST", "").strip(),
        "port": int(_setting("CUSTOM_SLOWQUERY_COLLECT_PORT", 22) or 22),
        "user": _setting("CUSTOM_SLOWQUERY_COLLECT_USER", "root") or "root",
        "key_path": _setting("CUSTOM_SLOWQUERY_COLLECT_KEY_PATH", "").strip(),
        "password": _setting("CUSTOM_SLOWQUERY_COLLECT_PASSWORD", ""),
        "script_dir": _setting("CUSTOM_SLOWQUERY_COLLECT_SCRIPT_DIR", "/dbdata/scripts")
        or "/dbdata/scripts",
        "timeout": int(_setting("CUSTOM_SLOWQUERY_COLLECT_TIMEOUT", 1800) or 1800),
        "cut_timeout": int(_setting("CUSTOM_SLOWQUERY_COLLECT_CUT_TIMEOUT", 120) or 120),
    }


def _connect(cfg):
    """建立 SSH 连接（**懒加载 paramiko**，没装也不影响其它功能）。"""
    try:
        import paramiko
    except ImportError as exc:  # pragma: no cover - 环境问题
        raise RemoteError("缺少 paramiko，无法执行远端命令：%s" % exc)

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    kwargs = {
        "hostname": cfg["host"],
        "port": cfg["port"],
        "username": cfg["user"],
        "timeout": 15,
        "banner_timeout": 15,
        "auth_timeout": 15,
        "allow_agent": False,
        "look_for_keys": False,
    }
    if cfg["key_path"]:
        kwargs["key_filename"] = cfg["key_path"]
    elif cfg["password"]:
        kwargs["password"] = cfg["password"]
    else:
        raise RemoteError("未配置 SSH 凭据（私钥路径或口令，二选一）")
    try:
        client.connect(**kwargs)
    except Exception as exc:
        raise RemoteError("SSH 连接失败：%s" % exc)
    return client


def _exec(client, command, timeout):
    """在已建立的连接上执行命令，合并 stdout/stderr 收回来。

    :return: ``(rc, output_text)``
    """
    channel = client.get_transport().open_session()
    # 两个脚本的日志分别落在 stdout / stderr ⇒ 合并后调用方才好解析
    channel.set_combine_stderr(True)
    channel.settimeout(timeout)
    channel.exec_command(command)

    chunks = []
    deadline = time.time() + timeout
    while True:
        if channel.recv_ready():
            data = channel.recv(_CHUNK)
            if not data:
                break
            chunks.append(data)
            continue
        if channel.exit_status_ready():
            # 退出码已到，但缓冲区里可能还有尾巴 ⇒ 再取一次
            time.sleep(_POLL_INTERVAL)
            while channel.recv_ready():
                chunks.append(channel.recv(_CHUNK))
            break
        if time.time() > deadline:
            channel.close()
            raise RemoteTimeout("远端命令超时（%ss）：%s" % (timeout, command))
        time.sleep(_POLL_INTERVAL)

    rc = channel.recv_exit_status()
    channel.close()
    return rc, b"".join(chunks).decode("utf-8", "replace")


def run(command, timeout=None):
    """在配置的远端主机上执行**一条已定好的命令**。

    :param command: **完整命令串**（必须由调用方用常量拼好 —— 本函数不做任何转义/拼接）
    :param timeout: 超时秒数；不给则用配置的默认
    :return: dict::

        {"rc": int, "output": str}

    :raises RemoteError: 连接 / 认证 / 执行失败
    :raises RemoteTimeout: 超时
    """
    cfg = config()
    timeout = int(timeout or cfg["timeout"])
    if not cfg["host"]:
        raise RemoteError("未配置慢日志采集主机（CUSTOM_SLOWQUERY_COLLECT_HOST）")

    client = _connect(cfg)
    try:
        rc, output = _exec(client, command, timeout)
    finally:
        try:
            client.close()
        except Exception:  # pragma: no cover - 关闭失败不影响结论
            pass
    logger.info("慢查采集远端执行完成 rc=%s" % rc)
    return {"rc": rc, "output": output}
