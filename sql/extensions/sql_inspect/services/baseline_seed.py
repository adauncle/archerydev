"""引擎内置基线种子 + 幂等导入。

## CUSTOM-MODIFIED: 巡检基线纳管 @ 2026-11-02 @ mavis
## 关联 changelog: docs/changelogs/2026-11-02_sql-inspect-baseline-operator-and-engine-import.md

## 为什么需要这个模块
RaccoonX 内部有**两套**基线, Archery 页面只管得着其中一套:

| | A. 表基线 `inspection_baseline` | B. 硬编码 `config_baseline.MYSQL_BASELINE_RULES` |
|---|---|---|
| 数据在哪 | sqlite 表 | Python 模块级常量 |
| 谁在读 | `_check_baselines()` + Archery 页面 | 只有 `check_mysql_config_baseline()` |
| 页面能改吗 | 能 | **不能** |

B 套只渲染成报告的「配置差距」章节, DBA 完全够不着它。
本模块把 B 套的 25 条**物化**成表基线条目, 让它们进入 Archery 的统一视图, 页面可编辑、
FAIL/ERROR 能进 `InspectFinding`。

## 红线
- **不改动 RaccoonX 上游任何文件** —— 只用上游已有的 `POST /api/inspection/baselines` 端点写入。
- 真相源仍在 RaccoonX 的 `inspection.db` —— Archery 侧不建表 (沿用 Phase 2 决策 4)。

## 阈值口径: 合格线, 不是理想值
B 套的推荐值语义是「理想值」, 且它的差距算法只看绝对距离、不区分方向
(`gap_pct = |current - recommended| / recommended * 100`) —— 134 dev 实测
`max_allowed_packet` 当前 1.0G、B 套推荐 16.0M, 照样报 critical。

照搬「理想值 + >=」会造出一堆「比建议还好」的误报。
所以这里的阈值按**合格线**标定: 取各主流版本默认值中较小的一档,
保证默认配置不报、明显偏离才报; 需要精细化的由 DBA 在页面上按业务调。
"""

import logging

from .baseline_client import NUMERIC_OPERATORS, OPERATORS

logger = logging.getLogger("default")

__all__ = [
    "OPERATORS",
    "NUMERIC_OPERATORS",
    "ENGINE_BASELINE_SEEDS",
    "EXCLUDED_PARAMS",
    "normalize_operator",
    "import_engine_baselines",
]


def normalize_operator(operator, expected_value):
    """把「数值运算符 + 非数值期望值」归一成 '='。

    ## CUSTOM-MODIFIED: @ 2026-11-02 @ mavis
    ## 关联 changelog: 2026-11-02_sql-inspect-baseline-operator-and-engine-import.md §3.2

    上游 `_compare_baseline` 对 `> >= < <=` **只走数值比较**:
    `float("MEDIUM")` 抛 ValueError → current_num is None → 直接 `return 'ERROR'`。

    也就是说「期望值 = MEDIUM, 运算符 = >=」这种组合**永远判不了**,
    值一模一样也会报 ERROR。密码策略这类「没有大小之分」的参数, 唯一有意义的比较就是相等。

    Returns:
        tuple[str, bool] —— (归一后的运算符, 是否发生了改动)
    """
    op = (operator or "").strip()
    if op not in NUMERIC_OPERATORS:
        return op, False
    try:
        float(str(expected_value).strip())
    except (TypeError, ValueError):
        return "=", True
    return op, False


