"""DDL 跨库同步 R2 一键配差集计算

## CUSTOM-MODIFIED: v0.5.0-alpha R2 一键配 compute_diff @ 2026-09-01 @ mavis
设计参考: docs/designs/2026-09-01_ddl-sync-implementation-design.md §1.2

## CUSTOM-MODIFIED: Doris 目标库差集分支 @ 2026-11-20 @ mavis
关联: docs/changelogs/2026-11-20_ddl-sync-compute-diff-doris.md
"""

import logging
import pymysql
from typing import List

from ..models import DdlSyncPair

logger = logging.getLogger("default")


class ComputeDiffError(Exception):
    """差集计算失败"""
    pass


def _fetch_tables(instance, db_name: str) -> List[str]:
    """
    一次 SQL 拿所有表名, 性能预算 1589 张表 < 5s
    复用 8/12 实战 (information_schema.TABLES 一次 fetchall)
    """
    creds = instance.get_username_password()
    conn = pymysql.connect(
        host=instance.host,
        port=instance.port,
        user=creds[0],
        password=creds[1],
        db=db_name,
        charset="utf8mb4",
        connect_timeout=5,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT TABLE_NAME FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = %s AND TABLE_TYPE = 'BASE TABLE'",
                (db_name,),
            )
            tables = [row[0] for row in cur.fetchall()]
    finally:
        conn.close()
    return tables


def compute_diff(pair: DdlSyncPair) -> dict:
    """
    R2 一键配差集计算 - 扫业务库 + 历史库, 算 3 集合
    :return: {
        "whitelist": [str],  # 业务库 ∩ 历史库, 建议白名单 (要同步)
        "blacklist": [str],  # 业务库 - 历史库, 建议黑名单 (不同步)
        "orphans": [str],    # 历史库 - 业务库, 提示 DBA
        "source_count": int,  # 源库真实表数 (前端显示用)
        "target_count": int,  # 目标库真实表数 (前端显示用)
        "hint": str,          # 配置异常提示 (没有异常时为空串)
    }
    :raise ComputeDiffError (库连接失败 / 权限不足 / 库为空)
    """
    try:
        # 1. 扫源库 (业务库) + 目标库 (历史库)
        source_tables = _fetch_tables(pair.source_instance, pair.source_db)
        target_tables = _fetch_tables(pair.target_instance, pair.target_db)
    except Exception as e:
        raise ComputeDiffError(f"扫源/目标库失败: {e}")

    # 2. 算 3 集合
    ## CUSTOM-MODIFIED: Doris 目标库走映射规则算差集 @ 2026-11-20 @ mavis
    ## 关联: docs/changelogs/2026-11-20_ddl-sync-compute-diff-doris.md
    ## 根因: 下面那段纯表名字符串运算隐含「源库表名 == 目标库表名」的前提,
    ##       MySQL->MySQL 路线成立, Doris 路线**不成立** ——
    ##       Doris 目标表名是 ods_<库简称>_<源表名>_<后缀>, 跟源表名永远不相等,
    ##       => 交集恒为空 (建议白名单恒 0 张), 差集恒为全集 (建议黑名单 = 全部源表),
    ##       方向完全反了。Doris 分支改用 ods_<简称>_<表名>_<后缀> 规则求交。
    from .sync_trigger import _is_doris_pair
    if _is_doris_pair(pair):
        return _compute_diff_doris(pair, source_tables, target_tables)

    source_set = set(source_tables)
    target_set = set(target_tables)

    whitelist = sorted(source_set & target_set)  # 业务库 ∩ 历史库
    blacklist = sorted(source_set - target_set)  # 业务库 - 历史库
    orphans = sorted(target_set - source_set)    # 历史库 - 业务库

    logger.info(
        f"compute_diff pair={pair.id} ({pair.name}): "
        f"source={len(source_tables)} target={len(target_tables)} "
        f"whitelist={len(whitelist)} blacklist={len(blacklist)} orphans={len(orphans)}"
    )

    return {
        "whitelist": whitelist,
        "blacklist": blacklist,
        "orphans": orphans,
        "source_count": len(source_tables),
        "target_count": len(target_tables),
        "hint": "",
    }


def _compute_diff_doris(pair: DdlSyncPair, source_tables, target_tables) -> dict:
    """Doris 目标库的差集计算 —— 按 ods_<库简称>_<源表名>_<后缀> 映射算。

    ## CUSTOM-MODIFIED: Doris 分支 @ 2026-11-20 @ mavis
    ## 关联: docs/changelogs/2026-11-20_ddl-sync-compute-diff-doris.md
    ##
    ## 集合语义 (跟 MySQL 分支一一对应, 只是比较依据不同):
    ##   whitelist = 源表在 Doris **有对应表** -> 该同步
    ##   blacklist = 源表在 Doris **无对应表** -> 不同步
    ##   orphans   = **本库简称前缀下**、但源库无对应源表的 Doris 表 (真孤儿)
    ##
    ## 为什么 orphans 只算本库前缀下的:
    ##   生产 ods 库 334 张表横跨 12 个业务库 (accard 144 / user 50 / bill 29 / ...),
    ##   别的业务库的表跟这个库对没关系, 全算成「孤儿」是噪音。
    ##
    ## 映射规则**直接复用生产代码** _doris_target_candidates,
    ## 不另写一套推导 —— 保证「差集算出来的」和「真正同步时用的」是同一份规则。
    """
    from .sync_trigger import _doris_target_candidates

    source_set = set(source_tables)
    target_set = set(target_tables)

    whitelist = []
    blacklist = []
    claimed = set()
    for t in sorted(source_set):
        candidates, _reason = _doris_target_candidates(pair, t)
        found = [c for c in candidates if c in target_set]
        if found:
            whitelist.append(t)
            claimed.update(found)
        else:
            blacklist.append(t)

    # 孤儿 = 本库简称前缀下、但没有任何源表认领的 Doris 表
    prefix = (getattr(pair, "target_table_prefix", "") or "").strip()
    if prefix:
        own = {t for t in target_set if t.startswith("ods_%s_" % prefix)}
    else:
        own = set()
    orphans = sorted(own - claimed)

    hint = ""
    if not prefix:
        hint = (
            "库对没配「Doris 库简称」(target_table_prefix), 算不出 Doris 表名。"
            "请到「编辑库对」里填库简称 (如 accard / bill), 否则建议白名单会是空的。"
        )
    elif source_set and not whitelist:
        hint = (
            "按 ods_<简称>_<表名>_<后缀> 规则一张都没命中 —— 请检查「Doris 库简称」"
            "是否配对 (当前配的是 %r)。生产 ods 库实测的库简称有: accard / user / bill / "
            "wbar / agcy / wms / pay / factor / act / msg / cert / adv / plat。" % prefix
        )

    logger.info(
        f"compute_diff(Doris) pair={pair.id} ({pair.name}): prefix={prefix!r} "
        f"source={len(source_tables)} target={len(target_tables)} "
        f"whitelist={len(whitelist)} blacklist={len(blacklist)} orphans={len(orphans)}"
    )

    return {
        "whitelist": whitelist,
        "blacklist": blacklist,
        "orphans": orphans,
        "source_count": len(source_tables),
        "target_count": len(target_tables),
        "hint": hint,
    }
