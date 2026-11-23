"""DDL 跨库同步 R2 一键配事务

## CUSTOM-MODIFIED: v0.5.0-alpha R2 一键配 one_click_setup @ 2026-09-01 @ mavis
设计参考: docs/designs/2026-09-01_ddl-sync-implementation-design.md §1.2

## CUSTOM-MODIFIED: 加 mode 参数 (覆盖 / 增量) @ 2026-11-20 @ mavis
关联: docs/changelogs/2026-11-20_ddl-sync-one-click-overwrite-guard.md
"""

import logging
import time

from django.db import transaction

from ..models import DdlSyncPair, DdlSyncTable

logger = logging.getLogger("default")

MODE_OVERWRITE = "overwrite"
MODE_INCREMENTAL = "incremental"
VALID_MODES = (MODE_OVERWRITE, MODE_INCREMENTAL)


class OneClickSetupError(Exception):
    """一键配事务失败"""
    pass


def one_click_setup(
    pair: DdlSyncPair,
    accept_whitelist: list,
    accept_blacklist: list,
    mode: str = MODE_OVERWRITE,
) -> dict:
    """
    R2 一键配 - 事务内 DELETE + bulk_create
    性能预算 1589 张表 bulk_create < 15s (W1-D3 §4 性能预算)

    :param pair: 库对
    :param accept_whitelist: DBA 勾选的白名单表 (业务库 ∩ 历史库)
    :param accept_blacklist: DBA 勾选的黑名单表 (业务库 - 历史库)
    :param mode: MODE_OVERWRITE (默认, 覆盖现有配置) / MODE_INCREMENTAL (只 add 新表)
    :return: {
        "whitelist_count": int,  # 实际写入的白名单条数
        "blacklist_count": int,  # 实际写入的黑名单条数
        "skipped_count": int,    # 增量模式下已存在跳过的条数
        "deleted_count": int,    # 覆盖模式下删除的条数 (增量模式恒为 0)
        "mode": str,
        "duration_ms": int,
    }
    :raise OneClickSetupError (事务失败回滚 / mode 非法)
    """
    ## CUSTOM-MODIFIED: mode 参数 @ 2026-11-20 @ mavis
    ## 关联: docs/changelogs/2026-11-20_ddl-sync-one-click-overwrite-guard.md
    ## 根因: 弹窗里一直有个「增量添加 (保留现有, 只 add 新表)」的单选项,
    ##       但前端 JS 从来不读它、后端也没有 mode 参数 —— 不管选哪个都是覆盖。
    ##       界面上给了一个「非破坏性」选项, 实际行为却是破坏性的, 比没有更危险。
    if mode not in VALID_MODES:
        raise OneClickSetupError(
            "mode 只能是 %s, 当前: %s" % (" / ".join(VALID_MODES), mode))

    start_ts = time.time()

    # 去重但保序 (同一张表重复勾选不该触发 unique_together 冲突)
    accept_whitelist = list(dict.fromkeys(accept_whitelist or []))
    accept_blacklist = list(dict.fromkeys(accept_blacklist or []))

    try:
        with transaction.atomic():
            deleted_count = 0
            skipped_count = 0

            if mode == MODE_INCREMENTAL:
                ## 增量模式: 不删不改现有清单, 只 add 还没有的
                existing_pairs = set(
                    DdlSyncTable.objects.filter(pair=pair).values_list(
                        "table_name", "sync_type")
                )
                # 黑名单优先 (跟 _should_sync 的判定顺序一致:
                # 在黑名单 -> 不同步), 同一张表本次既勾白又勾黑时只写黑名单
                black_set = set(accept_blacklist)
                new_blacklist = [
                    t for t in accept_blacklist
                    if (t, "blacklist") not in existing_pairs
                ]
                new_whitelist = [
                    t for t in accept_whitelist
                    if (t, "whitelist") not in existing_pairs
                    and t not in black_set
                ]
                skipped_count = (
                    len(accept_whitelist) - len(new_whitelist)
                    + len(accept_blacklist) - len(new_blacklist)
                )
                logger.info(
                    f"one_click_setup pair={pair.id} INCREMENTAL: "
                    f"existing={len(existing_pairs)} "
                    f"new_white={len(new_whitelist)} new_black={len(new_blacklist)} "
                    f"skipped={skipped_count}"
                )
            else:
                # 1. DELETE 现有 DdlSyncTable (覆盖模式, D8 阶段 2 modal UX 提示 "覆盖现有配置")
                deleted_count, _ = DdlSyncTable.objects.filter(pair=pair).delete()
                logger.info(f"one_click_setup pair={pair.id} DELETE {deleted_count} existing tables")
                new_whitelist = accept_whitelist
                new_blacklist = accept_blacklist

            # 2. bulk_create 白名单
            whitelist_objs = [
                DdlSyncTable(pair=pair, table_name=t, sync_type="whitelist")
                for t in new_whitelist
            ]
            if whitelist_objs:
                DdlSyncTable.objects.bulk_create(whitelist_objs, batch_size=500)

            # 3. bulk_create 黑名单
            blacklist_objs = [
                DdlSyncTable(pair=pair, table_name=t, sync_type="blacklist")
                for t in new_blacklist
            ]
            if blacklist_objs:
                DdlSyncTable.objects.bulk_create(blacklist_objs, batch_size=500)

        duration_ms = int((time.time() - start_ts) * 1000)

        logger.info(
            f"one_click_setup pair={pair.id} DONE: mode={mode} "
            f"whitelist={len(whitelist_objs)} blacklist={len(blacklist_objs)} "
            f"skipped={skipped_count} deleted={deleted_count} "
            f"duration={duration_ms}ms"
        )

        return {
            "whitelist_count": len(whitelist_objs),
            "blacklist_count": len(blacklist_objs),
            "skipped_count": skipped_count,
            "deleted_count": deleted_count,
            "mode": mode,
            "duration_ms": duration_ms,
        }
    except OneClickSetupError:
        raise
    except Exception as e:
        logger.exception(f"one_click_setup pair={pair.id} 失败, 事务回滚")
        raise OneClickSetupError(f"一键配失败, 事务已回滚: {e}")
