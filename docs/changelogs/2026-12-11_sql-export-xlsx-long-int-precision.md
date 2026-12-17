# 数据导出工单 XLSX 格式：大整数被截断（末几位变成 0），CSV 正常

> 日期：2026-12-11
> 类型：bugfix（数据导出 / 精度丢失）
> 影响模块：`sql/utils/sql_export.py`
> 关联：`docs/changelogs/2026-10-09_v0-sql-export-workflow.md`（数据导出工单 v0 设计）
> 触发工单：生产 **#63**「白名单漏配置明细（带账户id）」（2026-12-11 09:27 完成）

---

## 1. 症状

生产数据导出工单 **#63**（实例 `ETC-本地查询` / 库 `hly_accesscard` / XLSX 格式 / 2786 行），
下载后在 Excel 里打开：

- `车辆id`、`账户id`、`卡片id` 这几列的 **18 位整数末几位变成 0**
- 例：真值 `810000000000000101` → Excel 里显示 `810000000000000100`
- **同一份数据导成 CSV 就完全正常**

截图里 `B13` 单元格公式栏显示 `840000000000000100`，而同一行的 `卡号`（VARCHAR 列）
显示 `9000000000000051` 完全正常 —— **只有数值型的大整数被截断**。

---

## 2. 根因

### 2.1 两条写出路径拿的是同一份数据，差别只在最后一步

`sql/utils/sql_export.py`：

```python
def _save_csv(file_path, result, columns):
    w = csv.writer(f, quoting=csv.QUOTE_ALL)
    for row in result:
        w.writerow(["null" if v is None else v for v in row])   # ← csv.writer 内部 str(v), 完整

def _save_xlsx(file_path, result, columns):
    ws.append(["" if v is None else v for v in row])            # ← 原始 Python 值直接给 openpyxl
```

`result` 是**同一批行**（`engine.query()` 的 `result_set.rows`），
所以数据源没问题，**问题出在 XLSX 写出这一步**。

### 2.2 openpyxl 写数值时用 `"%.16g" % value`

openpyxl 3.1.5 `openpyxl/compat/__init__.py::safe_string()`：

```python
NUMERIC_TYPES = (int, float, Decimal)

def safe_string(value):
    if isinstance(value, NUMERIC_TYPES):
        return "%.16g" % value      # ← 16 位有效数字, 超过就截断
```

134 dev 实测（openpyxl 3.1.5）：

| 输入 | openpyxl 写进 XML 的值 |
|---|---|
| `810000000000000101` | `8.100000000000001e+17` ← **截断** |
| `840000000000000107` | `8.400000000000001e+17` ← **截断** |
| `9000000000000051`（16 位） | `9000000000000051`（刚好不截） |
| `999999999999999`（15 位） | `999999999999999` |
| `9007199254740993`（超 2^53） | `9007199254740992` ← 丢精度 |

生产 #63 导出文件的 XLSX 内部 XML（从 zip 里解出来的**实证**）：

```xml
<c r="B2" t="n"><v>8.100000000000001e+17</v></c>   <!-- 车辆id, 真值 810000000000000101 -->
<c r="D2" t="n"><v>8.200000000000001e+17</v></c>   <!-- 卡片id -->
<c r="F2" t="n"><v>8.300000000000001e+17</v></c>   <!-- 账户id -->
<c r="C2" t="inlineStr"><is><t>9000000000000051</t></is></c>  <!-- 卡号: VARCHAR 列, 走文本, 完好 -->
```

### 2.3 这不是「Excel 显示精度」的锅，是**数据真的被改写了**

Excel 的数值本身只有 15 位十进制有效数字（IEEE double 能精确表示的整数上限是
`2^53 = 9007199254740992`），所以 **18 位整数在 Excel 里存成数值必然丢精度**。
但丢得对不对取决于写成什么：

- 写成**数值** → 末几位被舍（用户看到的现象）
- 写成**文本** → Excel 一个字符都不会改

⇒ 正确做法是：**存不进 Excel 数值的，以文本写入**。

### 2.4 其余 XLSX 出口都免疫（已逐一核对）

