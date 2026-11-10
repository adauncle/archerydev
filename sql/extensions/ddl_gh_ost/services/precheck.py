"""
gh-ost 预检查 5 道关 —— 只读不写，全部通过才允许执行。

设计参考：docs/designs/2026-08-05_gh-ost-product-design.html §5 + §9

返回值结构（统一）：
    {
        "name": "binlog_format",
        "passed": True/False,
        "evidence": {...},        # 原始检测数据，便于排错
        "message": "通过原因 or 失败原因",
    }
"""

import logging
import os
import re
import shutil
import subprocess
from typing import Dict, List, Optional

import sqlparse
from sqlparse.sql import Statement
from sqlparse.tokens import Keyword, DDL

from .db import DbConnectError, fetch_all, fetch_one, instance_cursor

logger = logging.getLogger("default")

# ===== 阈值常量（写在 .env 里更灵活，alpha 先硬编码） =====
DISK_HEADROOM_RATIO = 1.2  # 磁盘剩余 ≥ 1.2 × 表大小
TABLE_SIZE_FLOOR_BYTES = 1 * 1024 * 1024 * 1024  # 1GB 以下的表建议走传统 ALTER
SUPPORTED_ENGINES = {"InnoDB"}  # gh-ost 仅支持 InnoDB（MyISAM 会转 InnoDB 但不推荐）
## CUSTOM-MODIFIED: 8/24 修正 gh-ost precheck 过度限制 @ 2026-08-24 @ mavis
## 关联: docs/changelogs/2026-08-24_gh-ost-precheck-fix-overblocking.md
## 根因 (8/24): 之前 FORBIDDEN_ALTER_OPERATIONS 包含 "DROP",
##             误以为 gh-ost 不支持 DROP COLUMN, 但 gh-ost 1.1.x 官方明确支持
##             (https://github.com/github/gh-ost/blob/master/doc/requirements-and-limitations.md
##              limitations 列表无 DROP, gh-ost 实际就是为 ADD/DROP/MODIFY 设计的)
## 改法: FORBIDDEN_ALTER_OPERATIONS 移除 "DROP", 仅保留 RENAME / TRUNCATE
##       业务 RD 提交 `ALTER TABLE t DROP COLUMN c` 也能走 gh-ost 流程
FORBIDDEN_ALTER_OPERATIONS = (
    "RENAME",  # ALTER TABLE ... RENAME TO, gh-ost 不支持
    "TRUNCATE",  # TRUNCATE TABLE 不是 ALTER, 不该走 gh-ost
    # 8/24 移除 "DROP": gh-ost 官方支持 DROP COLUMN / DROP INDEX
    # 改主键：gh-ost 1.1.x 已支持，但 alpha 先禁
    # 改索引类型 / 全文索引：gh-ost 不支持
    # 外键约束：gh-ost 不支持 + 引用的其他表同步问题
)


# ===========================================================================
# 关 1: binlog_format 必须 ROW
# ===========================================================================
def check_binlog_format(instance, db_name: str) -> Dict:
    name = "binlog_format"
    try:
        with instance_cursor(instance, db_name) as cur:
            row = fetch_one(cur, "SHOW VARIABLES LIKE 'binlog_format'")
            if not row:
                return _fail(name, "无法读取 binlog_format 变量", {})
            value = (row.get("Value") or row.get("value") or "").upper()
            if value == "ROW":
                return _pass(name, f"binlog_format=ROW ✓", {"value": value})
            return _fail(
                name,
                f"binlog_format={value}，gh-ost 仅支持 ROW，请联系 DBA 调整",
                {"value": value},
            )
    except DbConnectError as exc:
        return _fail(name, f"数据库连接失败：{exc}", {})
    except Exception as exc:  # noqa: BLE001
        logger.exception("check_binlog_format 异常")
        return _fail(name, f"检查异常：{exc}", {})


