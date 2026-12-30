# -*- coding: utf-8 -*-
"""慢查日志采集 —— 模板标签。

## CUSTOM-MODIFIED: 2026-12-30 新增 @ mavis
## 关联设计: docs/designs/2026-12-30_slowquery-collect-now-design.md §6
## 关联变更: docs/changelogs/2026-12-30_slowquery-collect-now.md

只暴露一个标签：**采集功能当前是否可用**。

为什么需要它（而不是在模板里直接判）：
    「按钮要不要渲染」要同时看两件事 ——
      ① 用户有没有 ``sql.slowquery_collect`` 权限（模板里的 ``perms`` 就能判）；
      ② 服务端有没有把采集**配起来**（总开关 + 目标主机，**只有服务端知道**）。
    ② 在模板里没法直接读 settings ⇒ 抽一个标签出来,
    避免「按钮显示了但点下去必然报『未启用』」。
"""

from django import template

register = template.Library()


@register.simple_tag
def slowquery_collect_enabled():
    """采集功能是否可用（总开关 + 目标主机都配了才为真）。

    :return: bool
    """
    # 延迟 import —— 模板标签在 app 加载期就会被注册，
    # 此时 collect 模块可能还没准备好（它 import 了 django_q.tasks）。
    from sql.extensions.slowquery_analyzer.services import collect as collect_service

    try:
        return bool(collect_service.is_enabled())
    except Exception:  # pragma: no cover - 配置异常时按"不可用"处理
        return False
