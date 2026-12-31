# -*- coding: utf-8 -*-
"""慢查日志 —— 采集编排（手动触发 DB 侧的封口 + 分析）。

## CUSTOM-MODIFIED: 2026-12-30 新增 @ mavis
## 关联设计: docs/designs/2026-12-30_slowquery-collect-now-design.md §2 / §3 / §6
## 关联变更: docs/changelogs/2026-12-30_slowquery-collect-now.md

## 这条链路在做什么

DB 主机上的定时管道（cluster1 / 172.20.2.205）：

    01:00  cut_slow_log.sh      封口切割  slow.log → slow-YYYY-MM-DD_HHMMSS.log
    01:10  analyze_slowlog.sh   pt-query-digest → 写入 110/archery 的 review/history 表

本模块把这两步**手动触发**一次。

## 三条硬约束（改代码前先读）

1. **先切后析，不可颠倒**：``analyze_slowlog.sh`` 的状态是「已处理文件清单」而不是
   ``--since`` 时间窗（脚本注释：旧版用时间窗导致每天漏 1 小时，实测 547 个指纹只进 325 个）。
   ⇒ 前一步失败就**中止**，绝不继续跑第二步。
2. **命令写死**：本模块只拼两种命令，脚本名是**常量**，脚本目录来自**配置**，
   **前端传的任何东西都不会进命令**。
3. **幂等**：cut / analyze 各有 ``flock -n`` 锁，analyze 还有已处理文件清单
   ⇒ 反复点不会重复写同一批数据。
"""

import datetime
import logging
import os
import re

from django_q.tasks import async_task

from . import remote
from .remote import RemoteError

logger = logging.getLogger("default")

#: 远端脚本名（**常量** —— 命令只能由这两个拼出来）
CUT_SCRIPT = "cut_slow_log.sh"
ANALYZE_SCRIPT = "analyze_slowlog.sh"

#: 采集任务在 django-q 里的分组名
TASK_GROUP = "slowquery-collect"

#: 采集任务的可导入路径（django-q 按字符串路径导入）
TASK_PATH = "sql.extensions.slowquery_analyzer.services.collect.run_task"

#: ``analyze_slowlog.sh`` 的收尾汇总行
#:   INFO: 完成：新分析 3 个（其中降级 0 个），已处理跳过 8 个，失败 0 个
_SUMMARY_RE = re.compile(
    r"完成：新分析\s*(?P<analyzed>\d+)\s*个"
    r"（其中降级\s*(?P<degraded>\d+)\s*个）"
    r"，已处理跳过\s*(?P<skipped>\d+)\s*个"
    r"，失败\s*(?P<failed>\d+)\s*个"
)

#: 每个归档文件一行 —— 定位用
#:   INFO: 完成 slow-2026-12-30_010000.log  事件=284655  指纹=547  截断=0
#:
#: ★ 事件数与指纹数**分开取**（下面两条独立正则），不要合成一条 ——
#:   线上「指纹=」后面不一定是数字，合成一条会连累事件数一起拿不到。
#:   详见 docs/changelogs/2026-12-30_slowquery-collect-count-parse-fix.md
_FILE_LINE_RE = re.compile(r"完成\s+(?P<name>\S+)\s+(?:事件=|指纹=)")

#: 事件数
_EVENT_RE = re.compile(r"事件=(?P<events>\d+)")

#: 指纹数（正常形态：纯数字）
_FP_PLAIN_RE = re.compile(r"指纹=(?P<value>\d+)")

#: 指纹数（容错形态：值不是数字时，从里面反解 "N unique"，N 可带 k/M 后缀）
_FP_FALLBACK_RE = re.compile(r"(?P<num>[\d.]+)\s*(?P<unit>[kKmM]?)\s*unique")

#: **没有待分析文件**时的输出 —— 此时脚本**不会**打收尾汇总行
#:   INFO: 没有待分析的归档文件（已处理跳过 8 个）
#: ★ 没有这条就会把"已处理跳过 N 个"也解析成 0（页面上显示跳过 0，容易误判成"什么都没跑"）
_SKIPPED_ONLY_RE = re.compile(
    r"没有待分析的归档文件（已处理跳过\s*(?P<skipped>\d+)\s*个）"
)


class CollectError(Exception):
    """采集失败（远端不可达 / 脚本失败 / 配置不全）"""


def is_enabled():
    """功能是否可用（总开关 + 主机配置）。"""
    return remote.is_enabled()


def host():
    """当前配置的目标主机（记到任务里，便于审计）。"""
    return remote.config()["host"]


def _script_path(name):
    """拼远端脚本的绝对路径（脚本名是常量，目录来自配置）。"""
    script_dir = remote.config()["script_dir"]
    return os.path.join(script_dir, name)


def _command(name, dry_run=False):
    """拼一条命令 —— **只有两种形态**，没有第二条路能让前端插东西进来。"""
    cmd = "bash %s" % _script_path(name)
    if dry_run:
        cmd += " --dry-run"
    return cmd