# ===========================================================================
# 关 2: 磁盘剩余 ≥ 1.2 × 表大小
# ===========================================================================
def check_disk_space(instance, db_name: str, table_size_bytes: int) -> Dict:
    name = "disk_space"
    try:
        with instance_cursor(instance, db_name) as cur:
            # 先看 datadir 在哪个磁盘分区
            row = fetch_one(cur, "SHOW VARIABLES LIKE 'datadir'")
            datadir = (row.get("Value") or row.get("value") or "").strip()
            if not datadir:
                return _fail(name, "无法读取 datadir 变量", {})

            # 在 Archery 服务器本地查 df（gh-ost 跑在 Archery 同机）
            # 兼容 Mac/Linux/Windows
            disk_free = _df_free_bytes(datadir)
            if disk_free is None or disk_free <= 0:
                # df 失败也不直接 fail（可能是网络盘 / 容器内 df 异常）
                return _pass(
                    name,
                    f"无法读取磁盘剩余（datadir={datadir}），跳过严格检查",
                    {"datadir": datadir, "disk_free": disk_free},
                )

            required = int(table_size_bytes * DISK_HEADROOM_RATIO)
            if disk_free >= required:
                return _pass(
                    name,
                    f"磁盘剩余 {disk_free//1024//1024} MB ≥ 1.2× 表大小 "
                    f"({required//1024//1024} MB)",
                    {
                        "datadir": datadir,
                        "disk_free_bytes": disk_free,
                        "table_size_bytes": table_size_bytes,
                        "required_bytes": required,
                    },
                )
            return _fail(
                name,
                f"磁盘剩余 {disk_free//1024//1024} MB < 1.2× 表大小 "
                f"({required//1024//1024} MB)，gh-ost 会生成影子表 + binlog，"
                f"建议清理磁盘或找 DBA 扩容",
                {
                    "datadir": datadir,
                    "disk_free_bytes": disk_free,
                    "table_size_bytes": table_size_bytes,
                    "required_bytes": required,
                },
            )
    except DbConnectError as exc:
        return _fail(name, f"数据库连接失败：{exc}", {})
    except Exception as exc:  # noqa: BLE001
        logger.exception("check_disk_space 异常")
        return _fail(name, f"检查异常：{exc}", {})


def _df_free_bytes(path: str) -> Optional[int]:
    """跨平台取磁盘剩余（字节）。失败返回 None。"""
    try:
        if os.name == "nt":
            # Windows：用 PowerShell
            # 取 path 所在盘符
            import string
            drive = path[:1].upper() if path[:1] in string.ascii_letters else "C"
            cmd = [
                "powershell", "-NoProfile", "-Command",
                f"(Get-PSDrive -Name '{drive}').Free",
            ]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            if r.returncode == 0 and r.stdout.strip().isdigit():
                return int(r.stdout.strip())
            return None
        # Linux/Mac：df -B1 <path> | tail -1
        r = subprocess.run(
            ["df", "-B1", path], capture_output=True, text=True, timeout=5,
        )
        if r.returncode != 0:
            return None
        line = r.stdout.strip().splitlines()[-1]
        parts = line.split()
        if len(parts) < 4:
            return None
        return int(parts[3])  # Available
    except Exception:  # noqa: BLE001
        return None


