"""
gh-ost 碎片回收 —— rebuild 场景的 CLI 构建 + 进程启动。

## CUSTOM-MODIFIED: v0.4.5-alpha 新建 rebuild service @ 2026-08-06 @ mavis
关联设计: docs/designs/2026-08-05_gh-ost-product-design.html v0.4.5 §4

设计要点：
- 复用 ``runner.build_ghost_command(rebuild_mode=True)`` 和 ``runner.start_ghost_process``
- 差异只在 ``--alter`` 改为空 COMMENT 触发表重建（不改变列结构）
- 跟 ghost 场景共享进度面板（poller.py / parser.py / notify.py 全部沿用）
- 进程日志 / PID 存到 ``DdlGhostTask`` 同一张表（用 ``task_type=rebuild`` 区分）
"""

import logging
import time
from typing import List

import pymysql
from django.conf import settings

from .db import _get_creds
from .runner import build_ghost_command, start_ghost_process

logger = logging.getLogger("default")


def build_rebuild_command(task, instance) -> List[str]:
    """rebuild 场景的 gh-ost CLI 列表。

    Args:
        task: ``DdlGhostTask`` 实例（task_type 必须 = 'rebuild'）
        instance: ``Instance`` 对象（rebuild 任务 workflow=NULL，必须显式传）

    Returns:
        list[str] gh-ost 命令行参数

    Raises:
        ValueError: task.task_type != 'rebuild' 或 task.workflow_id is not None
    """
    _validate_rebuild_task(task)
    if instance is None:
        raise ValueError("rebuild 模式必须传 instance（task.workflow=NULL）")
    return build_ghost_command(task, instance=instance, rebuild_mode=True)


def start_rebuild_process(task, instance) -> int:
    """启动 rebuild 场景的 gh-ost 子进程。

    与 ``runner.start_ghost_process`` 区别：
    - 校验 ``task.task_type == 'rebuild'`` 和 ``task.workflow_id is None``
    - 日志文件名前缀用 ``rebuild-`` 方便排错时区分

    Args:
        task: ``DdlGhostTask`` 实例（task_type=rebuild, workflow=NULL）
        instance: ``Instance`` 对象

    Returns:
        gh-ost PID（成功）

    Raises:
        ValueError: 参数不合法
        RuntimeError: gh-ost 进程秒退（看 log 排错）
    """
    _validate_rebuild_task(task)
    if instance is None:
        raise ValueError("rebuild 模式必须传 instance")

    logger.info(
        "gh-ost rebuild start: task_id=%s db=%s table=%s created_by=%s",
        task.id, task.db_name, task.table_name, task.created_by,
    )
    pid = start_ghost_process(task, instance)
    ## CUSTOM-MODIFIED: v0.4.5-alpha 修 134 dev 演练 bug：start_rebuild_process 写 task 字段 @ 2026-08-10 @ mavis
    ## bug 背景：原代码只 return pid，调用方拿到 pid 后写 task.ghost_pid；但 poller 启动时
    ## 如果调用方忘了写，task.ghost_pid=None → poller is_alive(None) 失败 → 标 failed
    ## 修复：start_rebuild_process 内部写，跟 queue.try_advance_queue 一致
    from django.utils import timezone
    task.ghost_pid = pid
    task.status = "running"
    task.started_at = task.started_at or timezone.now()
    task.current_stage = task.current_stage or "connecting"
    task.progress_pct = 0
    task.progress_message = "rebuild gh-ost 已启动"
    task.last_heartbeat_at = timezone.now()
    task.save()
    return pid


