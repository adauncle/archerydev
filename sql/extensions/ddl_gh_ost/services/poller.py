"""
gh-ost 后台 poller：每 3s 读 stdout 解析 + 状态机推进 + 暂停阈值。

启动方式：start 端点启 gh-ost 子进程后，立刻启动一个 daemon thread 跑 poll_loop。
终态时 thread 自动退出。

全局 ``_active_pollers`` dict 跟踪当前在跑的 poller（防止同一 task 重复启动）。
"""

import logging
import os
import signal
import threading
import time
from typing import Dict, Optional, Tuple

import pymysql
from django.conf import settings
from django.utils import timezone

from ..models import DdlGhostTask
from .db import _get_creds
from .notify import notify_terminal
from .parser import parse_ghost_log
from .runner import is_alive, read_log_tail

logger = logging.getLogger("default")

# 全局 poller 跟踪
_active_pollers: Dict[int, threading.Thread] = {}
_pollers_lock = threading.Lock()

# poll 配置
POLL_INTERVAL = 3  # 秒
THREADS_RUNNING_QUERY_INTERVAL = 10  # 10s 查一次 Threads_running（不要每 3s 都查）


def _query_threads_running(instance) -> Optional[int]:
    """查 MySQL Threads_running 状态值。"""
    try:
        user, password, (host, port) = _get_creds(instance)
        conn = pymysql.connect(
            host=host, port=port, user=user, password=password,
            connect_timeout=2, autocommit=True,
            cursorclass=pymysql.cursors.DictCursor,
        )
        try:
            with conn.cursor() as cur:
                cur.execute("SHOW GLOBAL STATUS LIKE 'Threads_running'")
                row = cur.fetchone()
                if row:
                    return int(row.get("Value", 0))
                return None
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        logger.debug("query Threads_running failed: %s", exc)
        return None


def _maybe_pause_resume(task, instance):
    """根据 Threads_running 决定 SIGSTOP / SIGCONT gh-ost 进程。"""
    if not task.ghost_pid or not is_alive(task.ghost_pid):
        return
    threads = _query_threads_running(instance)
    if threads is None:
        return
    threshold = task.max_load_threads_running
    try:
        if threads > threshold and task.progress_pct < 100:
            # 暂停
            os.kill(task.ghost_pid, signal.SIGSTOP)
            logger.info("gh-ost paused: task=%s pid=%s threads=%s threshold=%s",
                        task.id, task.ghost_pid, threads, threshold)
            # 不写到 stderr_tail 太多，简单标记
            if "⏸ paused" not in (task.progress_message or ""):
                task.progress_message = (task.progress_message or "") + f" ⏸ paused(thr={threads})"
        else:
            # 如果之前 SIGSTOP 过，恢复（用 SIGCONT）
            # 简化：定期 SIGCONT（如果进程在跑，SIGCONT 是 no-op）
            # 不严格判断 paused 状态 — 简单点
            if threads <= threshold:
                # 仅当 process 存在时
                try:
                    os.kill(task.ghost_pid, signal.SIGCONT)
                except (ProcessLookupError, PermissionError):
                    pass
    except (ProcessLookupError, PermissionError):
        pass