# ===========================================================================
# 关 3: 复制权限（REPLICATION SLAVE + REPLICATION CLIENT）
# ===========================================================================
def check_replication_privileges(instance, db_name: str) -> Dict:
    name = "replication_privileges"
    try:
        with instance_cursor(instance, db_name) as cur:
            rows = fetch_all(cur, "SHOW GRANTS")
            if not rows:
                return _fail(name, "无法读取当前账户权限", {})

            # mysql.connector dictionary=True 时列名是固定的，
            # 上游 SQL 形如 "Grants for archery@10.0.0.1"，列名以 mysql 版本而异
            grants_text = " ".join(
                " ".join(str(v) for v in r.values()) for r in rows
            ).upper()

            has_slave = "REPLICATION SLAVE" in grants_text
            has_client = "REPLICATION CLIENT" in grants_text
            has_all = "ALL PRIVILEGES" in grants_text or "GRANT ALL" in grants_text

            if (has_slave and has_client) or has_all:
                granted = "ALL PRIVILEGES" if has_all else (
                    "REPLICATION SLAVE + REPLICATION CLIENT"
                )
                return _pass(name, f"账户已有 {granted} ✓", {
                    "has_replication_slave": has_slave,
                    "has_replication_client": has_client,
                    "has_all": has_all,
                })

            missing = []
            if not has_slave:
                missing.append("REPLICATION SLAVE")
            if not has_client:
                missing.append("REPLICATION CLIENT")
            return _fail(
                name,
                f"账户缺少权限：{', '.join(missing)}，请联系 DBA grant",
                {
                    "has_replication_slave": has_slave,
                    "has_replication_client": has_client,
                    "has_all": has_all,
                },
            )
    except DbConnectError as exc:
        return _fail(name, f"数据库连接失败：{exc}", {})
    except Exception as exc:  # noqa: BLE001
        logger.exception("check_replication_privileges 异常")
        return _fail(name, f"检查异常：{exc}", {})