def _scale(num, unit):
    """把 pt-query-digest 的紧凑计数换算成整数（``1.44k`` → 1440、``5.01M`` → 5010000）。"""
    try:
        value = float(num)
    except (TypeError, ValueError):
        return 0
    unit = (unit or "").lower()
    if unit == "k":
        value *= 1000
    elif unit == "m":
        value *= 1000000
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _parse_file_counts(text):
    """从「完成 ...」行里取事件数与指纹数。

    ★ 两者**分开取**：一个解析不出来时，另一个仍能取到（见 ``_FILE_LINE_RE`` 的说明）。

    :return: ``(events, fingerprints)``
    """
    events = 0
    fingerprints = 0
    for line in (text or "").splitlines():
        if not _FILE_LINE_RE.search(line):
            continue
        m = _EVENT_RE.search(line)
        if m:
            events += int(m.group("events"))
        fp = _FP_PLAIN_RE.search(line)
        if fp:
            fingerprints += int(fp.group("value"))
            continue
        fb = _FP_FALLBACK_RE.search(line)
        if fb:
            fingerprints += _scale(fb.group("num"), fb.group("unit"))
    return events, fingerprints


def parse_analyze_output(output):
    """从 ``analyze_slowlog.sh`` 的输出里取计数。

    输出是固定文案（见脚本的 ``log()``），所以直接正则取即可。

    :return: dict：``files_analyzed`` / ``degraded`` / ``skipped`` / ``failed_files``
             / ``events`` / ``fingerprints``
    """
    text = output or ""
    result = {
        "files_analyzed": 0,
        "degraded": 0,
        "skipped": 0,
        "failed_files": 0,
        "events": 0,
        "fingerprints": 0,
    }
    summary = _SUMMARY_RE.search(text)
    if summary:
        result["files_analyzed"] = int(summary.group("analyzed") or 0)
        result["degraded"] = int(summary.group("degraded") or 0)
        result["skipped"] = int(summary.group("skipped") or 0)
        result["failed_files"] = int(summary.group("failed") or 0)
    else:
        # 没有待分析文件 ⇒ 脚本不打汇总行，只有"已处理跳过 N 个"
        only = _SKIPPED_ONLY_RE.search(text)
        if only:
            result["skipped"] = int(only.group("skipped") or 0)
    events, fingerprints = _parse_file_counts(text)
    result["events"] = events
    result["fingerprints"] = fingerprints
    return result

def preview():
    """**只读**预览：跑两个脚本的 ``--dry-run``，不碰任何文件。

    :return: dict：``cut_output`` / ``analyze_output`` / ``parsed`` / ``host``
    """
    if not is_enabled():
        raise CollectError("慢日志采集未启用（需 CUSTOM_SLOWQUERY_COLLECT_ENABLED=True 且配置了主机）")
    cfg = remote.config()
    try:
        cut = remote.run(_command(CUT_SCRIPT, dry_run=True), timeout=cfg["cut_timeout"])
        analyze = remote.run(_command(ANALYZE_SCRIPT, dry_run=True), timeout=cfg["timeout"])
    except RemoteError as exc:
        raise CollectError(str(exc))
    return {
        "host": cfg["host"],
        "cut_output": cut["output"],
        "analyze_output": analyze["output"],
        "cut_rc": cut["rc"],
        "analyze_rc": analyze["rc"],
        "parsed": parse_analyze_output(analyze["output"]),
    }


def run_collect():
    """**真正执行**一次采集：先封口，再分析。

    :return: dict：``cut_output`` / ``analyze_output`` / 各项计数
    :raises CollectError: 远端不可达或第一步失败
    """
    if not is_enabled():
        raise CollectError("慢日志采集未启用（需 CUSTOM_SLOWQUERY_COLLECT_ENABLED=True 且配置了主机）")
    cfg = remote.config()

    # ---- ① 封口 ----
    try:
        cut = remote.run(_command(CUT_SCRIPT), timeout=cfg["cut_timeout"])
    except RemoteError as exc:
        raise CollectError("封口失败：%s" % exc)
    if cut["rc"] != 0:
        # ★ 前一步失败就停手 —— 顺序反了会漏数据
        raise CollectError("封口失败（rc=%s），已中止，未执行分析：\n%s" % (cut["rc"], cut["output"]))

    # ---- ② 分析 ----
    try:
        analyze = remote.run(_command(ANALYZE_SCRIPT), timeout=cfg["timeout"])
    except RemoteError as exc:
        raise CollectError("分析失败：%s" % exc)

    parsed = parse_analyze_output(analyze["output"])
    return {
        "host": cfg["host"],
        "cut_output": cut["output"],
        "analyze_output": analyze["output"],
        "analyze_rc": analyze["rc"],
        "parsed": parsed,
    }


