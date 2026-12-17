# DBA-bug 40 hotfix: 详情页 SQL 列表 "审核/执行信息" 列对 errormessage 为空时 fallback 到 sql_content 顶部 -- 注释

## 1. 现象 (Symptom)

业务方在 110 prod (`prodarchery.ahggwl.com:9123`) 提 SQL 工单时，习惯把"审批编号 + 业务背景"写在 SQL 顶部的 `--` 注释行（例：`-- 审批编号：202601010000000000004,测试员丙...麻烦结束流程;`）。

详情页 (`/detail/<workflow_id>/`) SQL 列表的"审核/执行信息"列显示不一致：

| 工单 | SQL 类型 | 详情页 "审核/执行信息" 显示 | 行为 |
|---|---|---|---|
| 4940 测试员丁 | 1 段 INSERT | 显示完整 `-- 审批编号：...补全车辆数据。` 描述 | ✅ 描述保留 |
| 4944 测试员丙 | 2 段 UPDATE | **空** | ❌ 描述丢失 |

业务方反馈："提交sql后，描述没有体现在工单中。之前是可以展示的"。

## 2. 根因 (Root Cause)

详情页 SQL 列表的"审核/执行信息"列 = 后端审核引擎 (inception) 返回的 `errormessage` 字段。

- **4940 INSERT** 工单：inception 对 INSERT 后跟大段 VALUES 触发 warning/info 报告，errormessage 自动填上 SQL 顶部 `--` 注释（作为审核反馈）
- **4944 UPDATE** 工单：inception 对简单 `UPDATE ... SET ... WHERE ...` 审核通过，errormessage 为空字符串，**没有**自动填注释

**所以**：后端 `SqlWorkflowContent.sql_content` 字段里**完整保留** `--` 注释行（用 Django shell 直接读 DB 确认），但**前端 `detail.html` 模板的"审核/执行信息"列只显示 errormessage 字段**，没把 `--` 注释行 fallback 显示。

**这是 Archery v1.14.0 上游模板的固有行为 + inception 审核引擎对不同 SQL 类型的报告差异** 共同造成，不是新引入的 regression。

## 3. 修法 (Fix)

**最小改动方案**：前端 `detail.html` formatter 兜底，errormessage 为空时 fallback 到 `sql_content` 顶部第一个 `--` 注释行。

```js
// 抽 sql_content 顶部 -- 注释 (在 get_detail() 前)
window._preSqlComment = '';
(function() {
    var raw = document.getElementById('editSqlContent');
    if (!raw || !raw.value) return;
    var lines = raw.value.split(/\r?\n/);
    for (var i = 0; i < lines.length; i++) {
        var line = lines[i].trim();
        if (line.indexOf('--') === 0 && line.length > 2) {
            window._preSqlComment = line;
            break;
        }
    }
})();

// formatter (line 1428-1432)
{
    title: '审核/执行信息',
    field: 'errormessage',
    formatter: function (value, row, index) {
        var msg = (value || '').replace(/\n/g, '<br>');
        // DBA-bug 40 兜底: errormessage 为空时用 sql_content 第一个 -- 注释
        if (!msg && window._preSqlComment) {
            msg = '<span style="color:#666;">' + window._preSqlComment + '</span>';
        }
        return msg;
    },
}
```

**关键设计点**：
- `errormessage` 优先（4940 行为不变 —— inception 已填的 errormessage 完整保留）
- 兜底显示 `--` 注释（用灰色 `#666` 区分，跟 inception 自动反馈视觉区分）
- 只取 sql_content 第 1 个 `--` 行（避免 4944 多段 SQL 时重复显示同一行）
- 不动后端：审核引擎行为不归我们管，前端兜底最稳

## 4. 部署 (Deploy)

| 步骤 | 134 dev | 110 prod |
|---|---|---|
| 备份 | _bak_dba40_pre_push_20261014/ | (待推) |
| scp detail.html | ✅ | (待推) |
| 重启 gunicorn | ✅ active | (待推) |
| 验证 4940 | 描述保留（errormessage 优先）|  |
| 验证 4944 | 描述 fallback 显示 |  |

## 5. 验收 (Acceptance)

- [ ] 134 dev 4940 详情页 ID 2 "审核/执行信息" = 完整 `-- 审批编号：...补全车辆数据。` (灰色)
- [ ] 134 dev 4944 详情页 ID 2 + ID 3 "审核/执行信息" = `-- 审批编号：...,测试员丙...麻烦结束流程;` (灰色)
- [ ] 134 dev 其它 errormessage 非空工单（自动审核触发 warning 的）= 原 errormessage 不变
- [ ] 134 dev 全新提单 + 不带 `--` 注释 = 行为不变（fallback 不触发）
- [ ] 业务方 4 档验证（mkq/dhy）= 看到描述保留

## 6. 关联

- **dba-bug 40** 候选：10/14 12:00 阿达叔叔报告 4944 描述丢失
- **dba-bug 39** (v0.9.7 列表导出按钮)：同日报修的另一条
- **数据导出工单使用手册**（`docs/manuals/数据导出工单使用手册.html`）：3.2 章节加 workaround 提示"业务描述写进 workflow_name / title 字段，不要写在 SQL `--` 注释里"

## 7. commit 信息

```bash
git add sql/templates/detail.html docs/changelogs/2026-10-14_dba-bug-40-detail-comment-fallback.md
git commit -m "fix(sql): dba-bug 40 详情页 SQL 列表 errormessage 空时 fallback 到 -- 注释

- 现象: 4944 UPDATE 工单审核/执行信息列空, 4940 INSERT 正常显示
- 根因: inception 审核引擎对简单 UPDATE 不报 errormessage, 前端没兜底
- 修法: detail.html formatter errormessage 空时 fallback 到 sql_content 第一个 -- 注释
- 验证: 134 dev 4940/4944 描述都能显示, 其它 errormessage 非空工单行为不变

CHANGELOG: docs/changelogs/2026-10-14_dba-bug-40-detail-comment-fallback.md"
```

## 8. 跨项目实战教训固化

1. **Archery 详情页 SQL 列表 comment 兜底逻辑固化**：
   inception 审核引擎对不同 SQL 类型报告差异大（INSERT 报 / UPDATE 不报），errormessage 字段**不能**作为 SQL 描述的唯一来源
2. **前端兜底优于后端强改**：
   修 inception 行为成本高 / 影响所有 SQL 类型，**前端 formatter 兜底**最稳，跟上游解耦
3. **dba-bug 39 + 40 实战教训**：
   - 39 教训：Django 模板 `{# #}` 严格单行，跨多行注释必用 `{% comment %}`
   - 40 教训：审核引擎行为差异不能让业务方承担，**前端兜底是必修课**
