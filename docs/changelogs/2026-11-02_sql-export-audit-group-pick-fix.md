# 数据导出工单：审批组选错资源组（静默猜 group_id 升序第一个）
- 日期：2026-11-02
- 模块：`sql`（数据导出工单 / 审批流）
- 关联：本次未改动 2026-11-02 的巡检基线改动，两者无关
- 状态：**134 dev 已真跑验证通过（A/B 对照 + 端到端闭环 + 浏览器验收）；代码待发 110 prod**
- 触发来源：产品负责人 11/2 16:56 在 110 prod 截图报「数据导出：审批组 大数据组 不对」

---

## 1. 现象

110 prod 工单 #35（`/sqlexportworkflow/35/`，实例「ETC-本地查询」，申请人 dhy）详情页：

| 行 | 显示 |
|---|---|
| 审批人 | 待审批: 大数据组 |
| **审批组** | **大数据组** |

产品负责人判断「大数据组不对」，要求查审批组的问题。

## 2. 根因：两层叠加

### 2.1 第 1 层 · 触发原因 —— admin 里的配置

`workflow_audit_setting` 表里这一行（生产实测）：

| workflow_type | group_id | 资源组 | audit_auth_groups | 审批组 |
|---|---|---|---|---|
| 4 (数据导出) | **13** | **prod 业务部** | **`'12'`** | **大数据组**（组里只有 syc 1 人）|
| 4 (数据导出) | 21 | prod core for etc 本地查询 | `'6'` | 研发组长 |
| 1 (SQL 查询) | 13 | prod 业务部 | `'3'` | DBA |

**同一个资源组，SQL 查询走 DBA，数据导出走大数据组**；
而 `'12'` 这个值跟 group_id=20「prod bigdata 查询」那行**一模一样** → 疑似复制粘贴配错。

### 2.2 第 2 层 · 放大原因 —— 代码在「静默猜」资源组

`sql/views.py` 两处**同样的逻辑、两份拷贝**：

- `sqlexportsubmit_v0`（提交页渲染）：`sql/views.py:2048-2055`
- `sqlexportsubmit_create`（提交端点）：`sql/views.py:2203-2212`

```python
all_groups = list(instance.resource_group.filter(is_deleted=0).order_by("group_id"))
selected_rg = None
for g in all_groups:
    if WorkflowAuditSetting.objects.filter(
        workflow_type=WorkflowType.SQL_EXPORT, group_id=g.group_id
    ).exists():
        selected_rg = g
        break          # ← 按 group_id 升序, 取【第一个】命中的
```

「ETC-本地查询」实例（id=29）关联 4 个资源组，其中 **3 个都配了导出审批流**：

| group_id | 资源组 | 配了导出审批流？ | 审批流 |
|---|---|---|---|
| **13** | prod 业务部 | **有** | 大数据组 ← **view 选中这个**（group_id 最小）|
| 14 | prod 风控 | 无 | — |
| 20 | prod bigdata 查询 | 有 | 大数据组 |
| 21 | prod core for etc 本地查询 | 有 | 研发组长 ← 名字最匹配实例 |

→ 无论实例名对应对应哪个组，**永远选 group_id 最小的 13**。

v0.4（`docs/changelogs/2026-10-10_v0.4-show-audit-flow-only.md`）的注释明写着要处理
「110 prod ETC-本地查询 关联 4 个 group 脏数据」，但那个修法只解决了「0 个或 1 个候选」，
**3 个候选时依然选错**。

### 2.3 历史证据（决定性）

同一个实例的工单归属（110 prod 实测全量）：

| 工单 | 资源组 | 审批流 | 审批人 |
|---|---|---|---|
| 2 / 4 / 5 / 6 / 8 / 9 / 10 / 13 | group_id=**21** prod core for etc 本地查询 | 研发组长->副总 | lisp |
| 22 / 28 | group_id=**21** | 研发组长 | dhy |
| 29 | group_id=13 | 业务组审批 | archery |
| **34 / 35 / 36 / 37** | group_id=**13** prod 业务部 | **大数据组** | archery |

**分水岭**：早期 group_id=13 没配 type=4 导出审批流 → 第一个命中的是 21 → 走研发组长（正确）。
后来给 group_id=13 补上 type=4 配置 → 13 变成最小候选 → 从此全落到 13（错误）。

## 3. 影响（比"显示错"严重）

审批流**真的送错组**了：本来该「研发组长」审的工单被送到「大数据组」（组里只有 syc 1 人）
→ **审批权限绕过风险**。工单 34/35/36 都是超管 archery 代审，等于走了特批通道。