# ===========================================================================
# 关 4: SQL 是 ALTER TABLE，不改主键/索引/全文/外键
# ===========================================================================
## CUSTOM-MODIFIED: DBA-bug-9 check_alter_sql 扫所有 statement @ 2026-09-16 @ mavis
## 关联: docs/changelogs/2026-09-16_dba-bug-9-ghost-multi-statement.md
## 根因 (9/16 wf#4841): 旧版只检第一条 ALTER, 后续非 ALTER (CREATE/INSERT/UPDATE/DELETE) 被忽略
## 改法: 扫所有 statement, 含非 ALTER → reject (业务方拆单); 多 ALTER → 通过 (每个 ALTER 一个 task)
def check_alter_sql(sql_content: str) -> Dict:
    name = "alter_sql"
    try:
        # 取所有非空语句
        statements = [s for s in sqlparse.split(sql_content) if s.strip()]
        if not statements:
            return _fail(name, "SQL 内容为空", {})

        # DBA-bug-9: 检查每一条都是 ALTER (允许 USE 跳过; 其他 reject)
        non_alter_types = []
        first_alter = None
        for idx, raw_stmt in enumerate(statements):
            stmt_text = raw_stmt.strip()
            parsed = sqlparse.parse(stmt_text)
            if not parsed:
                return _fail(name, f"第 {idx + 1} 条 SQL 解析失败", {"sql_head": stmt_text[:200]})
            stmt: Statement = parsed[0]
            first_token = stmt.token_first(skip_cm=True)
            stmt_type = (first_token.normalized.upper() if first_token else "")

            if stmt_type == "USE":
                continue  # USE db 是切换 schema, 不算 DDL
            if stmt_type != "ALTER":
                non_alter_types.append((idx + 1, stmt_type or "未知"))
                continue
            if first_alter is None:
                first_alter = (idx, stmt_text, stmt)

        if non_alter_types:
            types_str = ", ".join(f"第{i}条:{t}" for i, t in non_alter_types[:3])
            more = "..." if len(non_alter_types) > 3 else ""
            return _fail(
                name,
                f"gh-ost 仅支持 ALTER TABLE, 工单含非 ALTER 语句 ({types_str}{more});"
                f"请拆分工单 (CREATE/INSERT/UPDATE/DELETE 单独提交)",
                {"non_alter_types": non_alter_types},
            )

        if first_alter is None:
            return _fail(name, "未找到 ALTER TABLE 语句", {})

        # first_alter = (idx, stmt_text, parsed_stmt)
        idx, first, _ = first_alter

        # 检查是否带 RENAME TO / TRUNCATE
        ## CUSTOM-MODIFIED: 8/24 移除 "DROP " 关键词检查 @ 2026-08-24 @ mavis
        ## 关联: docs/changelogs/2026-08-24_gh-ost-precheck-fix-overblocking.md
        ## 根因: gh-ost 1.1.x 官方支持 DROP COLUMN / DROP INDEX, 之前的 substring 匹配
        ##       "DROP " 会误禁 DROP COLUMN 工单, 业务 RD 没法走 gh-ost 流程
        ## 改法: 只禁 RENAME TO / TRUNCATE, DROP 允许
        for keyword in ("RENAME TO", "TRUNCATE"):  # 不带尾空格, 避免 "TRUNCATE;" 这种边界 case 漏报
            if keyword in first.upper():
                return _fail(
                    name,
                    f"检测到禁用操作 {keyword.strip()}，gh-ost 不支持",
                    {"forbidden": keyword.strip(), "sql_head": first[:200]},
                )

        # 检查是否改主键 / 全文索引 / 外键
        upper = first.upper()
        forbidden_markers = [
            ("PRIMARY KEY", "改主键（gh-ost 1.1.x 不支持 DROP/ADD PRIMARY KEY）"),
            ("FULLTEXT", "全文索引（gh-ost 不支持）"),
            ("FOREIGN KEY", "外键约束（gh-ost 不支持 + 引用此表的其他表会同步问题）"),
        ]
        # 例外：COMMENT / COLUMN ADD 后的字面量出现 "FOREIGN" 也算违规
        # 简单做法：直接匹配关键词（误判风险低，真误判 DBA 可绕过）
        for marker, reason in forbidden_markers:
            if marker in upper:
                return _fail(
                    name,
                    f"检测到 {reason}",
                    {"marker": marker, "sql_head": first[:200]},
                )

        return _pass(
            name,
            f"ALTER 语句符合 gh-ost 要求 (含 {len(statements)} 条, USE 跳过) ✓",
            {"sql_count": len(statements), "sql_head": first[:200]},
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("check_alter_sql 异常")
        return _fail(name, f"检查异常：{exc}", {})


# ===========================================================================
# 关 5: 表类型（非分区表、非临时表、ENGINE 是 InnoDB）
# ===========================================================================
def check_table_type(instance, db_name: str, table_name: str) -> Dict:
    name = "table_type"
    try:
        with instance_cursor(instance, db_name) as cur:
            row = fetch_one(
                cur,
                "SELECT ENGINE, CREATE_OPTIONS "
                "FROM INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s",
                (db_name, table_name),
            )
            if not row:
                return _fail(
                    name, f"表 {db_name}.{table_name} 不存在", {},
                )

            # 标准化列名（MySQL 8.0 列名大写）
            engine = ""
            create_options = ""
            for k, v in row.items():
                kk = (k or "").lower()
                if kk == "engine":
                    engine = (v or "").upper()
                elif kk == "create_options":
                    create_options = (v or "")

            # 分区表判定：CREATE_OPTIONS 含 "partitioned"（MySQL 5.7+）
            if "partitioned" in create_options.lower():
                return _fail(
                    name,
                    "表是分区表，gh-ost 不支持",
                    {"create_options": create_options, "row": row},
                )

            if not engine:
                return _fail(name, "无法读取表的 ENGINE", {"row": row})

            if engine.upper() not in {e.upper() for e in SUPPORTED_ENGINES}:
                return _fail(
                    name,
                    f"表 ENGINE={engine}，gh-ost 仅支持 InnoDB（MyISAM 转 InnoDB 不推荐）",
                    {"engine": engine, "row": row},
                )

            return _pass(
                name,
                f"表类型符合 gh-ost 要求（ENGINE={engine}）✓",
                {"engine": engine, "row": row},
            )
    except DbConnectError as exc:
        return _fail(name, f"数据库连接失败：{exc}", {})
    except Exception as exc:  # noqa: BLE001
        logger.exception("check_table_type 异常")
        return _fail(name, f"检查异常：{exc}", {})


# ===========================================================================
# 关 6: 落点必须是可写节点 (不能是只读副本)
# ===========================================================================
## CUSTOM-MODIFIED: DBA-bug 54 新增第 6 关 @ 2026-11-10 @ mavis
## 关联: docs/changelogs/2026-11-10_dba-bug-54-ghost-proxy-port-to-replica.md
## 业务: 11/10 生产故障 wf#5059 task #62 —— gh-ost 报 "no such host" (解析群内部名
##       logisticsdbm 失败), 业务方/DBA 完全看不出真因。真因是连接落到了**只读副本**:
##       instance 配 172.20.2.20:6446 (master 入口), 但旧代码把端口换成 @@port(3306)
##       -> 掉到只读 replica -> gh-ost 递归找 master -> DNS 解析不了 -> FATAL。
##       端口决策已修 (DBA-bug 54 db.py), 但**再加一道关**: 落点不对就直接拦下来,
##       报错直指真因, 不再让用户去猜 DNS。
##
## CUSTOM-MODIFIED: DBA-bug 57 判据收紧为「落点不可写」 @ 2026-11-10 @ mavis
## 关联: docs/changelogs/2026-11-10_dba-bug-57-writable-node-misjudged-as-replica.md
## 业务: 11/10 wf#5081「24058_【ETC】产品配置V1.0」instance 5 (172.20.2.9:6446,
##       InnoDB Cluster 写入端口) 被报「目标实例落点是只读副本（……）」—— 可那台
##       cluster1 @@read_only=0, **是写入节点**。它只是残留着一条 2025-03-30 就断了
##       的异步复制通道 (Slave_IO_Running=No / Slave_SQL_Running=No)。
## 结论: 「配了复制关系」≠「复制线程在跑」≠「落点是只读副本」。
## 本关现在只拦**落点确实不可写** (@@read_only=1 / @@super_read_only=1) —— 那是
## gh-ost 建不出影子表的硬事实; 复制拓扑状态降级成**提示信息**, 不再拦工单。
## (134 dev 实测: 可写节点 + 残留复制配置 -> gh-ost 正常跑完 exit 0, 索引落地)
def check_target_readonly(instance, db_name: str) -> Dict:
    """落点身份检查: 目标必须可写。

    只读副本 / 只读实例上 gh-ost 建不了影子表 (super_read_only), 必须在预检阶段拦下。
    复制关系只作提示: 配置了写入节点的实例, 按实例配置和工单提交的实例执行。
    """
    name = "target_readonly"
    try:
        from .db import detect_target_identity

        ident = detect_target_identity(instance)
    except Exception as exc:  # noqa: BLE001
        logger.exception("check_target_readonly 异常")
        return _fail(name, f"检查异常：{exc}", {})

    if not ident.get("ok"):
        return _fail(
            name,
            f"无法探测目标实例身份：{ident.get('error') or '连接失败'}",
            ident,
        )

    read_only = bool(ident.get("read_only"))
    super_read_only = bool(ident.get("super_read_only"))
    is_replica = bool(ident.get("is_replica"))
    replicating = bool(ident.get("replicating"))
    stale_replica_config = bool(ident.get("stale_replica_config"))
    hostname = ident.get("hostname") or ""

    # ★ DBA-bug 57: 判据只看「落点能不能写」—— 不能写, DDL 就打不上去 (硬事实)。
    if read_only or super_read_only:
        detail = []
        if hostname:
            detail.append(f"@@hostname={hostname}")
        if super_read_only:
            detail.append("@@super_read_only=1")
        elif read_only:
            detail.append("@@read_only=1")
        if is_replica:
            detail.append("该实例是复制副本")
        if ident.get("master_host"):
            detail.append(f"复制源={ident['master_host']}")
        if is_replica:
            message = (
                "目标实例落点是只读副本（{}），DDL 必须打在 master 上；"
                "gh-ost 无法在只读副本上建影子表。"
                "请检查 Archery 实例配置的主机/端口是否指向 master 入口"
                "（MySQL 群场景下，同一 IP 的不同端口可能指向不同后端）。"
            )
        else:
            message = (
                "目标实例落点是只读实例（{}），DDL 必须在可写节点上执行；"
                "gh-ost 无法在只读实例上建影子表。"
                "请检查 Archery 实例配置的主机/端口是否指向写入节点入口"
                "（MySQL 群 / Router 场景下，写端口与只读端口是不同端口）。"
            )
        return _fail(name, message.format("、".join(detail)), ident)

    # 落点可写 —— 按实例配置和工单提交的实例执行, 复制拓扑状态只作提示。
    notes = []
    if stale_replica_config:
        notes.append("检测到残留复制配置（复制线程未运行），不影响 DDL")
    elif replicating:
        notes.append("检测到复制线程正在运行，落点可写")

    message = "目标实例是可写节点（@@hostname={}，@@read_only=0）✓ 按实例配置执行".format(
        hostname or "?"
    )
    if notes:
        message += "（{}）".format("；".join(notes))

    return _pass(name, message, ident)


# ===========================================================================
# 编排：跑全部预检查 + 返回报告
# ===========================================================================
def run_all_prechecks(workflow, instance, db_name: str, table_name: str,
                      alter_sql: str) -> Dict:
    """跑全部预检查，返回整体报告。

    返回：
        {
            "passed": True/False,
            "checks": [<单条结果>...],
            "summary": "...",
            "table_size_bytes": int,        # 顺手存表大小给进度估算
        }
    """
    checks: List[Dict] = []

    # 先拿表大小（关 2 要用）
    table_size = 0
    try:
        with instance_cursor(instance, db_name) as cur:
            size_row = fetch_one(
                cur,
                "SELECT DATA_LENGTH + INDEX_LENGTH AS size_bytes "
                "FROM INFORMATION_SCHEMA.TABLES "
                "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s",
                (db_name, table_name),
            )
            if size_row:
                for v in size_row.values():
                    if isinstance(v, (int, float)):
                        table_size = int(v)
                        break
    except Exception:  # noqa: BLE001
        logger.warning("get table size failed", exc_info=True)

    checks.append(check_binlog_format(instance, db_name))
    checks.append(check_disk_space(instance, db_name, table_size))
    checks.append(check_replication_privileges(instance, db_name))
    checks.append(check_alter_sql(alter_sql))
    checks.append(check_table_type(instance, db_name, table_name))
    ## CUSTOM-MODIFIED: DBA-bug 54 加第 6 关 (落点只读副本拦截) @ 2026-11-10 @ mavis
    checks.append(check_target_readonly(instance, db_name))

    passed = all(c["passed"] for c in checks)
    failed = [c for c in checks if not c["passed"]]
    total = len(checks)
    ok_count = total - len(failed)

    ## CUSTOM-MODIFIED: DBA-bug 54 summary 动态化 (原来写死 5/5) @ 2026-11-10 @ mavis
    if passed:
        summary = f"{ok_count}/{total} 通过（表大小 {table_size//1024//1024} MB）"
    else:
        names = "、".join(c["name"] for c in failed)
        summary = f"未通过：{names}（{len(failed)}/{total} 失败）"

    return {
        "passed": passed,
        "checks": checks,
        "summary": summary,
        "table_size_bytes": table_size,
    }


# ===== 内部辅助 =====
def _pass(name: str, message: str, evidence: Dict) -> Dict:
    return {"name": name, "passed": True, "message": message, "evidence": evidence}


def _fail(name: str, message: str, evidence: Dict) -> Dict:
    return {"name": name, "passed": False, "message": message, "evidence": evidence}
