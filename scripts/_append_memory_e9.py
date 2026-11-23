# -*- coding: utf-8 -*-
"""agent memory 追加 —— 展示层缺陷先查数据源头, 别在模板里打补丁。

⚠ 为什么直接写文件而不是用 memory 工具: 本轮 memory 工具的 operation/target
   参数一直不生效 (反复返回 user memory 的 read 结果), 故按该文件既有格式追加。
"""
P = r"C:\Users\hly\.minimax\agents\mavis\memory\MEMORY.md"

ENTRY = """<!-- mem-append-reason: 跨项目通用的「模板层打补丁掩盖了数据源头 bug」的教训, 任何 Django/模板渲染项目都会重犯 -->
### 页面出现「多出来的条目 / 不该有的占位」时, 先查数据源头, 别在模板里加分支 (2026-11-23)

**规则**：模板/页面出现「多出来的条目」「不该有的占位符」这类缺陷时,
**先查 view/query 喂了什么数据**, 模板层加分支是**最后手段**。

**机制**：模板分支只是把「数据不对」翻译成「渲染得体面」——
**数据还是错的**, 下游统计、口径、告警会继续按错数据算;
而且会留下一堆用户根本不关心的行(噪音没消除, 只是换了说法)。

**证据**（2026-11-23 Archery 详情页跨库同步块, E8 → E9）:
- E8 修的是「怎么渲染」: 模板无条件渲染 `wf#{{ h.target_workflow_id }}`, target 为 None 时
  渲染成 `wf#None () → /` ⇒ E8 加了
  `{% if h.target_workflow_id %} ... {% else %}未生成镜像工单{% endif %}` 分支,
  `wf#None` 确实不见了, **但页面仍然列着 4 条用户根本不关心的「未生成镜像工单」**。
- E9 查 git 考古发现: 2026-09-02 的**原始模板根本没有 else 分支** ——
  设计前提是「这个块只列镜像工单, 每行必有」;
  真正的 bug 在 view 层 `filter(source_workflow_id=...)` 少了 `.exclude(target_workflow_id=None)`。
  ⇒ 改 view **一行 query**, 模板不用加分支, 4 条噪音直接消失。

**做法**:
1. 页面出现「多出来的条目」时, 先 `git show <旧commit>:<template>` 看**原始实现**对这块的假设 ——
   模板无条件渲染 `{{ x.id }}` 通常意味着「x 一定存在」, 那问题在**喂数据的地方**;
2. 发现模板里加了分支来兜住某个 `None` 时, 立刻回头问:
   **那个 None 是不是根本不该出现在这个列表里？**
3. 加分支前先量化: 这批多出来的条目在现网有多少条、涉及多少个页面
   (把「修复影响面」变成一个数字, 而不是凭感觉)。

**边界**：分支不是不能用 —— 真正的**单条数据缺失**该用分支兜住;
判据是「这个 None 是**个体异常**还是**整类不该在的记录**」。
前者分支, 后者过滤。

**关联**：memory「上线后验证要对着上线前基线比」—— 上线前基线能直接暴露
「模板无条件渲染某个值」这个设计假设; memory「HTML 注释会原样输出到页面」——
在模板里加注释/分支时更要当心别把断言要查的字面量写进去。
"""

data = open(P, "rb").read()
if ENTRY.strip().encode("utf-8") in data:
    print("SKIP  已存在, 不重复追加")
    raise SystemExit(0)
if not data.endswith(b"\n"):
    data += b"\n"
data += ("\n" + ENTRY).encode("utf-8")
open(P, "wb").write(data)
print("OK  agent memory 已追加 (%d -> %d bytes)" % (0, len(data)))

# 回读校验
chk = open(P, "rb").read().decode("utf-8")
assert ENTRY.strip()[:60] in chk
print("回读校验通过")
