# -*- coding: utf-8 -*-
"""往 agent memory (MEMORY.md) 追加两条跨项目踩坑 —— 二进制追加, LF 行尾, 带断言。

为什么不用 memory 工具: 本轮 memory 工具的 operation/target 参数一直不生效
(反复返回 user memory 的 read 结果), 故直接按该文件既有格式追加。
"""
import os

P = os.path.expanduser("~/../.minimax/agents/mavis/memory/MEMORY.md")
P = r"C:\Users\hly\.minimax\agents\mavis\memory\MEMORY.md"

E1 = """<!-- mem-append-reason: 跨项目通用的「页面断言假阴性」根因, 任何 HTML/模板渲染 + 断言脚本都会重犯 -->
### HTML 注释会原样输出到页面 —— 别把断言要查的字符串写进注释 (2026-11-23)

**规则**：HTML 注释（`<!-- -->`）会**原样**出现在渲染结果里。
所以「页面里不应出现 X」的断言，**模板注释里绝不能写 X 的字面量**。

**机制**：注释进了 DOM，浏览器照样渲染出来（只是看不见），抓 HTML / 抓 innerText / 整页 grep 都能抓到。
⇒ 断言「整页不再出现 `wf#None`」时，模板里哪怕只是**注释**写了
`<!-- target_workflow 为 None 时不渲染 'wf#None () -> /' -->`，断言也会被自己的注释绊住。

**证据**（2026-11-23 Archery E8 详情页展示修复）：
- 第一次：修 `wf#None` 时注释里写了 `wf#None` → 渲染页里出现 4 处 → 134 dev 演练报 2 个假 FAIL；
- 第二次：**同一天**修 `(未识别)` 时注释里又写了 `(未识别)` → 110 prod 真实 HTTP 复验又报一次假阴性。
  同一个坑踩两遍，第二次才改成「单测把所有断言要查的字面量都列一遍」。

**排查手法**：断言失败时，**先把命中位置逐个打出来看上下文**（`grep -o` / 打印命中前后 100 字符），
一眼就能看出是注释还是真渲染逻辑 —— 别急着改渲染代码。

**应用**：
1. 写模板注释时避开所有断言要查的串；
2. 加一条**单测**锁住：模板文本里不许出现那些字面量（比人工检查可靠）；
3. 断言要查的串集中成一张清单，模板侧和断言侧都引用同一张清单 —— 别各写各的。

**关联**：见 memory「Django 模板里 default 过滤器的兜底值会被提前解析」——
那条是**模板运行时**踩的，这条是**页面断言**踩的，都是「看起来像渲染 bug，其实是别的问题」。
"""

E2 = """<!-- mem-append-reason: 跨项目通用的 shell 断言假阴性根因, 任何写验证脚本的场景都会重犯 -->
### `set -o pipefail` + `grep -q` = 假阴性（SIGPIPE 141） (2026-11-23)

**规则**：**不要用 `printf '%s' "$BODY" | grep -qF "$needle"` 做「内容有没有 X」的断言**。
改成 **直接 grep 文件**：`grep -qF "$needle" "$FILE"`。

**机制**（三步连环）：
1. `grep -q` 找到**第一个**匹配就立刻退出；
2. 上游 `printf` 还在写管道 → 收到 **SIGPIPE** → 退出码 **141**；
3. `set -o pipefail` 下 pipeline 退出码取**最右边的非零** → 变成 **141 而不是 0**
   ⇒ 「页面里有没有 X」这个断言**恒为「没有」**。

**证据**（2026-11-23 Archery E8 110 prod 真实 HTTP 验证）：
本机 locale = `en_US.UTF-8`、页面完全正常，但 **6 个「应当出现」的断言全判 MISS**，
差点误判成"修复没生效"重新改代码。改用文件直查后 9/9 全过。

**附带同款干扰项**：文件名叫中文 + 用 `wc -c` 读字节数，也会一起误导排查。
**排查手法**：先把命中的上下文逐个打出来看，别只看计数。

**应用**：
1. 断言脚本里凡是「查文件内容」，一律**文件直查**，不要 `printf | grep`；
2. `grep -cF` 计数要 `|| echo 0` 兜住「无匹配返回 1」的退出码；
3. 写完断言脚本，**先验一次「本该 MISS 的确实 MISS、本该 HIT 的确实 HIT」**——
   全 MISS 往往不是页面错，是断言写错。

**关联**：见 memory「归档脚本失败判定不能靠 `tail -n 1`」——
那条是**内容本身不含目标串**，这条是**管道退出码被 SIGPIPE 污染**，但症状都是「判定永远失真」。
"""

data = open(P, "rb").read()
before = len(data)

for name, entry in (("E1", E1), ("E2", E2)):
    e = entry.encode("utf-8")
    assert e not in data, "%s 已存在，跳过以免重复" % name

# 追加：文件末尾统一用 LF
if not data.endswith(b"\n"):
    data += b"\n"
data += ("\n" + E1 + "\n" + E2).encode("utf-8")

open(P, "wb").write(data)
print("OK  %d -> %d bytes (+%d)" % (before, len(data), len(data) - before))

# 回读校验
chk = open(P, "rb").read().decode("utf-8")
for name, entry in (("E1", E1), ("E2", E2)):
    assert entry.strip() in chk, "%s 回读失败" % name
print("回读校验通过：E1 / E2 均已落盘")