**附带发现**：`workflow_type=4` 只有 4 个资源组有配置（13/19/20/21），
其余 10 个（5/6/9/10/12/14/16/18/22/24）**没配** →
那些组的用户提导出工单会直接失败报「审批类型 数据导出 未配置审流」
（`sql/utils/workflow_audit.py::generate_audit_setting` 找不到配置就 `raise AuditException`）。

## 4. 决策（产品负责人 11/2 拍板）

1. **配置层**：`prod 业务部`(group_id=13) 的数据导出审批流 `大数据组 → 研发组长`(id=6)
   —— 跟这个实例的历史工单一致。
2. **代码层**：修。多候选时提交页列出候选让提交人选 + 后端校验合法性。
3. **存量工单**：工单 37 仍卡在大数据组，**产品负责人自己在后台处理**（agent 不动工单数据）。

## 5. 方案

### 5.1 配置层（已执行，110 prod）

```
UPDATE workflow_audit_setting
   SET audit_auth_groups = '6'
 WHERE workflow_type = 4 AND group_id = 13;
```
- 备份留在生产 `/tmp/_rx_audit_setting_backup.txt`（改前值 `'12'`）
- 影响行数 = 1，其余 3 行 type=4 配置未动
- **只影响之后新建的工单**；已建的 34/35/36/37 是快照，不会跟着变
- ⚠️ 提交人在研发组长组里 → 该组工单存在「提交人可自审」的历史问题（组 6 成员含 dhy），本次不处理

### 5.2 代码层

**公共函数**（新建于 `sql/utils/sql_export.py`，消除两份拷贝）：

- `list_export_group_candidates(instance)` → 列出配了 SQL_EXPORT 审批流的资源组候选，
  每个带 `group_id / group_name / audit_auth_groups / audit_flow / score`
- `resolve_export_group(instance, requested_group_id=None)` → 定用哪个资源组：
  - 候选 0 个 → 报错「该实例未配置数据导出审批流」
  - 候选 1 个 → 自动用
  - 候选 >1 个 → **必须显式指定**，且必须在候选集合内（**防越权**：不能把工单塞进任意组绕过审批）

**匹配打分**（决定下拉框的默认项和顺序）：
实例名按分隔符切词 → 每个词在资源组名里做子串匹配 → 命中最多的候选排前面。
「ETC-本地查询」→ ["ETC", "本地查询"] → `prod core for etc 本地查询` 命中 2 个 → 排第一。

**提交页**（`sqlexportsubmit_v0` view + `sqlexportsubmit_v0.html`）：
- 候选 > 1 → 显示资源组下拉，option 文案 `资源组名 (审批流程: xxx)`，默认选得分最高的
- 选中时 JS 实时更新「对应审批流程」显示 + 同步 hidden `group_id`
- 候选 == 1 → 不显示下拉（hidden 固定）
- 候选 == 0 → 红色警告

**提交端点**（`sqlexportsubmit_create`）：
- 接收 `group_id`，走 `resolve_export_group()`
- 多候选但没传 → 明确报错（**不再静默猜**）
- 传了但不在候选集合 → 报错

**详情页**（`sqlexportworkflow_detail.html`）：
- 新增「资源组」行，显示 `export.group_name`
  —— 现在只看「审批组」看不出工单落在哪个资源组，正是这次排查绕远路的原因

## 6. 改动清单

| 文件 | 改动 |
|---|---|
| `sql/utils/sql_export.py` | 新增 `ExportGroupError` / `_export_group_match_score()` / `list_export_group_candidates()` / `resolve_export_group()` |
| `sql/views.py` | 提交页 + 提交端点改用公共函数；提交端点接收并校验 `group_id`；新增 API 视图 `sqlexportsubmit_groups` |
| `sql/urls.py` | 新增路由 `sqlexportsubmit_groups/` |
| `sql/templates/sqlexportsubmit_v0.html` | 资源组下拉 + 审批流程实时联动 + 无候选警告；**删掉会把 hidden `group_id` 重置成 0 的 `$('#group_name').trigger('change')`** |
| `sql/templates/sqlexportworkflow_detail.html` | 新增「资源组」行 |
| `tests/test_sql_export_group_pick.py` | 新增单测 26 项 |

### 6.1 模板里那个必须一起改的坑

`sqlexportsubmit_v0.html` 原 JS：