| 出口 | 写什么 | 有大整数吗 | 中招 |
|---|---|---|---|
| `sql/utils/sql_export.py::_save_xlsx` | **数据导出工单的查询结果** | ✅ 车辆id / 账户id / 卡片id | ❌ **中招** |
| `sql/offlinedownload.py::save_xlsx` | 离线导出 | 全部先 `str()` 过 | ✅ 免疫 |
| `sql/views.py`（导出工单列表导出） | 工单元数据 | 无 | ✅ 免疫 |
| `sql/extensions/ddl_sync/views/__init__.py`（同步历史 / 操作日志） | 自增 ID + 文本 | 无 | ✅ 免疫 |

⇒ **只有「数据导出工单」的 XLSX 这一条路径有问题**。

### 2.5 134 dev E2E 追加发现：DECIMAL 金额同样丢精度（量级小但有效数字多）

引擎从 MySQL 读 `DECIMAL(20,4)` 回来的是**精确的 `Decimal`**（不是 float）：

```
amount  type=Decimal  repr=Decimal('12345678901234.5678')
```

第一版修法按「量级 ≥ 10**15」判定，**漏掉了这一类** ——
`12345678901234.5678` 量级只有 1.2e13（小于 10**15），但**有效数字有 18 位**，
存成数值照样被 `%.16g` 截成 `12345678901234.57`，**4 位小数直接丢 2 位**。

⇒ **判据必须是「有效数字位数」，不是「量级」**：
Excel 数值格只有 15 位有效数字，跟数有多大无关。

---

## 3. 修法

### 改动 1：新增 `_xlsx_cell_value()` —— 只把「Excel 存不下」的改写成文本

```python
_EXCEL_EXACT_INT_LIMIT = 10 ** 15
_EXCEL_MAX_SIGNIFICANT_DIGITS = 15


def _decimal_significant_digits(value: Decimal) -> int:
    """Decimal 的有效数字位数 (去掉末尾无意义的 0)。"""
    try:
        # normalize() 去掉末尾无意义的 0: 15.50 -> 15.5 (3 位), 100 -> 1E+2 (1 位)
        return len(value.normalize().as_tuple().digits)
    except Exception:
        return len(value.as_tuple().digits)


def _xlsx_cell_value(value):
    if value is None:
        return ""
    if isinstance(value, bool):        # bool 是 int 的子类, 必须先判
        return value
    if isinstance(value, int):
        return str(value) if abs(value) >= _EXCEL_EXACT_INT_LIMIT else value
    if isinstance(value, Decimal):     # 按有效数字位数判 (量级小也可能存不下)
        if _decimal_significant_digits(value) > _EXCEL_MAX_SIGNIFICANT_DIGITS:
            return str(value)
        return value
    if isinstance(value, float):       # 读库时就可能已丢精度; 超限转文本, 不被二次截断
        if abs(value) >= _EXCEL_EXACT_INT_LIMIT:
            if value.is_integer():
                return str(int(value))    # 避免科学计数法 (1e16 -> '10000000000000000')
            return repr(value)
        return value
    return value
```

**各类型的判据与理由**：

| 类型 | 判据 | 理由 |
|---|---|---|
| `int` | `abs(v) >= 10**15` | 16 位及以上整数，Excel 数值格存不下 |
| `Decimal` | 有效数字位数 `> 15` | 精确值，超过 15 位有效数字必被 `%.16g` 截断；与量级无关 |
| `float` | `abs(v) >= 10**15` | 刻意**不**按有效数字位数判，见下方「刻意为之」 |
| `bool` | 原样 | `bool` 是 `int` 的子类，必须先判 |
| `None` | `""` | 与原行为一致 |

**关于 `float` 为什么不按有效数字位数判**：
`0.30000000000000004` 这类计算出来的 double 的 repr 有 17 位有效数字，
按位数判会把它变成文本 —— 普通浮点列（单价、比率、均值）就不能求和了，
属于用小问题换大问题。float 的精度在**读库阶段**就已经丢过，
这里只保证「不再被 openpyxl 二次截断」，超限的转文本。

### 改动 2：`_save_xlsx()` 改用 `_xlsx_cell_value()`

```python
for row in result:
    ws.append([_xlsx_cell_value(v) for v in row])
```

### 不改动的部分

- **CSV 路径一行不动** —— `csv.writer` 本来就是 `str(v)`，CSV 一直是准的
- **不把所有值都改成文本** —— 只改「存不下」的那些；
  单价（15）、已漏收次数（46）、日期、小额金额（`1234.5678`）等仍然是数值，**仍然可以求和**
