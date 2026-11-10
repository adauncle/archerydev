# -*- coding: utf-8 -*-
"""DBA-bug 57 回归测试: 可写的主库/写入节点被误判成「只读副本」。

关联: docs/changelogs/2026-11-10_dba-bug-57-writable-node-misjudged-as-replica.md

背景 (110 prod 实战, 11/10):
    wf#5081「24058_【ETC】产品配置V1.0」提交到 instance 5
    「prod core for etc变更」172.20.2.9:6446 —— 这是 **InnoDB Cluster 的写入端口**
    (读端口是 6447), 落点是 cluster1 (172.20.2.205)。

    预检第 6 关却报:
        目标实例落点是只读副本（@@hostname=cluster1、该实例是复制副本、复制源=172.20.2.207:6446），
        DDL 必须打在 master 上

    DBA 完全看不懂: **cluster1 是写入节点, @@read_only=0**。
    它只是残留着一条 2025-03-30 就断了的异步复制通道:
        Slave_IO_Running=No / Slave_SQL_Running=No
        Last_IO_Error: master and slave have equal MySQL server ids

    真因: 老代码把「配了复制关系」直接等同于「落点是副本」。

核心覆盖:
1. detect_target_identity: 采集全部通道 (fetchall), 区分「配了通道 / 线程在跑 / 残留配置」
2. 残留复制配置 + 落点可写 -> **放行** (★ bug 57 正题, 写入节点必须能提工单)
3. 真复制 (线程在跑) + 落点可写 -> 放行, 但提示复制状态
4. 落点不可写 (read_only / super_read_only) -> 仍然拦截, 消息直指真因
5. 8.0 多通道 (group_replication_applier) 全部遍历 —— 旧 fetchone 逻辑会漏
6. 5.7 列名 (Slave_IO_Running / Master_Host) 兼容
7. 复制状态探测无权限 -> 不崩, 不误拦
"""
from types import SimpleNamespace

import pytest

from sql.extensions.ddl_gh_ost.services import db as db_svc
from sql.extensions.ddl_gh_ost.services import precheck as precheck_svc

pytestmark = pytest.mark.django_db


# ===========================================================================
# fake: 支持一次返回多行 (8.0 多通道) / 抛错 (无权限)
# ===========================================================================
class _FakeCursor:
    def __init__(self, responses):
        self.responses = responses
        self._row = None

    def execute(self, sql, params=None):
        key = " ".join(str(sql).split()).upper()
        self._row = None
        for frag, val in self.responses.items():
            if frag in key:
                if isinstance(val, Exception):
                    raise val
                self._row = val
                return
        self._row = None

    def fetchone(self):
        if isinstance(self._row, list):
            return self._row[0] if self._row else None
        return self._row

    def fetchall(self):
        if self._row is None:
            return []
        if isinstance(self._row, list):
            return list(self._row)
        return [self._row]

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeConn:
    def __init__(self, responses):
        self.responses = responses
        self.closed = False

    def cursor(self):
        return _FakeCursor(self.responses)

    def close(self):
        self.closed = True


def _fake_instance(host="172.20.2.9", port=6446, user="u", password="p"):
    inst = SimpleNamespace(
        instance_name="prod core for etc变更",
        host=host,
        port=port,
        db_name="etc",
        type="master",
    )
    inst.get_username_password = lambda: (user, password)
    return inst


def _base_resp(hostname="cluster1", read_only=0, super_read_only=0):
    return {
        "SELECT @@HOSTNAME": {
            "hostname": hostname,
            "server_uuid": "aaaa1111",
            "read_only": read_only,
        },
        "SELECT @@SUPER_READ_ONLY": {"super_read_only": super_read_only},
    }


# 110 prod cluster1 真实拓扑: 通道还在, 但 2025-03-30 就断了 (线程全 No)
STALE_RESP = dict(
    _base_resp(),
    **{
        "SHOW REPLICA STATUS": {
            "Source_Host": "172.20.2.207",
            "Source_Port": 6446,
            "Replica_IO_Running": "No",
            "Replica_SQL_Running": "No",
        },
        "SHOW SLAVE STATUS": None,
    },
)

# 真副本: 线程在跑 (5.7 列名)
LIVE_SLAVE_RESP = dict(
    _base_resp(hostname="logisticsdbs", read_only=1, super_read_only=1),
    **{
        "SHOW REPLICA STATUS": Exception("Unknown statement"),
        "SHOW SLAVE STATUS": {
            "Master_Host": "logisticsdbm",
            "Slave_IO_Running": "Yes",
            "Slave_SQL_Running": "Yes",
        },
    },
)

# 8.0 多通道: 一条断掉的 + group_replication_applier 在跑
MULTI_CHANNEL_RESP = dict(
    _base_resp(),
    **{
        "SHOW REPLICA STATUS": [
            {
                "Channel_Name": "channel_a",
                "Source_Host": "172.20.2.207",
                "Replica_IO_Running": "No",
                "Replica_SQL_Running": "No",
            },
            {
                "Channel_Name": "group_replication_applier",
                "Source_Host": "",
                "Replica_IO_Running": "Yes",
                "Replica_SQL_Running": "Yes",
            },
        ],
        "SHOW SLAVE STATUS": None,
    },
)

NO_PRIV_RESP = dict(
    _base_resp(),
    **{
        "SHOW REPLICA STATUS": Exception(
            "Access denied; you need (at least one of) the REPLICATION CLIENT "
            "privilege(s) for this operation"
        ),
        "SHOW SLAVE STATUS": Exception("Access denied"),
    },
)