def refresh_stats_after_rebuild(task, instance, timeout: int = 900) -> dict:
    """回收成功后刷新该表的 InnoDB 统计 (ANALYZE TABLE)。

    ## CUSTOM-MODIFIED: v0.4.6 碎片回收后刷新统计 @ 2026-12-17 @ mavis
    ## 关联: docs/changelogs/2026-12-17_gh-ost-rebuild-list-stats-expiry-cache.md

    为什么必须做 (12-17 在 134 dev 上端到端实测出来的):
      - MySQL 8.0 的 INFORMATION_SCHEMA 统计走 **persistent stats**
        (mysql.innodb_table_stats), 不是磁盘实时大小
      - gh-ost cut-over 是**原子换名**, 新表对象继承的是**影子表**的统计;
        影子表建表那一瞬间是空表 => DATA_LENGTH ≈ 16KB
      - 碎片回收**不改变行数** => InnoDB auto-recalc (行数变化 > 10% 才触发)
        永远不会触发 => 统计会一直停在旧值
      - 不刷新统计, 碎片回收列表算出来的碎片率是**虚高**的:
        134 dev 实测 回收完成瞬间列表显示 **99.8%**, ANALYZE 之后真实值 **83.2%**
      - 刷新之后还要靠 views.rebuild_list 里的
        ``SET SESSION information_schema_stats_expiry = 0`` 才能**立刻**读到新统计
        (I_S 自己还有一层 24 小时缓存, 不设这个变量要等一天)

    开关: ``CUSTOM_GH_OST_REBUILD_ANALYZE_AFTER`` (默认开, 可用环境变量关掉)

    返回 ``{"ok": bool, "elapsed": float, "msg": str}``。
    **不抛异常** —— 统计刷新失败不应该把已经成功的回收任务改成失败。
    """
    if not getattr(settings, "CUSTOM_GH_OST_REBUILD_ANALYZE_AFTER", True):
        return {"ok": True, "elapsed": 0.0, "msg": "统计刷新已关闭 (ANALYZE_AFTER=False)"}

    db_name = (task.db_name or "").replace("`", "``")
    table_name = (task.table_name or "").replace("`", "``")
    if not db_name or not table_name:
        return {"ok": False, "elapsed": 0.0, "msg": "db_name/table_name 为空, 跳过统计刷新"}

    t0 = time.time()
    try:
        user, password, (host, port) = _get_creds(instance)
        conn = pymysql.connect(
            host=host, port=port, user=user, password=password,
            connect_timeout=10, read_timeout=timeout, write_timeout=timeout,
            autocommit=True,
        )
        try:
            with conn.cursor() as cur:
                cur.execute("ANALYZE TABLE `%s`.`%s`" % (db_name, table_name))
                rows = cur.fetchall()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        elapsed = time.time() - t0
        logger.warning(
            "rebuild 统计刷新失败 (ANALYZE TABLE %s.%s): %s", db_name, table_name, exc,
        )
        return {"ok": False, "elapsed": elapsed, "msg": str(exc)[:200]}

    elapsed = time.time() - t0
    # ANALYZE TABLE 返回 (Table, Op, Msg_type, Msg_text); 只要没有 error 就算成功
    err = [r for r in rows if len(r) >= 4 and str(r[2]).lower() in ("error", "warning")]
    if err:
        logger.warning(
            "rebuild 统计刷新返回异常 (ANALYZE TABLE %s.%s): %s", db_name, table_name, err,
        )
        return {"ok": False, "elapsed": elapsed, "msg": str(err)[:200]}

    logger.info(
        "rebuild 统计刷新完成 (ANALYZE TABLE %s.%s, %.1fs)", db_name, table_name, elapsed,
    )
    return {"ok": True, "elapsed": elapsed, "msg": "OK"}


def _validate_rebuild_task(task) -> None:
    """校验 task 是合法的 rebuild 任务。

    校验规则：
        - ``task_type == 'rebuild'``
        - ``workflow_id is None``（rebuild 不挂 SQL 工单）
        - ``db_name`` 和 ``table_name`` 非空（DBA 选表必填）
        - ``target_table`` 跟 ``db_name.table_name`` 一致（防止手动改字段）
    """
    if task.task_type != "rebuild":
        raise ValueError(
            f"task.task_type={task.task_type!r} 不是 'rebuild'，"
            f"请用 runner.start_ghost_process 走 ghost 流程",
        )
    if task.workflow_id is not None:
        raise ValueError(
            f"rebuild 任务不应挂 workflow（当前 workflow_id={task.workflow_id}）",
        )
    if not task.db_name or not task.table_name:
        raise ValueError(
            f"rebuild 任务 db_name/table_name 必填（db={task.db_name!r}, table={task.table_name!r}）",
        )
    expected_target = f"{task.db_name}.{task.table_name}"
    if task.target_table and task.target_table != expected_target:
        # 仅警告，不抛错 —— target_table 字段可能 DBA 临时改了
        logger.warning(
            "rebuild task target_table=%r != %r，按 db_name.table_name 走",
            task.target_table, expected_target,
        )
