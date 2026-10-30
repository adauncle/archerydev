"""定时巡检调度 —— InspectSchedule ↔ django-q2 Schedule 同步。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1.5 (B1) @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase15-capability-gap-fill.md §2 决策 1

## 为什么用 django-q2 而不是 RaccoonX 自带的 /api/scheduler/jobs

RaccoonX 有完整的 scheduler API, 但源码级查证后**否决**, 两个独立原因:

1. **job 配置里存明文数据库密码**
   `modules/web/app.py::_build_scheduler_job_cfg()` 在没有 datasource_id 时走直连分支,
   把 host/port/user/**password**/database 原样塞进 job 的 db_info 并持久化到 RaccoonX 磁盘。
   → 违反本项目红线 (凭据不落盘)。

2. **没有 inspector token 字段**
   job 只有 `inspector_name` (报告封面显示的人名, 默认 'DBCheck'), **没有** Phase 1 赖以
   匹配报告的 `inspector` token。→ 定时触发的报告名里不会有 `archery-<task_id>`,
   Archery 侧按 token 匹配不到报告, **结果全部丢失**。

改走 django-q2 后, 每次到点 → 建 InspectTask (拿到 id) → 复用 Phase 1 完整链路
(inspector=archery-<id> → 轮询 → 取报告 → 自算索引建议 → 落库 → 通知)。
零新架构、零结果丢失、密码不落盘。

## django-q2 Schedule 的用法

- schedule_type="cron" + cron="0 3 * * *" + repeats=-1 (无限循环)
- func 用**字符串路径** "模块路径.函数名", args 用 JSON 数组
- cron 表达式**直接交给 django-q2**, 不自己写解析器 (少一个能写错的地方)
"""

import json
import logging

from django.conf import settings

logger = logging.getLogger("default")

## django-q2 Schedule 的 func 路径 (django-q2 按这个字符串反查函数)
SCHEDULED_RUN_FUNC = "sql.extensions.sql_inspect.tasks.scheduled_run"
## django-q2 任务名前缀 (约定 sql_inspect_<InspectSchedule.id>)
Q_NAME_PREFIX = "sql_inspect_"
## django-q2 集群名 (与 Phase 1 异步巡检共用, 便于统一限流)
Q_CLUSTER = "sql-inspect"
## django-q2 的 cron 调度类型枚举值 (Schedule.CRON)
## ⚠️ 是单字符 'C', 不是 "cron" —— 见 sync_schedule 里的注释
SCHEDULE_TYPE_CRON = "C"


def _cluster_name():
    """本环境的 django-q2 cluster 名。

    ## ⚠️ 为什么必须取本环境的 cluster 名, 不能写死
    django-q2 的 scheduler 只会处理**两种** Schedule:
        1. `cluster IS NULL` —— 但**只有本机是默认 cluster (PREFIX="django-q")时**才处理
        2. `cluster == Conf.CLUSTER_NAME` —— 本机的 cluster 名
    (见 django_q/scheduler.py::scheduler 的 Q_default 过滤)

    而 **134 dev 与 110 prod 共用同一个 MySQL** → `django_q.Schedule` 表是**共享的**!

    → cluster 写死成固定值: 两边都不执行 → 110 prod 的定时巡检根本跑不起来
    → cluster 留空:        两边都执行   → 同一个巡检跑两遍 (重复巡检 + 重复通知)

    正确做法: 填各环境自己的 cluster 名 (134 dev = 134dev, 110 prod = 110prod)。
    直接用 django-q2 的 `Conf.CLUSTER_NAME`, 保证与应用侧算出来的**完全一致**
    (它还考虑了 Q_CLUSTER_NAME 环境变量优先级)。
    """
    try:
        from django_q.conf import Conf

        return Conf.CLUSTER_NAME
    except Exception:  # noqa: BLE001
        # django-q2 没装 / 读不到配置 → 退回 settings 里的 name, 再退回默认
        return (getattr(settings, "Q_CLUSTER", {}) or {}).get("name") or "django-q"


def q_schedule_name(schedule_id):
    """InspectSchedule.id → django-q2 Schedule.name"""
    return "%s%s" % (Q_NAME_PREFIX, schedule_id)


def _django_q_schedule_model():
    """取 django_q.models.Schedule; 未装 django-q2 时返回 None。"""
    try:
        from django_q.models import Schedule

        return Schedule
    except ImportError:  # pragma: no cover
        logger.warning("django-q2 未安装, 定时巡检不可用")
        return None