- 上游 Archery 的 `offlinedownload.py::save_xlsx` 不动（它本来就全 `str()`）
- 导出工单的审批流 / 通知 / 限行数等逻辑一行不动

### 副作用（可接受，且是 Excel 的标准做法）

- 超限值在 Excel 里**左对齐**，并带「数字以文本形式存储」的绿色小三角
  —— 这正是 Excel 导入 ID 列时的标准形态
- 这些列不能直接求和（ID 列本来也不该求和；金额列只有在超大额时才会文本化）

---

## 4. 验证

> 环境：134 dev（`172.20.2.134`，`/opt/archery/prod`，端口 9003）—— 唯一真跑场地。

### 4.1 单测 —— 26/26 通过

新增 `tests/test_sql_export_xlsx_precision.py`（26 项）：

| 组 | 覆盖点 |
|---|---|
| A | `_xlsx_cell_value()` 判定 —— 18 位 int、负数、bool、None、Decimal 各位数、float、str |
| B | ★ **真写 XLSX 再真读回来** —— 18 位整数**逐字相同**；对照组（openpyxl 原始写法）必须被截断（证明缺陷真实存在）；Decimal 金额 4 位小数一个不丢 + 对照组被截 |
| C | ★ CSV 路径不受影响 —— 同一份数据导 CSV 读回来仍是完整 18 位；CSV 与 XLSX 读出的值一致 |
| D | `_save_format_file()` 走 xlsx / csv 分支 —— zip 里的 xlsx 解出来值完整 |

### 4.2 134 dev 端到端 —— 14/14 通过

脚本 `scripts/_e2e_xlsx_precision_134.py`，走**真实导出工单路径**：

```
建库建表造数 (BIGINT / DECIMAL(20,4) / INT / VARCHAR)
  → 建 SqlExportWorkflow 工单 (export_format=xlsx)
  → do_sql_export(export_id)   ← 真实引擎取数 + 真实写文件 + 真实压缩
  → 解 zip → 读 xlsx → 与 DB 原始值逐字比对
```

| 项 | 结果 |
|---|---|
| E1 造数 | DB 原始值 == 构造值（形态与生产一致），且是 Python `int` |
| E2 导出 | status=5 / 文件存在 / 行数 4 / 通知被调用（已打桩，**不向真人发邮件**） |
| E3 ★ 精度 | 12 个大整数单元格（4 行 × 车辆id/卡片id/账户id）**逐字相同，差异 0**；末三位全部保持 |
| E4 类型 | VARCHAR 卡号完好；`次数` 仍是数值；`金额`（18 位有效数字）文本且 4 位小数一个不丢；`小额`（8 位有效数字）仍是数值且精确 |
| E5 CSV 对照 | CSV 值 == DB 原始值 == XLSX 值 |

E2E 产物的 XLSX 内部 XML（修复后）：

```xml
<c r="B2" t="inlineStr"><is><t>810000000000000101</t></is></c>   <!-- 车辆id: 文本, 一字不差 -->
<c r="C2" t="inlineStr"><is><t>9000000000000051</t></is></c>       <!-- 卡号 -->
<c r="F2" t="inlineStr"><is><t>12345678901234.5678</t></is></c>   <!-- 金额: 4 位小数保住 -->
<c r="G2" t="n"><v>1234.5678</v></c>                              <!-- 小额: 仍是数值 -->
<c r="H2" t="n"><v>10</v></c>                                    <!-- 次数: 仍是数值 -->
```

### 4.3 A/B 对照 —— 因果成立

把 134 dev 的 `sql/utils/sql_export.py` 换回改动前版本（`git show HEAD:sql/utils/sql_export.py`），
跑**同一套** E2E 脚本：

| 代码版本 | E2E 结果 | 大整数读回值 | XLSX 内部 XML |
|---|---|---|---|
| 改动前 | **11 PASS / 3 FAIL** | `8.100000000000001e+17` | `<c r="B2" t="n"><v>8.100000000000001e+17</v></c>` |
| 改动后 | **14 PASS / 0 FAIL** | `810000000000000101` | `<c r="B2" t="inlineStr"><is><t>810000000000000101</t></is></c>` |

改动前的 3 个 FAIL：

