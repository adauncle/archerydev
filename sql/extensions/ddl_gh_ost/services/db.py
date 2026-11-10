"""
gh-ost 预检查数据库辅助：连目标实例（短连接，复用 PyMySQL）。

为什么不直接用 Django connection：那是 Archery 元库连接，
预检查要查的是用户 SQL 涉及的业务实例，必须另开连接。

兼容 134 dev（PyMySQL 0.9.3）/ 110 prod（mysql-connector-python）。
PyMySQL 是两者都装了的库，所以选它。

历史凭据 fallback：
    134 dev 上 archery instance 的 user/password 是历史 mirage 加密密文，
    当前 SECRET_KEY 解不出来 → ``instance.get_username_password()`` 返回密文，
    MySQL 报 1045。开发者设置 ``CUSTOM_GH_OST_PRECHECK_*`` 后会优先用这套凭据直连，
    跳过 instance 解密（仅 dev/演练用，prod 不应启用）。

## CUSTOM-MODIFIED: 探测 MySQL 真实 listen 端口 (8/31 @ mavis)
8/31 17:53 业务 RD 冉升成 110 prod 提 gh-ost 工单 #7 (instance 5 prod core for etc 变更
172.20.2.9:6446 cluster1), 报 "unexpected database port reported: 3306" 死掉。
根因: instance 配置 host:port 跟 MySQL 实际 listen 端口不一致 (6446 是 SSH tunnel /
端口转发, MySQL 真 listen 3306). gh-ost 1.1.10 严格检查 @@port == connection port,
不一致 FATAL. 134 dev instance 全是 3306 端口演练没暴露, 110 prod 6 个 6446 instance
中 3 个 (5/26/31 cluster1/bg-replica1/logisticsdbm) 配错.

修法: gh-ost 启动前用 instance 配置的 host:port 查 @@port, 不一致就用真实端口
启动 gh-ost (host 保留 archery 配置的, port 改). archery instance 配置不动
(172.20.2.9:6446 保留 = cluster1 写入节点约定值).

## CUSTOM-MODIFIED: DBA-bug 54 撤销「探测真实端口就改端口」 @ 2026-11-10 @ mavis
关联: docs/changelogs/2026-11-10_dba-bug-54-ghost-proxy-port-to-replica.md

上面 8/31 那条修法在 **MySQL 群 (proxy / 端口转发)** 实例上是**有害的**, 已撤销。
群前端同一个 IP 的不同端口背后是**不同的 MySQL 后端**:

    172.20.2.20:6446 -> master  logisticsdbm (read_only=0)   ← instance 31 配的, 是对的
    172.20.2.20:3306 -> replica logisticsdbs (read_only=1)   ← @@port 指向这里
    172.20.2.20:6447 -> replica logisticsdbs (read_only=1)   ← instance 32 配的 (只读)

`@@port` 报的是 **MySQL 自身 listen 端口**, 不是「群前端上哪个端口指向 master」。
所以「配置端口 != @@port 就换成 @@port」会把连接从 **master 换成只读 replica** ->
gh-ost 发现落点是副本 -> 递归找 master -> 解析群内部 hostname -> DNS no such host。
这就是 11/10 生产故障 (DBA-bug 54, wf#5059 task #62)。

现在: **保持 instance 配置端口**(它才是业务正确入口), gh-ost 的端口自检由
runner.py 的 `--skip-port-validation` (DBA-bug 46) 兜住; 探测只保留做诊断日志。
"""

import logging
from contextlib import contextmanager
from typing import Dict, List, Optional, Tuple

import pymysql
from django.conf import settings
from pymysql.cursors import DictCursor

logger = logging.getLogger("default")


class DbConnectError(Exception):
    """数据库连接失败。"""