def unsync_schedule(schedule_id):
    """删掉对应的 django-q2 Schedule (先删后建是唯一安全的改法)。

    django-q2 的 Schedule **不能原地改 cron** —— 改 cron 必须删了重建。
    """
    Schedule = _django_q_schedule_model()
    if Schedule is None:
        return False
    name = q_schedule_name(schedule_id)
    deleted = 0
    for obj in Schedule.objects.filter(name=name):
        # Schedule.delete(instance) 是 django-q2 官方推荐写法 (会清 broker 里的残留)
        try:
            Schedule.delete(obj)
        except Exception:  # noqa: BLE001
            logger.warning("删 django-q2 Schedule 失败 name=%s", name, exc_info=True)
            Schedule.objects.filter(pk=obj.pk).delete()
        deleted += 1
    return deleted > 0


def sync_schedule(schedule, save=True):
    """把一条 InspectSchedule 同步成 django-q2 Schedule。

    Returns:
        bool —— 是否成功同步 (enabled=False 时返回 True 表示"已确保不在跑")
    """
    Schedule = _django_q_schedule_model()
    if Schedule is None:
        return False

    from ..models import InspectSchedule

    # 先删旧的 —— 改 cron / 改实例列表都要靠这个
    unsync_schedule(schedule.id)

    if not schedule.enabled:
        if save:
            schedule.q_schedule_name = ""
            InspectSchedule.objects.filter(pk=schedule.pk).update(q_schedule_name=schedule.q_schedule_name)
        return True

    cron = (schedule.cron_expression or "").strip()
    if not cron:
        logger.warning("定时配置 #%s cron 为空, 跳过同步", schedule.id)
        return False

    name = q_schedule_name(schedule.id)
    try:
        Schedule.objects.create(
            name=name,
            func=SCHEDULED_RUN_FUNC,
            # ⚠️ args 必须是 **Python tuple 的字面量表示**, 不是 JSON 数组!
            # django_q/scheduler.py 里是:
            #     args = ast.literal_eval(s.args)
            #     if type(args) is not tuple:
            #         args = (args,)        # ← 单值会被包成 tuple
            #     async_task(s.func, *args, **kwargs)
            # 写成 json 数组 "[2]" → literal_eval 得到 list [2] → 不是 tuple →
            # 被包成 ([2],) → 目标函数收到的是 **列表** [2] 而不是 id 2 →
            # TypeError: int() argument must be ... not 'list'
            # 正确: "(2,)" → literal_eval → (2,) → 是 tuple → 直接展开 → 收到 int 2
            args=str((schedule.id,)),
            # ⚠️ django-q2 的 schedule_type 是**单字符枚举**, 不是字符串!
            #    合法值: O(Once)/I(Minutes)/H(Hourly)/D(Daily)/W(Weekly)/
            #            BW/B(Monthly)/BM/Q/Y/**C(Cron)**
            #    写成 "cron" 会 DataError(1406): Data too long for column 'schedule_type'
            #    (实测踩到, 字段 max_length=2)
            schedule_type=SCHEDULE_TYPE_CRON,
            cron=cron,
            repeats=-1,
            # ⚠️ 必须是**本环境自己的** cluster 名 (见 _cluster_name 的注释)
            cluster=_cluster_name(),
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("同步 django-q2 Schedule 失败 schedule=%s", schedule.id)
        logger.warning("同步失败: %s", exc)
        return False

    if save:
        schedule.q_schedule_name = name
        InspectSchedule.objects.filter(pk=schedule.pk).update(q_schedule_name=schedule.q_schedule_name)
    logger.info("已同步定时巡检 #%s cron=%s name=%s", schedule.id, cron, name)
    return True


def sync_all_schedules():
    """全量同步 (部署后跑一次 / 改了配置跑一次)。

    Returns:
        dict —— {"ok": n, "fail": n, "skipped": n}
    """
    from ..models import InspectSchedule

    stat = {"ok": 0, "fail": 0, "skipped": 0}
    for schedule in InspectSchedule.objects.all():
        if not schedule.enabled:
            unsync_schedule(schedule.id)
            stat["skipped"] += 1
            continue
        if sync_schedule(schedule, save=False):
            schedule.q_schedule_name = q_schedule_name(schedule.id)
            InspectSchedule.objects.filter(pk=schedule.pk).update(q_schedule_name=schedule.q_schedule_name)
            stat["ok"] += 1
        else:
            stat["fail"] += 1
    logger.info("定时巡检全量同步完成: %s", stat)
    return stat


def describe_schedule(schedule):
    """给人看的状态描述 (页面 + 通知都用它)。"""
    Schedule = _django_q_schedule_model()
    name = q_schedule_name(schedule.id)
    exists = False
    next_run = None
    if Schedule is not None:
        obj = Schedule.objects.filter(name=name).first()
        if obj:
            exists = True
            next_run = obj.next_run
    return {
        "name": name,
        "registered": exists,
        "next_run": next_run,
        "cron": schedule.cron_expression,
        "enabled": schedule.enabled,
    }


# ===========================================================================
# Phase 2: 定时指标采集
# ===========================================================================
#
# CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 2 @ 2026-10-29 @ mavis
# 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md
#
# 为什么需要它:
#   趋势线要靠**连续采样点**连起来。只靠"巡检结束顺手采一条"的话,
#   没有巡检的那段时间就是空的, 曲线会断成一段一段。
#   独立的定时采集保证水位点密度稳定。

## django-q2 任务路径
METRICS_COLLECT_FUNC = "sql.extensions.sql_inspect.tasks.collect_all_metrics"
## django-q2 任务名 (全局唯一, 不带实例 id)
METRICS_Q_NAME = "sql_inspect_metrics"
## 默认采集频率
##
## Phase 3 改动 (2026-10-30): */10 → */1
##   起因: 产品负责人指出"定时巡检错过了某个负载区间, 巡检就没作用了"。
##   巡检是**抽样**, 采样越密, 越不容易漏掉负载尖峰。
##   成本实测: 一次采集 ~26ms (134 dev, 140 张表) → 1 分钟一档 = 0.04% 开销。
##   ⚠️ 必须配套保留期清理 (tasks.py::collect_all_metrics 里做), 否则表会膨胀。
METRICS_DEFAULT_CRON = "*/1 * * * *"


def metrics_cron():
    """定时采集的 cron (可用环境变量改)。"""
    return (
        getattr(settings, "CUSTOM_SQL_INSPECT_METRICS_CRON", "")
        or METRICS_DEFAULT_CRON
    ).strip()


def sync_metrics_schedule(enabled=True, save=True):
    """把定时指标采集同步成 django-q2 Schedule。

    Args:
        enabled: False 表示停用 (会删掉 django-q2 Schedule)
        save: 是否把状态写回 (目前没有对应的模型字段, 恒为 True 即可)

    Returns:
        bool —— 是否成功
    """
    Schedule = _django_q_schedule_model()
    if Schedule is None:
        return False

    # 先删旧的 (django-q2 的 cron 改不了, 只能删了重建)
    for obj in Schedule.objects.filter(name=METRICS_Q_NAME):
        try:
            Schedule.delete(obj)
        except Exception:  # noqa: BLE001
            logger.warning("删 django-q2 Schedule 失败 name=%s", METRICS_Q_NAME, exc_info=True)
            Schedule.objects.filter(pk=obj.pk).delete()

    if not enabled:
        return True

    cron = metrics_cron()
    if not cron:
        logger.warning("定时指标采集 cron 为空, 跳过同步")
        return False

    try:
        Schedule.objects.create(
            name=METRICS_Q_NAME,
            func=METRICS_COLLECT_FUNC,
            # ⚠️ 无参函数 → args 必须是 "()" (tuple 字面量), 见 sync_schedule 的注释
            args="()",
            schedule_type=SCHEDULE_TYPE_CRON,
            cron=cron,
            repeats=-1,
            cluster=_cluster_name(),
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("同步定时指标采集失败")
        logger.warning("同步失败: %s", exc)
        return False

    logger.info("已同步定时指标采集 cron=%s name=%s", cron, METRICS_Q_NAME)
    return True


def describe_metrics_schedule():
    """定时指标采集的状态 (体检用)。"""
    Schedule = _django_q_schedule_model()
    exists = False
    next_run = None
    if Schedule is not None:
        obj = Schedule.objects.filter(name=METRICS_Q_NAME).first()
        if obj:
            exists = True
            next_run = obj.next_run
    return {
        "name": METRICS_Q_NAME,
        "registered": exists,
        "next_run": next_run,
        "cron": metrics_cron(),
    }