NO_REPLICA_RESP = dict(
    _base_resp(),
    **{"SHOW REPLICA STATUS": None, "SHOW SLAVE STATUS": None},
)


def _detect(monkeypatch, responses):
    monkeypatch.setattr(db_svc, "_connect_server", lambda inst: _FakeConn(responses))
    return db_svc.detect_target_identity(_fake_instance())


# ===========================================================================
# 1. 采集: 把「配了通道」/「线程在跑」/「残留配置」三件事分开
# ===========================================================================
def test_detect_stale_replica_config(monkeypatch):
    """残留复制配置: 通道在, 线程没跑。"""
    ident = _detect(monkeypatch, STALE_RESP)
    assert ident["ok"] is True
    assert ident["read_only"] is False
    assert ident["is_replica"] is True, "配了复制通道 -> is_replica=True"
    assert ident["replica_io_running"] is False
    assert ident["replica_sql_running"] is False
    assert ident["replicating"] is False, "线程没跑 -> 不是真副本"
    assert ident["stale_replica_config"] is True
    assert ident["master_host"] == "172.20.2.207"


def test_detect_live_replication(monkeypatch):
    """真副本: 线程在跑。"""
    ident = _detect(monkeypatch, LIVE_SLAVE_RESP)
    assert ident["read_only"] is True
    assert ident["replicating"] is True
    assert ident["replica_io_running"] is True
    assert ident["replica_sql_running"] is True
    assert ident["stale_replica_config"] is False
    assert ident["master_host"] == "logisticsdbm", "5.7 的 Master_Host 列名要认"


def test_detect_multi_channel_any_running(monkeypatch):
    """★ 8.0 多通道: 必须全部遍历, 不能只看第一行 (旧 fetchone 会漏)。"""
    ident = _detect(monkeypatch, MULTI_CHANNEL_RESP)
    assert len(ident["replica_channels"]) == 2
    assert ident["replica_io_running"] is True, "第 2 个通道在跑也算在跑"
    assert ident["replicating"] is True
    assert ident["stale_replica_config"] is False


def test_detect_no_replica_config(monkeypatch):
    """普通独立主库: 什么都没配。"""
    ident = _detect(monkeypatch, NO_REPLICA_RESP)
    assert ident["is_replica"] is False
    assert ident["replicating"] is False
    assert ident["stale_replica_config"] is False
    assert ident["master_host"] == ""


def test_detect_probe_without_privilege(monkeypatch):
    """复制状态探测没权限 -> 不能崩, 也不能当成「是副本」。"""
    ident = _detect(monkeypatch, NO_PRIV_RESP)
    assert ident["ok"] is True, "探测复制状态失败不影响整体探测"
    assert ident["replica_channels"] == []
    assert ident["is_replica"] is False
    assert "REPLICATION CLIENT" in ident["replica_probe_error"]


# ===========================================================================
# 2~4. 第 6 关判据: 只拦「落点不可写」
# ===========================================================================
def test_check_passes_on_writable_node_with_stale_replica(monkeypatch):
    """★ bug 57 正题: 写入节点 + 残留复制配置 -> 必须放行。"""
    ident = _detect(monkeypatch, STALE_RESP)
    monkeypatch.setattr(db_svc, "detect_target_identity", lambda inst: ident)
    res = precheck_svc.check_target_readonly(_fake_instance(), "etc")
    assert res["passed"] is True, "写入节点不能被判成只读副本"
    assert res["name"] == "target_readonly"
    assert "只读副本" not in res["message"]
    assert "cluster1" in res["message"]
    assert "残留复制配置" in res["message"], "残留配置要提示出来, 但不拦"


def test_check_passes_on_writable_node_with_live_replication(monkeypatch):
    """落点可写 + 复制线程在跑 -> 按实例配置执行, 只提示。"""
    ident = dict(_detect(monkeypatch, LIVE_SLAVE_RESP))
    ident["read_only"] = False
    ident["super_read_only"] = False
    monkeypatch.setattr(db_svc, "detect_target_identity", lambda inst: ident)
    res = precheck_svc.check_target_readonly(_fake_instance(), "etc")
    assert res["passed"] is True
    assert "只读副本" not in res["message"]
    assert "复制线程正在运行" in res["message"]


def test_check_fails_on_readonly_node(monkeypatch):
    """落点不可写 -> 仍然拦, 消息要直指真因。"""
    ident = dict(_detect(monkeypatch, NO_REPLICA_RESP))
    ident["read_only"] = True
    ident["super_read_only"] = True
    monkeypatch.setattr(db_svc, "detect_target_identity", lambda inst: ident)
    res = precheck_svc.check_target_readonly(_fake_instance(), "etc")
    assert res["passed"] is False
    assert "只读" in res["message"]
    assert "cluster1" in res["message"]


def test_check_fails_on_readonly_replica(monkeypatch):
    """真只读副本 -> 拦, 消息指向 master 入口。"""
    ident = _detect(monkeypatch, LIVE_SLAVE_RESP)
    monkeypatch.setattr(db_svc, "detect_target_identity", lambda inst: ident)
    res = precheck_svc.check_target_readonly(_fake_instance(), "etc")
    assert res["passed"] is False
    assert "只读副本" in res["message"]
    assert "logisticsdbs" in res["message"]
    assert "master" in res["message"]
    assert "no such host" not in res["message"]