```javascript
$('#group_name').on('change', function () {
    var $selected = $(this).find('option:selected');
    var groupId = $selected.attr('group-id') || '0';
    $('#group_id').val(groupId);
});
$('#group_name').trigger('change');  // 初始化同步 (兼容预填)
```

`#group_name` 是 **hidden input，没有 option** → `find('option:selected')` 为空 → `groupId` 兜底成 `'0'`
→ **每次页面加载都会把 hidden `group_id` 重置成 0**。

老后端忽略这个参数，所以一直没暴露；新后端要拿它做合法性校验，不改就必挂。
已删除该 handler，改由候选下拉 `#export_group_picker` 统一驱动 `syncHidden()`。

## 7. 验证

### 7.1 单测

- [x] 新增单测全绿 —— `tests/test_sql_export_group_pick.py` **26 passed**（134 dev, Django 5.2）
  - 覆盖：匹配打分 / 候选过滤与排序 / resolve 的 5 个分支 / 老逻辑回归 /
    API 端点 4 个用例 / 模板回归（去注释后查残留）/ 详情页「资源组」行
- [x] 全仓回归 —— **467 passed / 7 failed**（134 dev, 2m07s）
  - 基线是 441 passed / 7 failed → **新增 26 项全绿，失败数不变**
  - 7 个失败全是**钉钉 OA 线既有夹具 bug**（`ext_group_dingtalk_auditor.resource_group_id=25`
    但测试没建对应 `ResourceGroup` → FK 1452），与本次改动无关（另立任务修）

### 7.2 134 dev 真跑：A/B 对照（核心证据）

**现场**（复刻 110 prod 实例「ETC-本地查询」拓扑）：

| 对象 | 说明 |
|---|---|
| 实例 `b53 ETC-本地查询` | 克隆 instance #1 的连接参数，指向同一个真实 MySQL |
| 资源组 `b53 prod 业务部` (id=47) | type=4 → 审批流 = `b53 大数据组`（组里只有 1 人）← **group_id 最小，老逻辑必选它** |
| 资源组 `b53 prod bigdata 查询` (id=48) | type=4 → 审批流 = `b53 大数据组` |
| 资源组 `b53 prod core for etc 本地查询` (id=49) | type=4 → 审批流 = `b53 研发组长组 -> b53 副总组` ← **名字最匹配，历史工单实际走的流** |
| 资源组 `b53 prod 无审流组` (id=50) | **不配 type=4** → 必须在候选外 |
| 实例 `b53 无审流实例` | 只关联上面那个无审流组 → 0 候选场景 |
| 提交人 `b53_sub` | 有 `sql.sqlexport_submit` 权限 |

**A/B 方法**：把服务器上的 `sql/views.py` + `sql/urls.py` 换成 git HEAD 的版本（= 修复前），
restart gunicorn，跑一遍真实 HTTP；再换回修复后的版本，跑同一套请求。
（⚠️ 必须 **views.py + urls.py 一起换** —— 新 urls.py 引用了只有新 views.py 才有的视图，
只换一半会 500：`AttributeError: module 'sql.views' has no attribute 'sqlexportsubmit_groups'`）

**结果对照**（真实 HTTP POST `/sqlexportsubmit_create/`）：

| 请求 | 改前（HEAD） | 改后 |
|---|---|---|
| 明确指定 `group_id=49`（正确的组） | 落到 **47 `b53 prod 业务部`**，审批组=35（大数据组）❌ **送错组** | 落到 **49**，审批组=36,37（研发组长组->副总组）✅ |
| 越权指定 `group_id=50`（没配审流的组） | 落到 **47**，静默接受 ❌ | 明确报错「选择的资源组不在本实例的可选范围内(可选: …)」✅ |
| 完全不指定资源组 | 落到 **47**，静默接受 ❌ | 明确报错「实例 … 关联了多个资源组(…)，请在提交页选择用哪个资源组」✅ |
| `GET /sqlexportsubmit_groups/` | 404（路由不存在） | 返回 3 个候选 + 各自审批流 ✅ |

→ **改前：无论前端传什么，一律落到 group_id 最小的组 = 生产症状原样复现**。
→ **改后：人选哪个就落哪个，落不在候选集合里直接拒**。

### 7.3 134 dev 端到端闭环（审批 → 异步导出真跑）

用改后的代码，把上面那条落在 `group_id=49` 的工单走完整链路：