| 失败项 | 现象 |
|---|---|
| E3.1 大整数逐字相同 | 差异 **24** 处（4 行 × 车辆id/卡片id/账户id） |
| E4.3 超限 decimal 写文本 | `data_type=n val=12345678901234.57` —— 4 位小数丢 2 位 |
| E5.3 XLSX 值 == CSV 值 | XLSX `8.100000000000001e+17` vs CSV `810000000000000101` |

其中 **E5.3 正是用户报的现象本身**（「csv 格式导出字段数据没问题」——
CSV 一直是准的，XLSX 不是）。

改动前那份 XML 与**生产 #63 导出文件里的 XML 完全同形**（`<v>8.100000000000001e+17</v>`），
金额列也被截成 `<v>12345678901234.57</v>` —— 缺陷完整复现。
换回修复版复跑仍 14/14。

### 4.4 全仓回归

134 dev 全量 pytest（`--deselect tests/test_sql_inspect_tasks.py --no-migrations --reuse-db`）：

| | 通过 | 失败 | 耗时 |
|---|---|---|---|
| 改动前基线 | 786 | 7 | — |
| 改动后 | **812**（+26 = 新增单测全部） | **7** | 173.25s |

7 个失败**逐条与基线一致**，全部是钉钉 OA 线的既有夹具 bug
（`ext_group_dingtalk_auditor` 外键 1452）：

```
tests/test_dingtalk_oa_integration.py::test_dingtalk_driver_start_success_writes_running
tests/test_dingtalk_oa_integration.py::test_reconcile_force_fallback_after_3_failures
tests/test_dingtalk_person_notifier.py::TestDingdingPersonNotifierRouting::test_group_auditor_exact_match_uses_dingtalk_user_ids
tests/test_dingtalk_person_notifier.py::TestDingdingPersonNotifierRouting::test_cc_user_ids_merged
tests/test_dingtalk_person_notifier.py::TestDingdingPersonNotifierRouting::test_dept_id_resolves_to_user_list
tests/test_dingtalk_person_notifier.py::TestDingdingPersonNotifierRouting::test_current_audit_with_multiple_levels
tests/test_dingtalk_person_notifier.py::TestDingdingPersonNotifierRouting::test_inactive_auditor_skipped
```

⇒ **零回归**。

### 4.5 E2E 残留清理

E2E 造的东西已全部清理并复查：测试库 `archery_xlsx_e2e` 已删、
12 条 `[E2E]` 导出工单行已删、12 个导出文件已删、部署备份已删 —— 复查**残留 0**。

---

## 5. 110 prod 发布记录（2026-12-11 10:22~10:24）

> 产品负责人当轮明确授权；本次为**单文件**发布（无 migration、无模板改动）。

### 5.1 发布动作

| 项 | 值 |
|---|---|
| 备份锚点 | `/dbdata/archery_v114_c9236a0/_bak_xlsx_precision_20261211/sql_export.py` |
| 备份 md5 | `a67dc46c1b26e4aac2424a865e60148c`（= 改动前版本） |
| 发布前 md5 | `a67dc46c1b26e4aac2424a865e60148c` |
| 发布后 md5 | `8cdf6eded61cb44b4833ca32935e73bd`（md5 双向校验一致） |
| 属主 / 权限 | `archery:archery` / `664` |
| 重启 | `archery-v114-gunicorn` + `archery-v114-qcluster`，10:22:59 同时重启，均 `active` |
| journal | gunicorn 0 报错、qcluster 0 报错 |

### 5.2 生产验证 —— 16/16 通过

脚本 `scripts/_rerun_export63_110.py`：

| 组 | 内容 | 结果 |
|---|---|---|
| P1 部署校验 | prod 上的 `_xlsx_cell_value` 对 18 位大整数 / Decimal 产文本，15 位整数仍是数值 | 5/5 |
| P2 重跑前状态 | #63 status=5、旧文件仍在 | 2/2 |
| P3 重跑 | `do_sql_export(63)` 成功，行数 2786 与重跑前一致，旧文件未被覆盖/删除，**通知被调用但已打桩（没发邮件/钉钉）** | 5/5 |
| P4 ★ 端到端 | 解开新 zip 读 xlsx，把 `车辆id`/`卡片id`/`账户id` 三列与 **DB 原始值逐行逐列**比对 | **8358 个单元格，差异 0** |
| P5 CSV 对照 | CSV 路径未改动，值仍与 DB 一致 | 1/1 |

