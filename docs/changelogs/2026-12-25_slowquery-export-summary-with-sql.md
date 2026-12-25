# 报告导出：建议摘要补上可执行语句（索引 DDL / 改写 SQL）

- 日期：2026-12-25
- 影响面：慢查「分析报告」的导出整改单（xlsx「整改清单」sheet 的「建议摘要」列、csv 的「建议摘要」列）
- 触发场景：用户拿到整改单要直接交给开发执行

---

## 1. 症状

导出的「整改清单」里，「建议摘要」列只有一句人话：

```
【P1】扫描放大比 272,897 —— 扫描行数远多于返回行数
```

要拿**到底要执行的语句**，得再去「建议明细」sheet 里翻（xlsx 才有这一列），或者回平台看报告。
**csv 更糟** —— csv 只有「整改清单」一张表、15 列，**建议摘要就是唯一承载建议内容的地方**，
不含语句 ⇒ csv 使用者根本拿不到可执行的东西。

## 2. 根因

`exporter._summary_of()` 只取**最靠前那条建议**的标题与说明，语句（`ddl_sql` / `rewrite_sql`）
虽然在明细行里带着，却没进摘要：

```python
top = suggestions[0]
text = "【%s】%s" % (severity, title)
text += " —— %s" % detail
```

另外两个约束让「加语句」不能只是简单拼接：

- 摘要总长被截到 500 字符 ⇒ **说明在前、语句在后的话，语句会被截掉**（而语句才是要执行的东西）；
- **索引顾问的建议是 P1/inferred，排在 measured 的 P0 后面** ⇒ 只看最靠前那条建议，
  就拿不到唯一带 DDL 的那条（实测：P0「扫描放大比」在前，索引 DDL 在第 3 位）。

## 3. 修法

| 项 | 处理 |
|----|------|
| 语句来源 | 新增 `_statements_of()`：**遍历全部建议**收集语句（一条建议最多取一条，DDL 优先于改写 SQL）⇒ 不再受"第一条没语句"影响 |
| 摘要结构 | 固定为「等级+标题 ｜ 语句 ｜ 说明」—— **语句在前**，预算不够时先截说明 |
| 长度预算 | 「说明」部分 ≤500 字符（沿用 `MAX_CELL_SUMMARY`）；单条语句 ≤600 字符（`MAX_SUMMARY_STATEMENT`，超长带截断标记，完整内容在「建议明细」sheet 里）；最多带 2 条语句（`MAX_SUMMARY_STATEMENTS`） |
| 渲染器 | xlsx **不再二次截断** summary —— 预算统一在算值处（`_summary_of`）做，否则四种格式口径分叉、且语句会被渲染器截掉 |
| 压行 | 语句里的换行/制表符/连续空格压成一行，但**只压引号外**（`_one_line` 扫描引号状态，认 `\'` 与 `''` 两种转义）—— 引号里的字面量一个字不动，压掉就等于改了 SQL |

## 4. 验证（110 prod 真实数据 + 134 dev 单测）

### 4.1 prod 真实批次（新代码单独加载渲染，**零写入 / 零留痕 / 未改线上文件**）

批次 8（实例「prod core for etc慢日志」，1 条 SQL、8 条建议，其中带语句的：改写 SQL 3 条、索引 DDL 1 条）：

```
【P1】扫描放大比 272,897 —— 扫描行数远多于返回行数
｜ 索引DDL：ALTER TABLE `hly_billing`.`invoice_waybill_consume`
  ADD INDEX `idx_invoice_waybill_consume_num` (`num`), ALGORITHM=INPLACE;
｜ 改写SQL：select COUNT(1) from invoice_waybill_consume where (num = 'MP2025111700304R1')
｜ 说明：该 SQL 平均每次扫描 44,046,827,520 行、只返回 161,404 行，扫描放大比 272,897。通常是过滤条件没走索引…
```

- csv 用 `csv` 模块正经解析：「建议摘要」列 **371 字符**，含 `索引DDL：` ✓、含 `改写SQL：` ✓
- **xlsx 与 csv 的摘要逐字节一致** ✓（算值处统一 ⇒ 四种格式同口径）

### 4.2 134 dev 单测（`tests/test_slowquery_exporter.py`）

新增 6 条断言：

