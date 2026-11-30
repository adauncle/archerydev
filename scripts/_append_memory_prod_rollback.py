# -*- coding: utf-8 -*-
"""把生产发布纪律的 2 条踩坑 append 到 agent memory MEMORY.md (二进制读写)"""
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PATH = os.path.expanduser("~/.minimax/agents/mavis/memory/MEMORY.md")

ENTRY = """
### 生产上「造数据做验证」必须显式 transaction.set_rollback(True)（atomic 块正常结束是**提交**）(2026-11-30)
Type: project-context

- **规则**：在生产库上用 Django 造临时数据做验证时，
  `with transaction.atomic():` 块**正常结束会提交** —— 只在块尾写一句「待会回滚」是假的，
  临时工单会**真留在生产库**。必须显式 `transaction.set_rollback(True)`，
  并且**回滚后再查一次计数**核对归零（别只信"我标记了回滚"）。
- **配套**：验证脚本里凡是"造临时对象"的，`make_*` 工厂要带一个短 tag 前缀，
  回滚后按前缀查残留；产物数量对不上就是回滚没生效。
- **证据**：2026-11-30 gh-ost 尾巴修复上 110 prod —— 第一版脚本忘了 set_rollback，
  临时工单会落库；改成显式回滚后，生产复验 12/12 通过且
  `workflow_name LIKE 'pdv%'` = 0、`table_name LIKE '%prod_verify%'` = 0。

### 生产表的 CharField 长度上限比 dev 严 —— 演练数据名要短 (2026-11-30)
Type: project-context

- **规则**：在生产库造演练数据时，字段长度上限按生产 schema 算，别按 dev 的直觉。
  例：`SqlWorkflow.workflow_name` 上限约 50 字符，
  带长前缀（如 `[prod-verify-xxx]`）会报 `Data too long for column`（MySQL 1406）。
  临时 tag 用短前缀（`pdv-`）+ 后缀 timestamp。
- **旁证**：dev 与生产的 schema 可能有差异，**部署验证脚本要能在两边跑** —— 脚本要短、
  字段要少、名字要短。
"""

with open(PATH, "ab") as f:
    f.write(ENTRY.encode("utf-8"))

with open(PATH, "rb") as f:
    data = f.read()

tail = data[-len(ENTRY.encode("utf-8")):]
bad = tail.count(b"\xef\xbf\xbd")
print("MEMORY.md size =", len(data))
print("追加段内 \\xef\\xbf\\xbd 计数 =", bad, "(必须为 0)")
if bad:
    sys.exit(1)
print("OK")
