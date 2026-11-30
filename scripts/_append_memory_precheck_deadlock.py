# -*- coding: utf-8 -*-
"""把 2026-11-30 gh-ost 尾巴修复的 3 条踩坑 append 到 agent memory MEMORY.md

纪律: 二进制读写 (文本模式会把 CRLF 转 LF / 破坏编码), 追加段内 \xef\xbf\xbd 计数必须为 0
"""
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PATH = os.path.expanduser("~/.minimax/agents/mavis/memory/MEMORY.md")

ENTRY = """
### 134 dev 跑 pytest 必须加 --reuse-db（MySQL connection_control 会把建库连接延迟 600 秒）(2026-11-30)
Type: project-context

- **规则**：在 134 dev（`/opt/archery/prod`）跑 pytest **一律加 `--reuse-db`**。
  形状：`python scripts/_pytest134.py "tests/" --deselect tests/test_sql_inspect_tasks.py --reuse-db`
- **根因**：`archery/settings.py` 把测试库名固定成 `test_archery`（`DATABASES.default.TEST.NAME`）。
  不加 `--reuse-db` 时 pytest-django 会 DROP + CREATE 这个库；134 dev 的 MySQL 8.0.22 装了
  `connection_control` 插件（`connection_control_min_connection_delay=600000` ms = 10 分钟，
  `connection_control_failed_connections_threshold=3`），
  建库过程里新开的连接被插件**延迟 600 秒** —— 表现是 pytest 挂在建库阶段、CPU 时间不涨、看着像死锁。
- **判据**：MySQL `information_schema.PROCESSLIST` 里那条连接的 `command` = `Connect`、
  `state` = `Waiting in connection_control plugin`。
  同一台机用 mysql 客户端**新开连接是秒进** ⇒ 不是「连接数打满」，是插件在延迟。
- **不要**：别去调 MySQL 的 connection_control 参数、别改 dbops 账号权限 ——
  134 dev 的 MySQL 与 DolphinScheduler / SeaTunnel 共用，属于「除目标组件外一律不许变更」的范围。
  绕行方案就是 `--reuse-db`（测试库已存在，直接复用）。

### Django JsonResponse 里的中文会被 json 转义 —— 断言要 json.loads (2026-11-30)
Type: project-context

- **规则**：断言 Django `JsonResponse` 里的中文，**不能**写
  `assert "重跑预检未通过" in resp.content.decode()` —— JsonResponse 默认 `ensure_ascii=True`，
  中文被转成 `\\uXXXX`，字节里根本没有中文字符。
  正确写法：`json.loads(resp.content.decode("utf-8"))["error"]`。
- **顺带**：Django 的 `JsonResponse` **没有 `.json()` 方法**（那是 requests / DRF 的），
  写成 `resp.json()` 会 AttributeError。

### pytest 里跑 detail 视图必须隔离 lazy auto-enable（否则真连库跑预检） (2026-11-30)
Type: project-context

- **规则**：Archery 的 `sql/views.py` `detail()` 渲染时带 **lazy auto-enable**：
  工单 `enable_gh_ost=True` 且 `status == workflow_review_pass` 且**没有** ghost task 时，
  会真调 `_enable_ghost_for_workflow()` → 连实例 → 跑 6 项预检 → 可能建真 task。
  单测里不隔离就会去连真库（本例连的是 134 dev 上真实在跑的 MySQL，pytest 表现为长时间挂住）。
- **单测隔离三件套**：
  ① `monkeypatch.setattr(ghost_views, "_enable_ghost_for_workflow", lambda *a, **k: {"ok": True, ...})`
     —— `sql/views.py` 是在**函数体内** `from ... import _enable_ghost_for_workflow`，
     所以按模块属性 patch 有效；需要真函数时先把原函数存一份再用。
  ② `monkeypatch.setattr(table_risk, "build_big_table_alert", lambda **kw: None)`（大表检测会连库）。
  ③ 实例指向**不可达端口**（如 127.0.0.1:1）—— 漏网的连接立刻 refused，而不是干等连接超时。
- **同源 entry**：与「配置类上线的四件套」同源 —— 改前先量影响面，别让单测去碰真环境。
"""

with open(PATH, "ab") as f:
    f.write(ENTRY.encode("utf-8"))

with open(PATH, "rb") as f:
    data = f.read()

tail = data[-len(ENTRY.encode("utf-8")):]
bad = tail.count(b"\xef\xbf\xbd")
print("MEMORY.md size =", len(data))
print("追加段长度 =", len(ENTRY.encode("utf-8")))
print("追加段内 \\xef\\xbf\\xbd 计数 =", bad, "(必须为 0)")
if bad:
    sys.exit(1)
print("OK")