1. 摘要含索引 DDL，且语句**完整**（含 `ALGORITHM=INPLACE`）
2. 摘要含改写 SQL
3. 说明很长时**先截说明、不截语句**
4. 语句压成一行（引号外折叠）
5. **字面量里的空格/制表符一个字不动**（`'a  b'` / `'x\ty'` 原样保留）
6. csv 的「建议摘要」列带语句

改写 1 条旧断言：`test_xlsx_summary_truncated` → `test_xlsx_summary_not_truncated_by_renderer`
（渲染器不再二次截断；长度预算在算值处）。

## 5. 影响与边界

- 只改呈现层：判据、等级、证据等级、SQL 脱敏规则一律不动。
- 「建议明细」sheet 的「改写建议SQL」「索引DDL」两列保留（完整内容在那儿）。
- markdown / html 导出**本来**就逐条渲染语句（`改写建议` / `索引建议（DDL，平台未执行）`），本次不变。
- 摘要里最多 2 条语句，超出的在「建议明细」sheet 里全有。
- 存量条目不受影响（导出是实时渲染，不依赖存量文案）。

## 6. 遗留

无。已上线 110 prod（见 §7）。

## 7. 已上线 110 prod（2026-12-25）

授权：用户 2026-12-25 明确同意「现在就推 prod」。

### 7.1 落位

| 项 | 内容 |
|----|------|
| 改动文件 | `sql/extensions/slowquery_analyzer/services/exporter.py`（本次改动只落在这一个文件） |
| 备份 | `/dbdata/archery_v114_c9236a0/_bak_export_summary_20261225/exporter.py.orig` |
| 上线前 md5 | `2930cbd21fc791959d16fc70ea15645f` —— **必须等于仓库 HEAD~1（旧版）** 才允许覆盖，否则脚本中止 |
| 上线后 md5 | `9967adbbd415d86c3bc48980d4bac0a2` —— 等于仓库 HEAD（`88ae67c`） |
| 属主 / 权限 | `archery:archery` 664（SELinux 上下文与原文件一致） |
| 语法自检 | 以 `archery` 用户 `py_compile` → OK |
| 重启 | `archery-v114-gunicorn` + `archery-v114-qcluster`（10:47:02 起 active）；探活 `/login/` 200 |

回滚：把 `_bak_export_summary_20261225/exporter.py.orig` 拷回原位 → 重启上述两个服务。

### 7.2 验证 A（只读，不走 HTTP 导出端点 → 不产生留痕）

prod 真实批次 8（hly_billing，1 条 SQL），直接调部署文件里的 `exporter.build_data/render_*`：
**PASS 13 / FAIL 0**

- 摘要含「索引DDL：」且语句正文一致 ✓
- 摘要含「改写SQL：」且语句正文一致 ✓
- csv 与 xlsx 摘要**逐条逐字节一致** ✓
- markdown / html 渲染正常（语句本来就在建议段里，本次未改）✓
- **零写入核对**：items 总数 30 → 30 不变、`export_log` 长度不变 ✓

### 7.3 验证 B（真 HTTP，打的是**运行中的** gunicorn）

造真 session + `requests` 打 `127.0.0.1:9123`（走完整中间件/装饰器/视图链路，
证明在线进程用的就是新代码，而不是"磁盘上的文件是对的"）：
**PASS 11 / FAIL 1**

- csv 导出 200 / 1289 字节，表头含「建议摘要」，命中 `索引DDL：` 1 行、`改写SQL：` 1 行 ✓
- xlsx 导出 200 / 10313 字节，「整改清单」sheet 摘要列命中可执行语句 ✓
- md / html 导出 200 且内容正常 ✓
- 唯一 FAIL 是探针自己把列表页 URL 写成 `/slowquery/analysis/list/`（实际路由是 `/slowquery/analysis/batches/`）⇒
  用正确 URL 复核：`batches` / `batch/8` / `progress/8` / `item/8` **四个页面全部 200** ✓
- 副作用（设计内）：`export_log` 1 → 5（本次导出了 4 个格式，各留一条痕）；批次 8 条目数 1 → 1，业务数据未动 ✓

### 7.4 附带的执行坑

- 部署脚本末尾用 `systemctl status | head -8` 会因 `pipefail` + SIGPIPE（退出码 141）提前终止，
  末尾的端口探活没跑到 —— **部署脚本里不要用 `| head`**（分开跑，或加 `|| true`）。
- 登录页 POST 走本地账号失败时不要纠结表单：仓库里已有更稳的做法 ——
  `Client().force_login()` 造真 session + `requests` 带 cookie 打运行中的 gunicorn。