| 步骤 | 结果 |
|---|---|
| 工单 #37 落库 | `group_id=49 (b53 prod core for etc 本地查询)`、`audit_auth_groups=36,37` |
| 第 1 级审批（研发组长组） | HTTP 302，`current_audit` 37→`next_audit=-1` |
| 第 2 级审批（副总组） | HTTP 302，工单 `status=2`（审批通过）|
| qcluster 异步导出 | `status 4`（导出中）→ **5（导出完成）**，`row_count=3`，`file_size=261` |
| 产物 | `/opt/archery/prod/exports/archery_prod_20261102175409_04cadfc1.zip`，内含 CSV，3 行数据真实落盘 |
| 审计日志 | `提交：等待审批，审批流程：b53 研发组长组->b53 副总组` → `研发组长：下级审批：b53 副总组` → `副总：无下级审批` |

→ 从「提交 → 选对组 → 审批 → 异步导出 → 文件落盘」全链路跑通，且审批流正确。

### 7.4 浏览器验收（真实页面）

走真实入口（「SQL 查询页 → 查询导出工单按钮」= POST 预填实例）：

- **多候选场景**：`对应审批流程: b53 研发组长组->b53 副总组`；「资源组」下拉出现，
  3 个候选各自带审批流文案；**默认选中名字最匹配的那个**（`b53 prod core for etc 本地查询`）；
  hidden `group_id=49` / `group_name=b53 prod core for etc 本地查询` 与选中项一致。
- **0 候选场景**：红色告警块出现
  「实例「b53 无审流实例」关联的资源组都没有配置「数据导出」审批流, 无法提交。请联系 DBA 在"工单审核流配置"里补上。」，
  同时「对应审批流程」框和「资源组」下拉都隐藏。
  ⚠️ **这段告警文案只有 JS 会渲染（服务端模板里没有）** → 证明 JS 在真实页面里确实执行了。

**未能自动化的一步（如实记录）**：「用户手动改下拉 → 审批流程文案跟着变」这一步
在本机 Browser 运行时里**无法自动触发** —— `select_option` 对原生 `<select>` 是空操作
（连续换 value 读回 `option:checked` 始终是第一项），连注入到真实页面里的测试按钮
`onclick` 都不触发（`document.title` 都没变）。已排除是页面 bug：
同一页面里 JS 正常执行（候选渲染 / 0 候选告警 / 默认选中都对）。
该步骤的代码是 3 行标准 jQuery（`$picker.on('change', syncHidden)`），
且服务端侧的合法性校验已用真实 HTTP A/B 验死（越权/不指定都被拒）。

### 7.5 生产发布

- [x] **产品负责人 2026-11-02 明确点头** —— 代码已发布到 110 prod，详见 §11
- [x] 配置层已改（产品负责人当轮拍板授权）

## 8. 已知限制

1. **基线是按 db_type 全局的**（无关项，保留说明）—— 见 2026-11-02 巡检基线 changelog
2. **type=4 缺失的 10 个资源组配置未补** —— 补不补、配成什么，需要产品负责人定；
   本次只把「选错」修掉，「没配」保持原样（提工单时报错是明确的失败，不是静默走错）
3. **研发组长组含提交人**（组 6 成员含 dhy）→ 存在自审可能，属既有组配置问题
4. **「手动改下拉 → 联动」这一步没做自动化断言**（浏览器运行时驱动不了原生 select，
   详见 §7.4）；服务端侧合法性校验已用真实 HTTP 验死，不依赖前端

## 9. 顺带发现（134 dev 数据卫生问题，与本 bug 无关，但会影响后续演练）

`sql_instance_resource_group`（实例↔资源组 M2M 中间表）里有一批**孤儿行**，
指向早已被删除的实例（instance_id = 8/9/11/12/15/17/26/29/31…34）。
这些孤儿行没被清掉，而 `sql_instance` 的自增计数器已经回退 ——
于是**新建实例复用了被删掉的 id，旧的资源组关联会「复活」**：

```
现场: 新建实例 id=7 -> 凭空多出 "pod core for archery(id=8)" 的关联
      (M2M 行 id=10, 远早于本次新建的行 id=110~113)
```

本次造场景时踩到，**不是本 bug 的原因**（也跟生产的审批组问题无关），
但会让人误判「实例关联了哪些资源组」。

- 规避：造场景时先 `inst.resource_group.clear()` 再 `.add(...)`（本次已这么做）
- 根治建议：单独一个清理任务，把 `sql_instance_resource_group` 里
  `instance_id` 在 `sql_instance` 中不存在的行删掉
  —— **本次未做**（属于 dev 环境数据清理，不在本次 bug 范围内）

## 10. 关联文件