def run_task(task_id):
    """django-q 入口：跑一次采集并把结果落到 :class:`SlowQueryCollectTask`。

    ★ 这个函数是**后台进程**里跑的 —— 不能抛异常出去（django-q 会当成失败重试），
    失败要**写进任务记录**。
    """
    # ★ models 在 app 根，不在 services 下 ⇒ 必须 ``..models``
    from ..models import SlowQueryCollectTask

    task = SlowQueryCollectTask.objects.filter(id=task_id).first()
    if task is None:
        return
    task.status = "running"
    task.save(update_fields=["status"])

    try:
        result = run_collect()
    except CollectError as exc:
        task.status = "failed"
        task.error_message = str(exc)
        task.finish_time = datetime.datetime.now()
        task.save(update_fields=["status", "error_message", "finish_time"])
        logger.error("慢查采集任务 %s 失败：%s" % (task_id, exc))
        return
    except Exception as exc:  # pragma: no cover - 兜底
        task.status = "failed"
        task.error_message = "未预期的错误：%s" % exc
        task.finish_time = datetime.datetime.now()
        task.save(update_fields=["status", "error_message", "finish_time"])
        logger.exception("慢查采集任务 %s 未预期失败" % task_id)
        return

    parsed = result["parsed"]
    task.status = "failed" if parsed["failed_files"] else "success"
    task.cut_output = result["cut_output"]
    task.analyze_output = result["analyze_output"]
    task.files_analyzed = parsed["files_analyzed"]
    task.fingerprints = parsed["fingerprints"]
    task.events = parsed["events"]
    task.skipped = parsed["skipped"]
    task.failed_files = parsed["failed_files"]
    task.degraded = parsed["degraded"]
    task.finish_time = datetime.datetime.now()
    task.save()
    logger.info(
        "慢查采集任务 %s 完成：分析 %s 个归档，%s 个指纹，%s 条事件"
        % (task_id, task.files_analyzed, task.fingerprints, task.events)
    )


def enqueue(task):
    """把采集任务交给 django-q（**异步**，立即返回）。"""
    async_task(
        TASK_PATH,
        task.id,
        timeout=remote.config()["timeout"] + 300,
        ack_failure=True,
        group=TASK_GROUP,
        task_name="slowquery-collect-%s" % task.id,
    )
    return task.id


# ---------------------------------------------------------------- 状态派生 / 卡死兜底

## 2026-12-31 补「卡死兜底」：心跳过期 ⇒ 置失败（读时修、幂等） @ mavis
## 关联: docs/changelogs/2026-12-31_slowquery-collect-stale-reaper.md

#: 僵尸判定阈值相对远端分析超时的**余量**（秒）
STALE_MARGIN = 600


def stale_after():
    """僵尸判定阈值（秒）= 远端分析超时 + 10 分钟余量。

    采集一次最长耗时 ≈ 封口（``cut_timeout``，默认 120s）+ 分析（``timeout``，默认 1800s）
    ⇒ 阈值取 ``timeout + 600`` ⇒ **正常任务不会被误判成僵尸**。
    """
    try:
        timeout = int(remote.config()["timeout"])
    except Exception:  # pragma: no cover - 配置缺失兜底
        timeout = 1800
    return timeout + STALE_MARGIN


def mark_stale_tasks(seconds=None, task_id=None):
    """卡死兜底（**读时修**，幂等，不依赖任何后台定时任务）。

    后台进程被杀时（发布重启 qcluster / 掉线），任务行的 ``status`` 会永远停在 ``running``
    ⇒ 把「running 且已跑过阈值」的任务标记为 failed。

    ★ 判定基准用 ``create_time``（任务创建时间）—— 本模型**没有心跳字段**，
      而采集一次的最长存活时间被远端超时**硬性兜住**（分析到点抛 RemoteTimeout
      ⇒ 任务自己转 failed）⇒ 正常存活时间 ≤ 封口(120s) + 分析(1800s)
      ⇒ 阈值取 ``timeout + 600``（默认 40 分钟）⇒ **正常任务不会被误判**。

    :param seconds: 覆盖阈值（测试用）
    :param task_id: 只处理这一个任务；``None`` ⇒ 处理全部
    :return: 被标记的条数
    """
    from ..models import SlowQueryCollectTask

    seconds = int(seconds if seconds is not None else stale_after())
    deadline = datetime.datetime.now() - datetime.timedelta(seconds=seconds)
    qs = SlowQueryCollectTask.objects.filter(status="running").filter(create_time__lt=deadline)
    if task_id is not None:
        qs = qs.filter(id=task_id)
    count = 0
    for task in qs:
        task.status = "failed"
        task.error_message = "采集进程被中断（后台进程重启或掉线），可重新触发"
        task.finish_time = datetime.datetime.now()
        task.save(update_fields=["status", "error_message", "finish_time"])
        count += 1
    if count:
        logger.warning("慢查采集：%s 条心跳过期，已标记为失败" % count)
    return count