def _get_creds(instance) -> Tuple[str, str, int]:
    """拿 (user, password, host_port) 凭据。

    优先级：
        1. ``CUSTOM_GH_OST_PRECHECK_HOST`` 显式设置 → 走 .env 兜底
        2. ``instance.get_username_password()`` + **保持 instance 配置端口**

    ## CUSTOM-MODIFIED: DBA-bug 54 保持配置端口, 探测只做诊断 @ 2026-11-10 @ mavis
    关联: docs/changelogs/2026-11-10_dba-bug-54-ghost-proxy-port-to-replica.md

    8/31 曾在「探测到的 @@port != 配置端口」时把端口换成 @@port, 为了绕 gh-ost 的
    "unexpected database port reported" 硬校验。**在 MySQL 群实例上这个「修正」有害**:
    群前端同一 IP 的不同端口背后是不同后端, 换端口 = 从 master 掉到只读 replica
    (实测 172.20.2.20:6446=master / :3306=只读 replica), gh-ost 随后会去递归找
    master, 解析群内部 hostname 失败 -> "no such host" (DBA-bug 54 生产故障)。

    现在: 端口一律用 instance 配置值; gh-ost 端口自检由 ``--skip-port-validation``
    (DBA-bug 46) 跳过。探测保留, 但只用于诊断日志。

    无退化: 配置端口真连不上时, 探测 (用配置端口连) 同样失败, 拿不到 @@port,
    旧逻辑也换不出可用端口。
    """
    fallback_host = getattr(settings, "CUSTOM_GH_OST_PRECHECK_HOST", "")
    if fallback_host:
        user = getattr(settings, "CUSTOM_GH_OST_PRECHECK_USER", "")
        password = getattr(settings, "CUSTOM_GH_OST_PRECHECK_PASSWORD", "")
        port = int(getattr(settings, "CUSTOM_GH_OST_PRECHECK_PORT", 3306))
        logger.info(
            "gh-ost precheck using fallback creds (host=%s, user=%s) — dev-only hotfix",
            fallback_host, user,
        )
        return user, password, (fallback_host, port)
    user, password = instance.get_username_password()
    host, port = instance.host, instance.port

    # 探测 MySQL 真实 listen 端口 —— **仅用于诊断日志, 不用于改端口**
    ## CUSTOM-MODIFIED: DBA-bug 54 不再用 @@port 替换配置端口 @ 2026-11-10 @ mavis
    actual_port = _detect_actual_mysql_port(host, port, user, password)
    if actual_port is None:
        logger.warning(
            "instance %s (host=%s:%d) 探测 MySQL 真实端口失败, 仍用 instance 配置 port=%d",
            instance.instance_name, host, port, port,
        )
    elif actual_port != port:
        logger.info(
            "instance %s (host=%s:%d) MySQL 报 @@port=%d 与配置端口不同 —— "
            "**保持配置端口不变**。该实例很可能是 proxy/端口转发入口 (MySQL 群), "
            "换成 @@port 会落到不同后端 (实测: master 入口 -> 只读 replica); "
            "gh-ost 的端口自检由 --skip-port-validation 跳过。",
            instance.instance_name, host, port, actual_port,
        )

    return user, password, (host, port)


def _detect_actual_mysql_port(host: str, port: int, user: str, password: str) -> Optional[int]:
    """探测 MySQL 真实 listen 端口（短连接 + SELECT @@port）。

    Returns:
        真实端口 (int) / 探测失败返回 None (fallback 用 instance 配置 port).
    """
    try:
        conn = pymysql.connect(
            host=host,
            port=port,
            user=user,
            password=password,
            connect_timeout=3,
            autocommit=True,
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
        logger.warning("探测 MySQL 真实端口失败 %s:%d: %s", host, port, exc)
    return None


def _connect_instance(instance, database: Optional[str] = None):
    """连目标 MySQL 实例（短连接，调用方负责关闭）。"""
    user, password, (host, port) = _get_creds(instance)
    return pymysql.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        database=database or instance.db_name or None,
        connect_timeout=5,
        autocommit=True,
        charset="utf8mb4",
        cursorclass=DictCursor,
    )


