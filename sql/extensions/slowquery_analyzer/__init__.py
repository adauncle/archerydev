"""慢查日志分析导出 —— Django app（内部定制）。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md

Phase 1 交付：
    1. SlowQueryAnalysisBatch / SlowQueryAnalysisItem 两张表
    2. L1 指标规则引擎（纯函数）+ L2 soar 静态解析器 + 语句分类器
    3. 报告渲染器（纯函数，可快照断言）
    4. 单条分析的端点：start_single / item
"""

default_app_config = "sql.extensions.slowquery_analyzer.apps.SlowQueryAnalyzerConfig"