- 公共函数：`sql/utils/sql_export.py`
- 视图/路由：`sql/views.py`（`sqlexportsubmit_v0` / `sqlexportsubmit_create` / `sqlexportsubmit_groups`）、`sql/urls.py`
- 模板：`sql/templates/sqlexportsubmit_v0.html`、`sql/templates/sqlexportworkflow_detail.html`
- 单测：`tests/test_sql_export_group_pick.py`
- 演练脚本（134 dev，一次性）：`scripts/dev_verify/_b53_setup.py`、`_b53_http_ab.py`、`_b53_full_flow.py`

## 11. 110 prod 发布记录（2026-11-02）

> 授权：产品负责人 2026-11-02 当轮明确点头「现在就发布这次修复到 110 prod」
> 部署根目录：`/dbdata/archery_v114_c9236a0`（非 git 仓库，scp 落地）
> 服务：`archery-v114-gunicorn`（9123）/ `archery-v114-qcluster`
> 环境：Django 4.2.30 / Python 3.9.10 / MySQL 5.7.44

### 11.1 发布前基线核对（防覆盖别人的改动）

用 `git show HEAD~1:<file>` 取仓库「修复前」版本的 blob，与 110 prod 现网文件**逐字节**比 md5：

| 文件 | 现网 md5（发布前） | == 仓库 HEAD~1 |
|---|---|---|
| `sql/utils/sql_export.py` | `9590cb5dea99fd66417a8af3072b7f3d` | ✅ |
| `sql/views.py` | `dc7299ec1aace83b334c6c913db11097` | ✅ |
| `sql/urls.py` | `ea3b89e9558bbc756503868d2fc6d362` | ✅ |
| `sql/templates/sqlexportsubmit_v0.html` | `067531cafaaf0e7bcf9bf6bf63e30c34` | ✅ |
| `sql/templates/sqlexportworkflow_detail.html` | `38bbbd98c9590d7b910f7c71878f4679` | ✅ |

结论：现网与仓库同源、无第三方改动 → 修复可直接落地，无需适配。
（`core.autocrlf=false`，raw md5 与归一化 md5 相同，不存在行尾差异干扰。）

### 11.2 发布流程与结果

| 阶段 | 内容 | 结果 |
|---|---|---|
| A | 暂存区 md5 校验（5/5 对得上） | ✅ |
| B | **用 110 prod 自己的 Python 3.9.10** 跑 `py_compile`（3 个 .py） | ✅ 语法兼容 3.9 |
| C | 基线 `manage.py check`（旧代码，确认环境本身干净） | ✅ 0 issues |
| D | 备份 5 个文件 → `_bak_bug53_pre_push_20261102/`（逐个 `cmp` 校验） | ✅ |
| E | 原子替换（`cp` → `chown archery:archery` → `chmod 664` → `mv`），落盘后回读 md5 | ✅ 5/5 |
| F | 修复后 `manage.py check` | ✅ 0 issues |
| G | Django 层只读验证（真实生产数据） | ✅ `VERIFY_ALL_PASS` |
| H | 重启 gunicorn + qcluster | ✅ 均 active |
| I | HTTP 只读复查 | ✅ `/login/` 200，其余 302 |
| J | 发布后异常日志复查 | ✅ 无 Traceback / 无 500 |

### 11.3 首次发布触发自动回滚（记录，第二次才成功）

第一次执行时在 **Phase G** 失败 → 脚本**自动回滚**，现网恢复到发布前 md5（已复核），服务重启正常。

失败原因**不是代码问题，是我写的验证脚本两处写法错误**：

1. `reverse("sqlexportsubmit_groups")` → `NoReverseMatch`
   - 真实原因：`archery/urls.py` 是 `path("", include(("sql.urls","sql"), namespace="sql"))` 挂载的；
     而新路由 `path("sqlexportsubmit_groups/", views.sqlexportsubmit_groups)` **没有写 `name=`** →
     Django 4.x 的 `path()` 不写 `name=` 就**不可 reverse**（同文件 `sqlexportsubmit_v0/` 同样没写）
   - 判定改用 `resolve("/sqlexportsubmit_groups/")` —— 它直接给出 URL → 视图函数的映射，
     **与命名空间和 name= 都无关**，是路由是否注册到正确视图的权威判据
2. `from django.contrib.auth.models import User` → `AttributeError: Manager isn't available;
   'auth.User' has been swapped for 'sql.Users'`
   - 本项目 `AUTH_USER_MODEL` 指向 `sql.Users`（`class Users(AbstractUser)`），验证脚本改用 `sql.models.Users`