# ── 引擎内置基线种子 (镜像 RaccoonX 的 MYSQL_BASELINE_RULES) ──────────
#
# 字段与 `inspection_baseline` 表列一一对应。
# query_sql 沿用上游写法 `SHOW GLOBAL VARIABLES LIKE 'xxx';`
# —— 上游 `_check_baselines()` 对多列结果取最后一列, 正好是 Value 列。
#
# 25 条 = 上游 B 套全量。其中 8 条与表内已有基线同名 (导入时跳过, 保留 DBA 人工设定的值),
# 16 条是表内没有的 (导入时新增), 1 条 (`innodb_thread_concurrency`) 明确不导入 —— 理由见 §4.4。
ENGINE_BASELINE_SEEDS = {
    "mysql": [
        # ── 与表内已有基线同名 → 导入时跳过 (阈值与表内内置种子保持一致) ──
        {
            "param_name": "innodb_buffer_pool_size",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'innodb_buffer_pool_size';",
            "operator": ">=", "expected_value": "1073741824",
            "risk_level": "MEDIUM",
            "description_zh": "InnoDB 缓冲池大小应 >= 1GB",
            "description_en": "InnoDB buffer pool size should be >= 1GB",
        },
        {
            "param_name": "max_connections",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'max_connections';",
            "operator": ">=", "expected_value": "500",
            "risk_level": "MEDIUM",
            "description_zh": "最大连接数应 >= 500",
            "description_en": "Max connections should be >= 500",
        },
        {
            "param_name": "innodb_log_file_size",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'innodb_log_file_size';",
            "operator": ">=", "expected_value": "268435456",
            "risk_level": "LOW",
            "description_zh": "InnoDB 日志文件大小应 >= 256MB",
            "description_en": "InnoDB log file size should be >= 256MB",
        },
        {
            "param_name": "sync_binlog",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'sync_binlog';",
            "operator": ">=", "expected_value": "1",
            "risk_level": "HIGH",
            "description_zh": "sync_binlog 应 >= 1（保证 binlog 落盘）",
            "description_en": "sync_binlog should be >= 1 for data safety",
        },
        {
            "param_name": "innodb_flush_log_at_trx_commit",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'innodb_flush_log_at_trx_commit';",
            "operator": ">=", "expected_value": "1",
            "risk_level": "HIGH",
            "description_zh": "事务提交时刷盘策略应 >= 1",
            "description_en": "InnoDB flush log at trx commit should be >= 1",
        },
        {
            "param_name": "expire_logs_days",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'expire_logs_days';",
            "operator": ">=", "expected_value": "7",
            "risk_level": "LOW",
            "description_zh": "binlog 保留天数应 >= 7 天",
            "description_en": "Binlog expiration should be >= 7 days",
        },
        {
            "param_name": "query_cache_size",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'query_cache_size';",
            "operator": "<=", "expected_value": "0",
            "risk_level": "LOW",
            "description_zh": "MySQL 8.0+ 查询缓存应关闭（0）",
            "description_en": "Query cache should be disabled (0) for MySQL 8.0+",
        },
        {
            "param_name": "max_allowed_packet",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'max_allowed_packet';",
            "operator": ">=", "expected_value": "67108864",
            "risk_level": "LOW",
            "description_zh": "最大包大小应 >= 64MB",
            "description_en": "Max allowed packet should be >= 64MB",
        },

        # ── 表内没有 → 导入时新增 (阈值 = 合格线, 见模块 docstring) ──
        {
            "param_name": "tmp_table_size",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'tmp_table_size';",
            "operator": ">=", "expected_value": "16777216",
            "risk_level": "MEDIUM",
            "description_zh": "临时表内存应 >= 16MB（MySQL 5.7/8.0 默认值），过小会落磁盘",
            "description_en": "tmp_table_size should be >= 16MB, otherwise temp tables spill to disk",
        },
        {
            "param_name": "max_heap_table_size",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'max_heap_table_size';",
            "operator": ">=", "expected_value": "16777216",
            "risk_level": "MEDIUM",
            "description_zh": "内存表应 >= 16MB，且与 tmp_table_size 保持一致",
            "description_en": "max_heap_table_size should be >= 16MB and match tmp_table_size",
        },
        {
            "param_name": "innodb_log_buffer_size",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'innodb_log_buffer_size';",
            "operator": ">=", "expected_value": "16777216",
            "risk_level": "MEDIUM",
            "description_zh": "日志缓冲区应 >= 16MB（默认值），过小影响写性能",
            "description_en": "innodb_log_buffer_size should be >= 16MB, otherwise write throughput drops",
        },
        {
            "param_name": "binlog_expire_logs_seconds",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'binlog_expire_logs_seconds';",
            "operator": ">=", "expected_value": "604800",
            "risk_level": "LOW",
            "description_zh": "binlog 保留应 >= 604800 秒（7 天），与 expire_logs_days >= 7 对齐",
            "description_en": "binlog_expire_logs_seconds should be >= 604800 (7 days)",
        },
        {
            "param_name": "table_open_cache",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'table_open_cache';",
            "operator": ">=", "expected_value": "2000",
            "risk_level": "MEDIUM",
            "description_zh": "表描述符缓存应 >= 2000，过小会报 Too many open files",
            "description_en": "table_open_cache should be >= 2000, otherwise 'Too many open files' occurs",
        },
        {
            "param_name": "table_definition_cache",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'table_definition_cache';",
            "operator": ">=", "expected_value": "2000",
            "risk_level": "MEDIUM",
            "description_zh": "表定义缓存应 >= 2000（MySQL 8.0 默认值），过小会反复解析表结构",
            "description_en": "table_definition_cache should be >= 2000",
        },
        {
            "param_name": "thread_cache_size",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'thread_cache_size';",
            "operator": ">=", "expected_value": "9",
            "risk_level": "LOW",
            "description_zh": "线程缓存应 >= 9（各版本默认值），过小会频繁重建连接",
            "description_en": "thread_cache_size should be >= 9, otherwise connections are rebuilt too often",
        },
        {
            "param_name": "innodb_io_capacity",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'innodb_io_capacity';",
            "operator": ">=", "expected_value": "400",
            "risk_level": "LOW",
            "description_zh": "InnoDB I/O 容量应 >= 400（MySQL 5.7 默认值），SSD 场景建议调高",
            "description_en": "innodb_io_capacity should be >= 400; raise it on SSD",
        },
        {
            "param_name": "innodb_io_capacity_max",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'innodb_io_capacity_max';",
            "operator": ">=", "expected_value": "800",
            "risk_level": "LOW",
            "description_zh": "InnoDB 最大 I/O 容量应 >= 800（MySQL 5.7 默认值），通常为 io_capacity 的 2 倍",
            "description_en": "innodb_io_capacity_max should be >= 800 (usually 2x innodb_io_capacity)",
        },
        {
            "param_name": "wait_timeout",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'wait_timeout';",
            "operator": "BETWEEN", "expected_value": None,
            "expected_value_min": "300", "expected_value_max": "600",
            "risk_level": "MEDIUM",
            "description_zh": "空闲连接超时建议 300-600 秒：过大会长期占用连接数，过小会断连",
            "description_en": "wait_timeout should be between 300 and 600 seconds",
        },
        {
            "param_name": "interactive_timeout",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'interactive_timeout';",
            "operator": "BETWEEN", "expected_value": None,
            "expected_value_min": "300", "expected_value_max": "600",
            "risk_level": "MEDIUM",
            "description_zh": "交互式连接超时建议 300-600 秒，与 wait_timeout 保持一致",
            "description_en": "interactive_timeout should be between 300 and 600 seconds",
        },
        {
            "param_name": "sort_buffer_size",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'sort_buffer_size';",
            "operator": ">=", "expected_value": "262144",
            "risk_level": "LOW",
            "description_zh": "排序缓冲区应 >= 256KB（MySQL 8.0 默认值），过小会落磁盘",
            "description_en": "sort_buffer_size should be >= 256KB, otherwise sorts spill to disk",
        },
        {
            "param_name": "join_buffer_size",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'join_buffer_size';",
            "operator": ">=", "expected_value": "1048576",
            "risk_level": "MEDIUM",
            "description_zh": "join 缓冲区应 >= 1MB（MySQL 5.7 默认值），过小会落磁盘",
            "description_en": "join_buffer_size should be >= 1MB, otherwise joins spill to disk",
        },
        {
            "param_name": "read_buffer_size",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'read_buffer_size';",
            "operator": ">=", "expected_value": "131072",
            "risk_level": "LOW",
            "description_zh": "读缓冲区应 >= 128KB（MySQL 5.7 默认值）",
            "description_en": "read_buffer_size should be >= 128KB",
        },
        {
            "param_name": "read_rnd_buffer_size",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'read_rnd_buffer_size';",
            "operator": ">=", "expected_value": "262144",
            "risk_level": "LOW",
            "description_zh": "随机读缓冲区应 >= 256KB（MySQL 5.7 默认值）",
            "description_en": "read_rnd_buffer_size should be >= 256KB",
        },
        {
            "param_name": "long_query_time",
            "query_sql": "SHOW GLOBAL VARIABLES LIKE 'long_query_time';",
            "operator": "BETWEEN", "expected_value": None,
            "expected_value_min": "1", "expected_value_max": "10",
            "risk_level": "MEDIUM",
            "description_zh": "慢查询阈值建议 1-10 秒；0 是「记录全部查询」的特殊值，通常非生产意图",
            "description_en": "long_query_time should be between 1 and 10 seconds",
        },
    ],
}