新文件第 2 行的原始 XML（生产实测）：

```xml
<c r="B2" t="inlineStr"><is><t>810000000000000101</t></is></c>   <!-- 车辆id -->
<c r="D2" t="inlineStr"><is><t>820000000000000105</t></is></c>   <!-- 卡片id -->
<c r="F2" t="inlineStr"><is><t>830000000000000106</t></is></c>   <!-- 账户id -->
```

### 5.3 生产导出工单 #63 重跑（通知打桩）

授权口径：**重跑 #63 但不发通知** —— 业务通知由业务侧负责人处理。

| 项 | 值 |
|---|---|
| 新导出文件 | `/dbdata/archery_v114_c9236a0/exports/hly_accesscard_20261211102407_b032cf5a.zip` |
| 大小 / 行数 | 701190 bytes / 2786 行（与重跑前一致） |
| 旧文件 | `hly_accesscard_20261211092641_62a991f9.zip` —— **保留未删** |
| 通知 | `notify_for_sql_export` 打桩，**未向申请人发送邮件/钉钉** |
| 工单字段 | 仅 #63 一行的 `file_path` / `file_size` / `finished_at` / `sys_time` 更新 |

### 5.4 零副作用对账

| 表 | 值 | 判定 |
|---|---|---|
| `DdlSyncAuditLog` | 39 | 与基线一致 |
| `DdlSyncPair` | 32 | 与基线一致 |
| `SqlWorkflow` / `SqlWorkflowContent` | 5230 / 5230 | 增量为 12-10~12-11 的业务工单执行，与本改动无关 |
| `DdlSyncHistory` | 473 | 增量为 12-10~12-11 业务工单产生的 `skipped` 审计行，与本改动无关 |
| `SqlExportWorkflow` | 63 | 本次**未新增行**，只更新 #63 一行 |

⇒ 本次在生产的全部痕迹 = **1 个文件替换 + 1 行工单字段更新 + 1 个新导出文件**。

---

## 6. 踩坑

1. **「Excel 精度不够」和「数据被改写」是两回事** —— 前者只能靠写文本绕开，
   后者是**文件里存的就是错的**（XML 里就是 `8.100000000000001e+17`）。
   ⇒ 排查时先 unzip XLSX 看 `xl/worksheets/sheet1.xml` 里的 `<v>`，
   别只看 Excel 界面的显示。
2. **同一个数据源、不同写出器，结果可以完全不同** —— CSV 用 `str(v)`、
   XLSX 用 openpyxl 的 `%.16g`。⇒ 「同一份数据 CSV 对 XLSX 错」这种描述，
   基本可以直接锁定到写出器，不用去怀疑查询。
3. **`bool` 是 `int` 的子类** —— `isinstance(True, int)` 是 True，
   写类型判断时**必须先判 bool**，否则 `True` 会被当成大整数判断的候选。
4. **判据要看「有效数字位数」，不是「量级」** —— 第一版按 `abs(v) >= 10**15` 判，
   漏掉了 `DECIMAL(20,4)` 的 `12345678901234.5678`（量级 1.2e13 但 18 位有效数字），
   4 位小数被截成 2 位。**是 134 dev 的 E2E 真跑抓出来的，纸面推演没发现。**
5. **小数末尾的 0 不是有效数字** —— `Decimal('15.50')` 只有 3 位有效数字
   （`normalize()` → `15.5`），`Decimal('100')` 只有 1 位（→ `1E+2`）。
   不去掉末尾 0 会把 `100` 误判成 3 位、`15.50` 误判成 4 位。
6. **float 不能按有效数字位数判** —— `0.30000000000000004` 的 repr 有 17 位，
   按位数判会变文本，普通浮点列就不能求和了。float 只按量级判（`>= 10**15`）。
7. **数值精度要在「读库」和「写文件」两段分别确认** —— MySQL 的 `DECIMAL`
   经 MySQLdb 回来是**精确的 `Decimal`**（不是 float），所以金额这类字段
   的精度损失确实发生在 openpyxl 这一段，修在这里是对的；
   但如果某天换成 float 列，精度就是在**读库**那一段丢的，写文件这层救不回来。
