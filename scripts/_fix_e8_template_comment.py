# -*- coding: utf-8 -*-
"""改掉模板注释里的 'wf#None' 字面量 (HTML 注释会原样输出到页面, 会污染整页断言)。"""
import io

P = "sql/templates/detail.html"
d = io.open(P, "rb").read()

OLD = ("<!-- 2) target_workflow 为 None 时不渲染 'wf#None () -> /' -->").encode("utf-8")
NEW = ("<!-- 2) target_workflow 为 None 时显示「未生成镜像工单」, 不再渲染 wf# + None -->").encode("utf-8")

assert d.count(OLD) == 1, "命中数=%d" % d.count(OLD)
d = d.replace(OLD, NEW)

# 顺带体检: 整份模板里还有没有别的会原样输出的 'wf#None' 字面量
rest = d.count(b"wf#None")
assert rest == 0, "模板里还剩 %d 处 'wf#None' 字面量" % rest

io.open(P, "wb").write(d)
print("OK: 模板注释已改, 整份模板 'wf#None' 字面量 = 0, CRLF=%d bare_LF=%d"
      % (d.count(b"\r\n"), d.count(b"\n") - d.count(b"\r\n")))