# 明确不导入的参数 + 原因 (写进代码, 免得后人以为漏了)
# 注意: 上游 B 套 mysql 是 25 条, 扣掉这里排除的 1 条 → 可纳管 24 条。
EXCLUDED_PARAMS = {
    "mysql": {
        "innodb_thread_concurrency": (
            "MySQL 8.0 已废弃该变量；MySQL 5.7 默认 0 表示自动计算 —— "
            "任何阈值都无法既不误报又有判定价值"
        ),
    },
}


def import_engine_baselines(db_type="mysql", client=None, apply_normalization=True):
    """把引擎内置基线导入表基线（幂等）。

    ## CUSTOM-MODIFIED: @ 2026-11-02 @ mavis
    ## 关联 changelog: 2026-11-02_sql-inspect-baseline-operator-and-engine-import.md §4.2

    行为:
      1. 已存在的 param_name → **跳过**（保留 DBA 人工设定的值，不覆盖）
      2. 不存在的 → 调上游 `POST /api/inspection/baselines` 新建
      3. 运算符归一：数值运算符 + 非数值期望值 → 改成 '='（否则必然判 ERROR）

    重复调用安全：第 2 步靠 `UNIQUE(db_type, param_name)` 兜底，
    并发场景下上游返回 UNIQUE 冲突也按「已存在」处理。

    Args:
        db_type: 数据库类型，当前只有 mysql 有种子
        client: 可选，复用已有的 RaccoonXClient
        apply_normalization: 是否顺带做运算符归一（默认开）

    Returns:
        dict —— {
            "created":   [param_name, ...],   实际新建的
            "skipped":   [param_name, ...],   已存在而跳过的
            "normalized": [param_name, ...],  运算符被归一的
            "failed":    [{"param_name":..., "message":...}, ...],
        }
    """
    from .baseline_client import create_baseline, list_baselines, update_baseline

    seeds = ENGINE_BASELINE_SEEDS.get(db_type)
    excluded = EXCLUDED_PARAMS.get(db_type, {})
    if not seeds:
        return {
            "created": [], "skipped": [], "normalized": [],
            "failed": [{"param_name": "", "message": "没有 %s 的引擎内置基线种子" % db_type}],
        }

    existing = list_baselines(db_type, client=client)
    by_name = {it.get("param_name"): it for it in existing}

    created = []
    skipped = []
    normalized = []
    failed = []

    for seed in seeds:
        name = seed["param_name"]
        if name in excluded:
            logger.info("跳过引擎内置基线 %s: %s", name, excluded[name])
            continue
        if name in by_name:
            skipped.append(name)
            continue

        resp = create_baseline(
            db_type=db_type,
            param_name=name,
            query_sql=seed.get("query_sql", ""),
            operator=seed.get("operator", "="),
            expected_value=seed.get("expected_value"),
            expected_value_min=seed.get("expected_value_min"),
            expected_value_max=seed.get("expected_value_max"),
            risk_level=seed.get("risk_level", "MEDIUM"),
            description_zh=seed.get("description_zh"),
            description_en=seed.get("description_en"),
            client=client,
        )
        if resp.get("success"):
            created.append(name)
        else:
            message = str(resp.get("message") or "创建失败")
            if "UNIQUE" in message:
                # 并发下重复插入 —— 当成「已存在」
                skipped.append(name)
            else:
                failed.append({"param_name": name, "message": message})

    if apply_normalization:
        # 重新取一遍: 把刚新建的条目也纳入归一
        for item in list_baselines(db_type, client=client):
            name = item.get("param_name")
            new_op, changed = normalize_operator(
                item.get("operator"), item.get("expected_value"),
            )
            if not changed:
                continue
            resp = update_baseline(item.get("id"), {"operator": new_op}, client=client)
            if resp.get("success"):
                normalized.append(name)
                logger.info("运算符归一: %s %s -> %s", name, item.get("operator"), new_op)
            else:
                failed.append({
                    "param_name": name,
                    "message": "运算符归一失败: %s" % (resp.get("message") or "未知错误"),
                })

    return {
        "created": created,
        "skipped": skipped,
        "normalized": normalized,
        "failed": failed,
    }