def _finalize_task(task, new_status: str, error_message: str = ""):
    """终态收尾：写状态、停止进程、通知、推进同表 rebuild 队列。

    ## CUSTOM-MODIFIED: v0.3.0-beta 同步 SqlWorkflow.status
    ## gh-ost 完成后必须把工单状态推到 workflow_finish / workflow_exception，
    ## 否则 DBA 详情页的"立即执行"按钮仍会显示，导致双 ALTER 锁等待。
    ## @ 2026-08-10 @ mavis
    关联设计: docs/designs/2026-08-10_gh-ost-detail-design.html §7.3
    """
    task.status = new_status
    task.finished_at = timezone.now()
    ## CUSTOM-MODIFIED: DBA-bug 56 成功终态把进度快照刷成 100% / done @ 2026-11-10 @ mavis
    ## 关联: docs/changelogs/2026-11-10_dba-bug-56-ghost-success-progress-snapshot-stale.md
    ## 业务: 11/10 task #62 迁移成功后, progress.html / detail.html 显示的还是
    ##       最后一次心跳的快照 (86% / copying / 177000 行) —— 看着像「没跑完」。
    ##       根因: _finalize_task 只写 status/finished_at/error_message, 从不刷新
    ##       progress_* 字段。task_list.html 有 success 特判显示 100%, 另外两个页面没有。
    ## 修法: 成功终态在数据层把快照刷成 100% / done (页面与 API 同时正确)。
    if new_status == "success":
        task.progress_pct = 100
        task.current_stage = "done"
        task.progress_message = "迁移完成（cut-over 成功）"
        task.progress_eta_seconds = 0
        if task.progress_rows_total:
            task.progress_rows_copied = task.progress_rows_total
    if error_message:
        task.error_message = (task.error_message or "") + "\n" + error_message
    ## CUSTOM-MODIFIED: v0.4.5 拍板 3 决策加 rebuilt_at @ 2026-08-13 @ mavis
    ## 关联: docs/changelogs/2026-08-13_v0405-rebuilt-fields.md
    ## 业务: rebuild 任务在 success 时写 rebuilt_at (物理重写完成时间),
    ##       列表页 ALTER 子句列显示 "rebuilt: YYYY-MM-DD HH:MM" 让 DBA 一眼看出
    ##       什么时候完成的. ghost 任务的 rebuilt_at 保持 None (null=True).
    if task.task_type == "rebuild" and new_status == "success" and not task.rebuilt_at:
        task.rebuilt_at = timezone.now()
    if task.ghost_pid:
        # CUSTOM: SIGTERM 后 2s 兜底 SIGKILL, 避免 zombie 进程占 socket
        try:
            os.kill(task.ghost_pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        # 给 gh-ost 2s 优雅退出, 然后强杀
        import time as _time
        for _ in range(20):
            try:
                os.kill(task.ghost_pid, 0)  # 不发信号, 仅探测
            except ProcessLookupError:
                break  # 已经死了
            except PermissionError:
                break
            _time.sleep(0.1)  # 还活着, 等
        try:
            os.kill(task.ghost_pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        # 主动删 zombie socket (gh-ost 自己清不干净时, 下次启动会撞)
        if task.db_name and task.table_name:
            sock_path = f"/tmp/gh-ost.{task.db_name}.{task.table_name}.sock"
            try:
                if os.path.exists(sock_path):
                    os.unlink(sock_path)
                    logger.info("poller 终态删 zombie socket: %s (task_id=%s)", sock_path, task.id)
            except OSError as exc:
                logger.warning("poller 删 zombie socket 失败 %s: %s", sock_path, exc)
    task.save()

    # CUSTOM: 同步工单状态 (仅对挂载到 SqlWorkflow 的 task 生效；rebuild 无关联)
    try:
        _sync_workflow_status(task, new_status)
    except Exception:  # noqa: BLE001
        logger.exception("_sync_workflow_status failed: task=%s", task.id)

    # 钉钉通知（best-effort）
    try:
        notify_terminal(task)
    except Exception:  # noqa: BLE001
        logger.exception("notify_terminal failed: task=%s", task.id)

    ## CUSTOM-MODIFIED: v0.4.6 碎片回收成功后刷新该表统计 @ 2026-12-17 @ mavis
    ## 关联: docs/changelogs/2026-12-17_gh-ost-rebuild-list-stats-expiry-cache.md
    ## 业务: 12/17 用户反馈「回收完成后重新拉列表, 碎片率还是没更新」。
    ##   根因: MySQL 8.0 的 I_S 统计走 persistent stats, gh-ost 换名后新表继承
    ##   影子表的统计 (空表状态), 而回收不改行数 => auto-recalc 永远不触发
    ##   => 列表算出的碎片率虚高 (dev 实测 99.8% vs 真实 83.2%)。
    ## 修法: cut-over 成功后对被回收的表跑一次 ANALYZE TABLE, 把统计刷成新的;
    ##   配合 views.rebuild_list 的 `SET SESSION information_schema_stats_expiry = 0`
    ##   (绕过 I_S 的 24 小时缓存), 列表立刻就能读到真值。
    ## 位置放在通知之后、队列推进之前:
    ##   - 通知不受 ANALYZE 耗时影响 (大表 ANALYZE 可能几分钟)
    ##   - 队列推进在 ANALYZE 之后 => 下一个任务的 cut-over 不会撞上 ANALYZE 持有的 MDL
    if task.task_type == "rebuild" and new_status == "success" and task.instance_id:
        try:
            from .rebuild import refresh_stats_after_rebuild
            res = refresh_stats_after_rebuild(task, task.instance)
            if res.get("ok"):
                task.progress_message = "%s；统计已刷新 (ANALYZE %.1fs)" % (
                    task.progress_message or "迁移完成（cut-over 成功）", res.get("elapsed", 0),
                )
            else:
                task.progress_message = "%s；统计刷新失败：%s" % (
                    task.progress_message or "迁移完成（cut-over 成功）",
                    (res.get("msg") or "")[:120],
                )
            task.save(update_fields=["progress_message", "updated_at"])
        except Exception:  # noqa: BLE001
            logger.exception("refresh_stats_after_rebuild failed: task=%s", task.id)

    ## CUSTOM-MODIFIED: v0.4.5-alpha 终态后推进同表 rebuild 队列 @ 2026-08-06 @ mavis
    if task.task_type == "rebuild":
        # 延迟 import 防循环
        from .queue import try_advance_queue
        try:
            try_advance_queue(task.db_name, task.table_name)
        except Exception:  # noqa: BLE001
            logger.exception(
                "try_advance_queue failed after task #%s finalize",
                task.id,
            )


# task 终态 → SqlWorkflow.status 映射表
_WORKFLOW_STATUS_MAP = {
    "success": "workflow_finish",        # cut-over 成功 → 工单正常结束
    "failed": "workflow_exception",      # gh-ost 失败  → 工单执行异常
    "rolled_back": "workflow_exception", # DBA 手动回滚 → 工单执行异常
    # "cancelled" 不在这里 —— cancel 端点单独处理（不要覆盖"用户主动放弃"语义）
}


## CUSTOM-MODIFIED: DBA-bug-9 _sync_workflow_status 改成"全部 task 终态"才改 wf.status @ 2026-09-16 @ mavis
## 关联: docs/changelogs/2026-09-16_dba-bug-9-ghost-multi-statement.md
## 根因 (9/16 wf#4841): 旧版 task success → 立即把 wf.status 改为 workflow_finish,
##       绕过 execute_sql.execute 路径, 非 gh-ost 处理的 SQL (CREATE/INSERT/UPDATE/DELETE) 全部丢失
## 改法:
##   1. 加 _all_tasks_terminal 检查: 该工单所有 ghost task 都终态 → 才同步 wf.status
##   2. 任一 task failed/cancelled/rolled_back → wf.status = workflow_exception (而非 workflow_finish)
##   3. 全部 task success → wf.status = workflow_finish
##   4. 任务级 (task) 与工单级 (wf) 状态解耦, 多 ALTER 工单支持
##
## CUSTOM-MODIFIED: v0 gh-ost 智能模式 wf.status 控制 @ 2026-09-17 @ mavis
## 关联: docs/changelogs/2026-09-16_v0-gh-ost-smart-mode.md
## 拍板: 9/16 21:42 阿达叔叔 同意 5A 拍板 #5 (wf.status 控制: poller 统一)
## 业务: smart/all_native 模式下, wf.status 还要等 wf.native_alter_results 全部完成才改
##       任一 task failed 或 native_alter failed → wf.status = workflow_exception
##       同时 task success 后调 _start_next_ghost_task 触发依赖链下一个 task
def _sync_workflow_status(task, new_status: str):
    """CUSTOM: gh-ost 终态时同步 SqlWorkflow.status。

    规则 (DBA-bug-9):
      - 仅同步 task_type="ghost"（挂载到 SqlWorkflow）；rebuild task 跳过
      - 仅在工单处于"待执行/执行中"语义时覆盖，避免打乱 manreviewing 等上游状态
      - **DBA-bug-9**: 全部 ghost task 都终态 → 才同步 wf.status;
        任一 failed/cancelled/rolled_back → workflow_exception, 全 success → workflow_finish
      - **v0**: 还要等 wf.native_alter_results 全部完成;
              任一 failed → wf=workflow_exception
      - **v0**: task success 后调 _start_next_ghost_task 触发依赖链下一个
    """
    if task.task_type != "ghost":
        return  # rebuild 任务无关联工单
    if not task.workflow_id:
        return  # 没挂工单

    # v0: 当前 task success 时, 自动起依赖链上下一个 queued task
    ## 业务: 多 ghost task 串行, 不阻塞 wf.status 检查
    if new_status == "success":
        try:
            from sql.models import SqlWorkflow
            from sql.extensions.ddl_gh_ost.views import _start_next_ghost_task as _auto_next
            wf_for_auto = SqlWorkflow.objects.get(pk=task.workflow_id)
            _auto_next(wf_for_auto)
        except Exception:  # noqa: BLE001
            logger.exception("v0 _start_next_ghost_task 异常 (task=%s wf=%s)",
                             task.id, task.workflow_id)

    # DBA-bug-9: 检查该工单所有 ghost task 是否都已终态
    all_terminal, total, finished = _all_tasks_terminal(task.workflow_id)
    if not all_terminal:
        logger.info(
            "_sync_workflow_status: defer task=%s wf=%s status=%s "
            "(%s/%s tasks terminal, 还有 task 在跑)",
            task.id, task.workflow_id, new_status, finished, total,
        )
        return  # 还有 task 没结束, 暂不同步 wf.status

    # 全部 ghost task 终态 → 还要检查 wf.native_alter_results 是否全部完成
    from sql.models import SqlWorkflow
    try:
        wf = SqlWorkflow.objects.get(pk=task.workflow_id)
    except SqlWorkflow.DoesNotExist:
        logger.warning("_sync_workflow_status: workflow %s not found", task.workflow_id)
        return

    native_results = wf.native_alter_results or []
    if native_results:
        # v0: smart/all_native 模式下, 还有小表原生 ALTER 没完成
        all_native_done = all(
            item.get("status") in ("success", "failed", "skipped")
            for item in native_results
        )
        if not all_native_done:
            logger.info(
                "_sync_workflow_status: defer wf=%s (ghost tasks 全终, %s 条小表原生 ALTER 还在跑)",
                task.workflow_id, len(native_results),
            )
            return  # 小表 ALTER 还在跑, 等下次

    # v0: 计算 wf.status (任一 task failed 或 native failed → exception)
    failed_tasks_qs = DdlGhostTask.objects.filter(
        workflow_id=task.workflow_id,
        task_type="ghost",
        status__in=("failed", "cancelled", "rolled_back"),
    )
    failed_native = any(
        item.get("status") in ("failed", "skipped") for item in native_results
    )
    if failed_tasks_qs.exists() or failed_native:
        target = "workflow_exception"
        failed_count = failed_tasks_qs.count()
        logger.info(
            "_sync_workflow_status: wf=%s 有 %s 个 task failed/cancelled/rolled_back → workflow_exception",
            wf.id, failed_count,
        )
    else:
        target = "workflow_finish"

    # 仅在工单处于"已审核通过待执行"或"执行中"时同步
    if wf.status not in ("workflow_review_pass", "workflow_executing", "workflow_timingtask"):
        logger.info(
            "_sync_workflow_status: skip task=%s wf=%s current_status=%s (not in expected)",
            task.id, wf.id, wf.status,
        )
        return

    wf.status = target
    wf.finish_time = timezone.now()
    wf.save(update_fields=["status", "finish_time"])
    logger.info(
        "_sync_workflow_status: ALL TERMINAL task=%s wf=%s status=%s (all %s tasks terminal)",
        task.id, wf.id, target, total,
    )


def _all_tasks_terminal(workflow_id: int) -> Tuple[bool, int, int]:
    """DBA-bug-9: 检查该工单所有 ghost task 是否都已终态。

    Returns:
        (all_terminal, total, finished_count)
        - all_terminal: True = 全部终态 (total>0 且 finished==total)
        - total: 该工单的 ghost task 总数 (0 = 没 task, 视为非终态)
        - finished_count: 已终态的 task 数
    """
    tasks = DdlGhostTask.objects.filter(
        workflow_id=workflow_id,
        task_type="ghost",
    )
    total = tasks.count()
    if total == 0:
        return (False, 0, 0)  # 没 task 不算终态 (避免业务方未启用 gh-ost 时误触发)
    finished = tasks.filter(
        status__in=("success", "failed", "cancelled", "rolled_back"),
    ).count()
    return (finished == total, total, finished)


def poll_loop(task_id: int):
    """主循环：每 3s 读 log + 解析 + 写 progress + 状态机。

    终态时自动 return。**外层 try/except 兜底**：任何未捕获异常都写到 task.error_message，
    并把 task 切到 failed 状态，让 DBA 能看到。
    """
    try:
        # reload task
        task = DdlGhostTask.objects.get(pk=task_id)
    except DdlGhostTask.DoesNotExist:
        logger.error("poll_loop: task %s not found", task_id)
        return

    if task.status not in ("queued", "running"):
        logger.warning("poll_loop: task %s status=%s, skip", task_id, task.status)
        return

    log_dir = getattr(settings, "CUSTOM_GH_OST_LOG_DIR", "/var/log/archery/gh_ost")
    log_path = os.path.join(log_dir, f"ghost-{task_id}.log")
    try:
        instance = task.workflow.instance if task.workflow_id else None
    except Exception:  # noqa: BLE001
        instance = None
    last_threads_check = 0
    # CUSTOM-MODIFIED: staleness 检测 (gh-ost 进程活着但卡死) @ 2026-08-27 @ mavis
    # 关联: docs/changelogs/2026-08-27_poller-zombie-detection.md
    # 业务: 8/27 15:15 task #4 实战发现, gh-ost 报 1064 死太快 zombie 修了, 但还有
    #       "gh-ost 进程活着但 log 30s+ 没更新" 这种卡死场景 (比如 MySQL conn 卡死,
    #       gh-ost 不报错也不动). staleness 检测: 进程 alive + log mtime > 60s 没更新 → 视为 failed.
    # 阈值 60s 比 3s poll 周期宽, 避免误杀 transient 阶段 (启动/连接).
    STALENESS_THRESHOLD = 60  # 秒
    last_log_mtime = 0.0  # 0 = 还没看过

    # 标记 running
    if task.status == "queued":
        task.status = "running"
        task.current_stage = "connecting"
        task.started_at = task.started_at or timezone.now()
        task.save()

    try:
        while True:
            # 进程死了？检查
            try:
                alive = is_alive(task.ghost_pid) if task.ghost_pid else False
            except Exception:  # noqa: BLE001
                logger.exception("is_alive failed")
                alive = False

            if not alive:
                # 进程退出，看最后一行 + returncode
                try:
                    tail = read_log_tail(log_path, max_bytes=8192)
                    result = parse_ghost_log(tail)
                except Exception as exc:  # noqa: BLE001
                    logger.exception("read/parse log failed on dead process")
                    _finalize_task(task, "failed", f"log 读取失败：{exc}")
                    break
                if result.is_failed:
                    _finalize_task(task, "failed", result.error_message or "gh-ost 进程异常退出")
                elif result.is_done:
                    _finalize_task(task, "success", "")
                else:
                    # 没明确成功/失败，但进程死了 — 视为失败
                    _finalize_task(task, "failed", "gh-ost 进程退出但未标记成功")
                break

            # 进程还活着：读 log 解析
            try:
                tail = read_log_tail(log_path, max_bytes=16384)
            except Exception as exc:  # noqa: BLE001
                logger.warning("read_log_tail failed: %s", exc)
                time.sleep(POLL_INTERVAL)
                continue

            if not tail:
                # log 还是空（启动早期）
                # CUSTOM: staleness 检测 — log 空 + 进程 alive + mtime 太久没动 → 视为卡死
                if task.ghost_pid and is_alive(task.ghost_pid):
                    try:
                        mtime = os.path.getmtime(log_path) if os.path.exists(log_path) else 0
                    except OSError:
                        mtime = 0
                    if mtime > 0 and last_log_mtime == 0:
                        last_log_mtime = mtime
                    # 如果 log 文件存在但 mtime 超过阈值秒没变
                    if mtime > 0 and (time.time() - mtime) > STALENESS_THRESHOLD:
                        logger.warning(
                            "poller staleness: task=%s pid=%s log mtime=%s ago (threshold=%ss)",
                            task_id, task.ghost_pid,
                            int(time.time() - mtime), STALENESS_THRESHOLD,
                        )
                        _finalize_task(
                            task, "failed",
                            f"gh-ost 进程无响应 (log {int(time.time() - mtime)}s 没更新, 进程 alive)",
                        )
                        break
                    # log 文件压根没生成 (gh-ost 启动失败没写 log), 阈值也判
                    if mtime == 0 and task.started_at and \
                            (timezone.now() - task.started_at).total_seconds() > STALENESS_THRESHOLD:
                        logger.warning(
                            "poller staleness (no log file): task=%s pid=%s started_at=%s ago",
                            task_id, task.ghost_pid,
                            int((timezone.now() - task.started_at).total_seconds()),
                        )
                        _finalize_task(
                            task, "failed",
                            f"gh-ost 进程未生成 log (启动后 {(timezone.now() - task.started_at).total_seconds():.0f}s 仍无 log)",
                        )
                        break
                time.sleep(POLL_INTERVAL)
                continue

            try:
                result = parse_ghost_log(tail)
            except Exception as exc:  # noqa: BLE001
                logger.exception("parse_ghost_log failed")
                time.sleep(POLL_INTERVAL)
                continue

            # 写 progress 字段
            changed = False
            if result.stage and result.stage != task.current_stage:
                task.current_stage = result.stage
                changed = True
            if result.progress_pct is not None and result.progress_pct != task.progress_pct:
                task.progress_pct = result.progress_pct
                changed = True
            if result.rows_copied is not None and result.rows_copied != task.progress_rows_copied:
                task.progress_rows_copied = result.rows_copied
                changed = True
            if result.rows_total is not None and result.rows_total != task.progress_rows_total:
                task.progress_rows_total = result.rows_total
                changed = True
            if result.eta_seconds is not None and result.eta_seconds != task.progress_eta_seconds:
                task.progress_eta_seconds = result.eta_seconds
                changed = True
            if result.last_message and result.last_message != task.progress_message:
                task.progress_message = result.last_message[:500]
                changed = True
            if result.error_message and not task.error_message:
                task.error_message = result.error_message[:2000]
                changed = True
            # 保存 stderr_tail（最近 8KB）
            if len(tail) > 100:
                task.stderr_tail = tail[-8000:]
                changed = True

            task.last_heartbeat_at = timezone.now()

            # 暂停/恢复（每 10s 一次）
            if instance and time.time() - last_threads_check > THREADS_RUNNING_QUERY_INTERVAL:
                try:
                    _maybe_pause_resume(task, instance)
                except Exception:  # noqa: BLE001
                    logger.exception("maybe_pause_resume failed")
                last_threads_check = time.time()

            if changed:
                try:
                    task.save(update_fields=[
                        "current_stage", "progress_pct", "progress_rows_copied",
                        "progress_rows_total", "progress_eta_seconds",
                        "progress_message", "error_message", "stderr_tail",
                        "last_heartbeat_at",
                    ])
                except Exception as exc:  # noqa: BLE001
                    logger.warning("task.save failed in poll_loop: %s", exc)

            # 解析到 done / failed 立即结束
            if result.is_done:
                _finalize_task(task, "success", "")
                break
            if result.is_failed:
                _finalize_task(task, "failed", result.error_message or "")
                break

            time.sleep(POLL_INTERVAL)
    except Exception as exc:  # noqa: BLE001
        # 任何未捕获异常 — 写 task 错误 + 切 failed
        logger.exception("poll_loop crashed for task %s", task_id)
        try:
            task.refresh_from_db()
            if not task.is_terminal:
                task.status = "failed"
                task.finished_at = timezone.now()
                task.error_message = (task.error_message or "") + f"\n[poller crashed] {type(exc).__name__}: {exc}"
                task.save()
        except Exception:  # noqa: BLE001
            logger.exception("failed to mark task as failed")
        finally:
            with _pollers_lock:
                _active_pollers.pop(task_id, None)


def start_poller(task_id: int) -> bool:
    """启动后台 poller thread。同一 task 已有 poller 在跑则跳过。"""
    with _pollers_lock:
        existing = _active_pollers.get(task_id)
        if existing and existing.is_alive():
            logger.info("poller already running: task=%s", task_id)
            return False
        t = threading.Thread(
            target=poll_loop, args=(task_id,),
            name=f"gh-ost-poller-{task_id}",
            daemon=True,
        )
        t.start()
        _active_pollers[task_id] = t
        logger.info("poller started: task=%s thread=%s", task_id, t.name)
        return True