修正后**先在 134 dev（已有修复版）上跑一遍验证脚本**确认 `VERIFY_ALL_PASS`，
才第二次上生产 —— 这是「不在生产上试错」的正确做法。

> **通用教训**：
> ① 发布脚本必须自带**自动回滚**（本次 Phase F/G 失败即刻还原 md5 并重启服务，证明有效）；
> ② 验证脚本本身要先在 dev 环境跑通再上生产；
> ③ 判断「路由是否生效」用 `resolve()`，不要用 `reverse()` ——
>    `reverse()` 失败可能只是 `name=` 没写，不代表路由不存在；
>    反过来 HTTP 层也可能不可区分（110 prod 有中间件把未登录请求统一 302，
>    连不存在的路径也返回 302 —— 见 §11.4）。

### 11.4 生产真实数据上的验证结果（核心证据）

Phase G 在 **9 个生产实例**上真实跑了候选/解析逻辑，**全程只读，不建单不写库**：

| 实例 | 候选数 | 行为 |
|---|---|---|
| **ETC-本地查询** | **3** | **「关联了多个资源组(prod core for etc 本地查询、prod 业务部、prod bigdata 查询)，请在提交页选择」** ← 正是原 bug 现场 |
| **prod core bigdata for ck** | **2** | 同样要求显式选择（原本会静默取 group_id 最小的） |
| prod core for history 查询 | 1 | 自动用 group_id=13（prod 业务部）—— 单候选无歧义 |
| prod for bigdata 回写 | 1 | 自动用 group_id=20（prod bigdata 查询） |
| prod etc redis sentinel | 0 | 「都没配置「数据导出」审批流, 请联系 DBA 配置」 |
| AI | 0 | 同上 |
| 物流-供应链-查询 / 物流-好慧运-查询 | 1 | 自动用 group_id=19（prod core for 物流 查询） |
| ETC-归档 | 1 | 自动用 group_id=21（prod core for etc 本地查询） |

- `candidate_scan_no_exception` = 9/9，无异常
- `multi_candidate_detected` = 4（4 个实例是多候选 → 都会走「必须显式选」的新逻辑）
- 提交页渲染：`submit_v0_status` 200，5 个关键标记（`group_name` / `group_id` /
  `div-group-picker` / `div-group-warning` / `export-group-candidates`）全部存在
- API 实际返回：`{"status":0,"data":{"instance_name":"物流-供应链-查询","candidates":[{...,"audit_flow":"研发组长"}]}}`
- 非法实例名被拒：`{"status":1,"msg":"实例 __not_exist_instance__ 不存在"}`

### 11.5 备份与回滚

备份目录：`/dbdata/archery_v114_c9236a0/_bak_bug53_pre_push_20261102/`
（沿用既有 `_bak_bugNN_pre_push_YYYYMMDD` 惯例）

回滚命令（**仅在需要时人工执行**，已随发布脚本打印留档）：
```bash
cd /dbdata/archery_v114_c9236a0
cp -p _bak_bug53_pre_push_20261102/sql/utils/sql_export.py        sql/utils/sql_export.py
cp -p _bak_bug53_pre_push_20261102/sql/views.py                    sql/views.py
cp -p _bak_bug53_pre_push_20261102/sql/urls.py                     sql/urls.py
cp -p _bak_bug53_pre_push_20261102/sql/templates/sqlexportsubmit_v0.html        sql/templates/sqlexportsubmit_v0.html
cp -p _bak_bug53_pre_push_20261102/sql/templates/sqlexportworkflow_detail.html sql/templates/sqlexportworkflow_detail.html
chown archery:archery sql/utils/sql_export.py sql/views.py sql/urls.py sql/templates/sqlexportsubmit_v0.html sql/templates/sqlexportworkflow_detail.html
chmod 664 sql/utils/sql_export.py sql/views.py sql/urls.py sql/templates/sqlexportsubmit_v0.html sql/templates/sqlexportworkflow_detail.html
systemctl restart archery-v114-gunicorn archery-v114-qcluster
```

### 11.6 发布边界（严格遵守）

- 本次**只发布这 5 个文件** + 重启 2 个服务，**没有**碰 Phase 1~3 的任何内容
- 生产**没有**建测试工单、没有造实例、没有改任何业务数据 —— 验证全程只读
- 只改了 §5.1 那一条配置（`workflow_type=4 AND group_id=13` 的 `audit_auth_groups`），
  它**只影响之后新建的工单**，存量工单不动