@contextmanager
def instance_cursor(instance, database: Optional[str] = None):
    """目标实例的 cursor 上下文管理器。失败时抛 DbConnectError。"""
    conn = None
    try:
        conn = _connect_instance(instance, database)
        cur = conn.cursor()
        try:
            yield cur
        finally:
            cur.close()
    except pymysql.MySQLError as exc:
        logger.warning(
            "gh-ost precheck connect failed: instance=%s err=%s",
            instance.instance_name, exc,
        )
        raise DbConnectError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "gh-ost precheck unexpected: instance=%s err=%s",
            instance.instance_name, exc,
        )
        raise DbConnectError(str(exc)) from exc
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def fetch_one(cur, sql: str, params: Optional[Tuple] = None) -> Optional[dict]:
    cur.execute(sql, params or ())
    row = cur.fetchone()
    return row


# ===========================================================================
# DBA-bug 54: 落点身份探测 (只读)
# ===========================================================================
def _connect_server(instance):
    """连目标 MySQL 实例, **不指定 database**。

    落点身份探测专用 —— 有些 instance 配的 db_name 在目标库上不存在,
    带 database 连会直接失败, 但身份探测只需要 server 级信息。
    """
    user, password, (host, port) = _get_creds(instance)
    return pymysql.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        connect_timeout=5,
        autocommit=True,
        charset="utf8mb4",
        cursorclass=DictCursor,
    )


# ===========================================================================
def _row_get(row, *names):
    """从一行结果里按候选列名依次取值。

    MySQL 8.0 用 ``Replica_*`` / ``Source_*`` 列名, 5.7 用 ``Slave_*`` / ``Master_*``,
    两套都要认 (110 prod 是 5.7, 134 dev 是 8.0)。
    """
    for name in names:
        if name in row and row[name] is not None:
            return row[name]
    return None


def _as_running(value) -> bool:
    """复制线程状态列的取值是 'Yes' / 'No' 字符串。"""
    return str(value or "").strip().lower() == "yes"


def _collect_replica_channels(cur) -> Tuple[List[Dict], str]:
    """采集**所有**复制通道的状态 (只读)。

    8.0 一个实例可以有多个通道 (``group_replication_applier`` 等), 5.7 是单通道,
    所以必须 ``fetchall()`` 全量遍历 —— 只看第一行会漏掉 InnoDB Cluster 那种
    真正在跑的 group replication 通道。

    Returns:
        (channels, error)
        channels: [{"channel": str, "io_running": bool, "sql_running": bool, "source_host": str}]
        error: 两条 SHOW 都失败时的错误信息 (一般是权限不足)
    """
    errors = []
    for stmt in ("SHOW REPLICA STATUS", "SHOW SLAVE STATUS"):
        try:
            cur.execute(stmt)
            rows = cur.fetchall() or []
        except Exception as exc:  # noqa: BLE001
            errors.append(str(exc))
            continue
        channels = []
        for row in rows:
            channels.append(
                {
                    "channel": str(_row_get(row, "Channel_Name", "Connection_name") or ""),
                    "io_running": _as_running(
                        _row_get(row, "Replica_IO_Running", "Slave_IO_Running")
                    ),
                    "sql_running": _as_running(
                        _row_get(row, "Replica_SQL_Running", "Slave_SQL_Running")
                    ),
                    "source_host": str(_row_get(row, "Source_Host", "Master_Host") or ""),
                }
            )
        return channels, ""
    return [], " | ".join(errors)


def detect_target_identity(instance) -> dict:
    """探测实例落点的真实身份 (只读, 不写任何数据)。

    ## CUSTOM-MODIFIED: DBA-bug 54 @ 2026-11-10 @ mavis
    ## 关联: docs/changelogs/2026-11-10_dba-bug-54-ghost-proxy-port-to-replica.md
    ##
    ## CUSTOM-MODIFIED: DBA-bug 57 采集复制线程状态 @ 2026-11-10 @ mavis
    ## 关联: docs/changelogs/2026-11-10_dba-bug-57-writable-node-misjudged-as-replica.md
    ##
    ## DBA-bug 57: 「配了复制关系」和「复制线程真的在跑」是两件事。
    ## 生产实测 (172.20.2.9 InnoDB Cluster):
    ##     cluster1 (172.20.2.205) @@read_only=0  <- 写入节点, 但残留着一条
    ##         2025-03-30 就断了的异步复制通道 (Slave_IO_Running=No / Slave_SQL_Running=No)
    ## 老代码只看「有没有复制通道」-> 把写入节点当成副本 -> 预检报
    ## 「目标实例落点是只读副本」-> DBA 完全看不懂 (wf#5081)。
    ## 现在把三件事分开采集: 配了通道 / IO 线程在跑 / SQL 线程在跑。

    为什么需要: MySQL 群 (proxy / 端口转发) 场景下, instance 配的 host:port 与
    MySQL 报的 ``@@port`` 指向的**可能是不同后端** —— 实测 172.20.2.20 上
    ``:6446`` = master(logisticsdbm), ``:3306`` = 只读 replica(logisticsdbs)。
    只看端口号判断不出落点身份, 必须读 server 级变量。

    Returns:
        {
            "ok": bool,                # 探测是否成功
            "error": str,              # 失败原因 (ok=False 时)
            "hostname": str,           # @@hostname
            "server_uuid": str,
            "read_only": bool,         # @@read_only
            "super_read_only": bool,   # @@super_read_only
            "is_replica": bool,        # 配了复制关系 (通道存在, **不代表线程在跑**)
            "master_host": str,        # 复制源主机名 (群内部名, 外部常解析不了)
            "replica_channels": list,  # 每个通道明细
            "replica_io_running": bool,    # 任一通道 IO 线程在跑
            "replica_sql_running": bool,   # 任一通道 SQL 线程在跑
            "replicating": bool,           # 复制线程真的在跑 (真副本)
            "stale_replica_config": bool,  # 配了通道但线程没跑 (残留配置)
            "replica_probe_error": str,    # 复制状态探测失败原因 (一般是权限不足)
        }
    """
    result = {
        "ok": False,
        "error": "",
        "hostname": "",
        "server_uuid": "",
        "read_only": None,
        "super_read_only": None,
        "is_replica": False,
        "master_host": "",
        "replica_channels": [],
        "replica_io_running": False,
        "replica_sql_running": False,
        "replicating": False,
        "stale_replica_config": False,
        "replica_probe_error": "",
    }
    conn = None
    try:
        conn = _connect_server(instance)
        with conn.cursor() as cur:
            # 安全的一组 (所有 5.7+ 都有)
            cur.execute(
                "SELECT @@hostname AS hostname, @@server_uuid AS server_uuid, "
                "@@read_only AS read_only"
            )
            row = cur.fetchone() or {}
            result["hostname"] = str(row.get("hostname") or "")
            result["server_uuid"] = str(row.get("server_uuid") or "")
            result["read_only"] = bool(row.get("read_only"))

            # @@super_read_only 是 5.7.8+ 才有的全局只读开关, 老版本单独试
            try:
                cur.execute("SELECT @@super_read_only AS super_read_only")
                srow = cur.fetchone() or {}
                result["super_read_only"] = bool(srow.get("super_read_only"))
            except Exception:  # noqa: BLE001
                result["super_read_only"] = None

            # 复制关系: 8.0.22+ 有 SHOW REPLICA STATUS (列名 Source_Host),
            # 老版本只有 SHOW SLAVE STATUS (列名 Master_Host)
            channels, rep_err = _collect_replica_channels(cur)
            result["replica_probe_error"] = rep_err
            result["replica_channels"] = channels
            result["is_replica"] = bool(channels)
            result["replica_io_running"] = any(c["io_running"] for c in channels)
            result["replica_sql_running"] = any(c["sql_running"] for c in channels)
            result["replicating"] = bool(
                result["replica_io_running"] or result["replica_sql_running"]
            )
            # 残留复制配置: 通道还在, 但复制线程没在跑 (DBA-bug 57 的写入节点就是这种)
            result["stale_replica_config"] = bool(channels) and not result["replicating"]
            if channels:
                result["master_host"] = channels[0].get("source_host") or ""

        result["ok"] = True
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
        logger.warning(
            "detect_target_identity 失败 instance=%s err=%s",
            getattr(instance, "instance_name", "?"), exc,
        )
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass
    return result


def fetch_all(cur, sql: str, params: Optional[Tuple] = None) -> list:
    cur.execute(sql, params or ())
    return list(cur.fetchall())

