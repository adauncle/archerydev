# -*- coding: utf-8 -*-
"""慢查分析 Phase 4 —— 导出器的单元测试。

## CUSTOM-MODIFIED: 2026-12-24 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-24_slowquery-phase4-export.md

覆盖：

* 脱敏规则（邮箱 / 身份证 / 手机号 / 长十六进制 / ≥7 位连续数字）；
  ★ **表名、列名、库名必须保留**（整改要知道改哪张表）
* 文件名：未脱敏带 ``_unmasked``、ASCII 安全
* xlsx：3 个 sheet、列头、行数、**长 SQL 截断到 2000**、建议摘要**带索引 DDL / 改写 SQL**
  （用 openpyxl **读回来逐格核对**）
* csv：utf-8 BOM、列头、**完整 SQL**（csv 没有单元格长度限制）
* markdown / html：含 SQL 代码块、含改写 SQL、含**索引 DDL**
* 建议顺序与报告一致
"""

import io

from sql.extensions.slowquery_analyzer.services import exporter as ex


# ---------------------------------------------------------------- 夹具


def _item(**kw):
    base = {
        "checksum": "abc123",
        "instance_name": "archery",
        "db_name": "appdb",
        "level": "P1",
        "status": "success",
        "analysis_scope": "full",
        "engine_used": "online",
        "duration_ms": 232,
        "sql_fingerprint": "SELECT * FROM t WHERE biz_no = ?",
        "sql_sample": "SELECT * FROM t_noindex_demo WHERE biz_no = 'BIZ-000042'",
        "metrics": {
            "ts_cnt": 10,
            "Query_time_sum": 35.0,
            "Query_time_pct_95": 4.8,
            "Rows_examined_sum": 500000.0,
            "Rows_sent_sum": 10.0,
        },
        "suggestions": [
            {
                "rule_code": "IDX.missing_index",
                "source": "index_advisor",
                "evidence_level": "inferred",
                "severity": "P1",
                "title": "⭐ 缺少索引：t_noindex_demo.biz_no",
                "detail": "这条 SQL 在全表扫描",
                "rewrite_sql": "",
                "ddl_sql": "ALTER TABLE `appdb`.`t_noindex_demo` ADD INDEX `idx_t_noindex_demo_biz_no` (`biz_no`), ALGORITHM=INPLACE;",
            },
            {
                "rule_code": "M02_scan_amplify",
                "source": "metric_rule",
                "evidence_level": "measured",
                "severity": "P1",
                "title": "扫描放大比 50,000",
                "detail": "扫描行数远多于返回行数",
                "rewrite_sql": "",
                "ddl_sql": "",
            },
        ],
        "report_md": "# 慢 SQL 优化报告\n\n## 三、待整改项\n",
        "error_message": "",
    }
    base.update(kw)
    return base


def _batch_info(**kw):
    base = {
        "batch_id": 56,
        "instance_name": "archery",
        "db_name": "appdb",
        "start_time": "2026-12-01 00:00:00",
        "end_time": "2026-12-02 00:00:00",
        "engine_level": "online",
        "trigger_type": "batch",
        "created_by": "DBA",
        "create_time": "2026-12-24 10:00:00",
        "status": "success",
        "total": 1,
        "success": 1,
        "failed": 0,
    }
    base.update(kw)
    return base


def _data(items=None, mask_literal=False):
    return ex.build_data(
        _batch_info(),
        items if items is not None else [_item()],
        mask_literal=mask_literal,
        generated_at="2026-12-24 11:20:31",
    )


# ---------------------------------------------------------------- 脱敏


def test_mask_email():
    assert ex.mask_sql_literals("SELECT * FROM t WHERE mail='a.b@example.com'") == \
        "SELECT * FROM t WHERE mail='?'"


def test_mask_idcard_and_mobile():
    assert ex.mask_sql_literals("x='110101199003078515'") == "x='?'"
    assert ex.mask_sql_literals("x='13800138000'") == "x='?'"


def test_mask_long_hex_and_long_number():
    assert ex.mask_sql_literals("x='0xdeadbeef01234567'") == "x='?'"
    assert ex.mask_sql_literals("x='12345678'") == "x='?'"


def test_mask_keeps_table_and_column_names():
    """★ 表名 / 列名 / 库名必须保留 —— 整改要知道改哪张表"""
    sql = "SELECT biz_no FROM appdb.t_noindex_demo WHERE order_id = 12345678"
    out = ex.mask_sql_literals(sql)
    assert "appdb.t_noindex_demo" in out
    assert "biz_no" in out
    assert "order_id" in out
    assert "12345678" not in out


def test_mask_keeps_short_numbers():
    """短数字不是敏感信息，不该被误伤（否则 SQL 全废）"""
    assert ex.mask_sql_literals("x = 88888") == "x = 88888"
    assert ex.mask_sql_literals("x = 2026") == "x = 2026"


def test_mask_keeps_plain_words():
    """长英文单词不是十六进制串，不该被误伤"""
    assert ex.mask_sql_literals("x = 'abcdefabcdefabcdef'") == "x = 'abcdefabcdefabcdef'"


def test_mask_disabled_by_default_keeps_original():
    """★ 默认**不脱敏**（已拍板）—— 开关关闭时原文一字不动"""
    item = _item(sql_sample="SELECT * FROM t WHERE phone='13800138000'")
    rows = ex.build_rows([item], mask_literal=False)
    assert "13800138000" in rows[0]["sql_sample"]


def test_mask_enabled_replaces_literal():
    item = _item(sql_sample="SELECT * FROM t WHERE phone='13800138000'")
    rows = ex.build_rows([item], mask_literal=True)
    assert "13800138000" not in rows[0]["sql_sample"]
    assert "?" in rows[0]["sql_sample"]


# ---------------------------------------------------------------- 文件名 / 格式


def test_normalize_format():
    assert ex.normalize_format("xlsx") == "xlsx"
    assert ex.normalize_format("CSV") == "csv"
    assert ex.normalize_format("md") == "md"
    assert ex.normalize_format("markdown") == "md"
    assert ex.normalize_format("html") == "html"
    assert ex.normalize_format("pdf") is None
    assert ex.normalize_format("") is None


def test_filename_has_unmasked_suffix_when_not_masked():
    import datetime

    when = datetime.datetime(2026, 12, 24, 11, 20, 31)
    name = ex.build_filename("archery", 56, "xlsx", False, when)
    assert name == "slowquery_analysis_archery_56_20261224112031_unmasked.xlsx"
    # 已脱敏 ⇒ 不带标记
    name2 = ex.build_filename("archery", 56, "xlsx", True, when)
    assert name2 == "slowquery_analysis_archery_56_20261224112031.xlsx"


def test_filename_is_ascii_safe():
    import datetime

    when = datetime.datetime(2026, 12, 24, 11, 20, 31)
    name = ex.build_filename("中文实例", 56, "csv", False, when)
    assert name.isascii()


def test_render_unknown_format_raises():
    try:
        ex.render(_data(), "pdf")
    except ValueError:
        pass
    else:
        raise AssertionError("未知格式应当抛 ValueError")


# ---------------------------------------------------------------- 行数据


def test_derived_metrics():
    rows = ex.build_rows([_item()])
    row = rows[0]
    assert row["exec_count"] == 10
    assert row["avg_query_time"] == 3.5
    assert row["p95_query_time"] == 4.8
    assert row["avg_rows_examined"] == 50000
    assert row["avg_rows_sent"] == 1
    assert row["scan_ratio"] == 50000


def test_suggestion_order_matches_report():
    """★ 导出的建议顺序必须与报告正文一致（否则两边对不上）"""
    rows = ex.build_rows([_item()])
    codes = [s["rule_code"] for s in rows[0]["suggestions"]]
    assert codes == ["M02_scan_amplify", "IDX.missing_index"]


def test_summary_fallback_for_failed_item():
    """★ 分析失败的条目没有建议 ⇒ 摘要用失败原因兜底，不留空行"""
    rows = ex.build_rows([_item(suggestions=[], status="failed", error_message="分析超时")])
    assert "分析超时" in rows[0]["summary"]


# ---------------------------------------------------------------- 建议摘要带可执行语句


def test_summary_contains_index_ddl():
    """★ 建议摘要必须带**索引创建语句** —— 整改单是直接交给开发去执行的，
    只写「该建索引」而不给语句，等于还得回平台再查一遍。

    ★ 语句来自**不是最靠前**的那条建议（索引顾问是 P1/inferred，
      排在 measured 的 P0 后面）—— 所以不能只看第一条建议。
    """
    rows = ex.build_rows([_item()])
    summary = rows[0]["summary"]
    assert "索引DDL：" in summary
    assert "ALTER TABLE `appdb`.`t_noindex_demo` ADD INDEX" in summary
    assert "ALGORITHM=INPLACE" in summary


def test_summary_contains_rewrite_sql():
    """★ 改写 SQL 同样要进摘要（soar 改写建议带 rewrite_sql）"""
    sug = {
        "rule_code": "ARG.011",
        "source": "soar_static",
        "evidence_level": "inferred",
        "severity": "P1",
        "title": "建议改写为 IN 谓词",
        "detail": "soar 的改写建议。",
        "rewrite_sql": "SELECT id FROM t WHERE x IN (1, 2, 3)",
        "ddl_sql": "",
    }
    rows = ex.build_rows([_item(suggestions=[sug])])
    summary = rows[0]["summary"]
    assert "改写SQL：" in summary
    assert "SELECT id FROM t WHERE x IN (1, 2, 3)" in summary


def test_summary_statement_survives_long_detail():
    """★ 说明很长时**先截说明、不截语句** —— 语句才是要拿去执行的东西"""
    sug = dict(_item()["suggestions"][0])
    sug["detail"] = "说明文字" * 400
    rows = ex.build_rows([_item(suggestions=[sug])])
    summary = rows[0]["summary"]
    assert "ALGORITHM=INPLACE" in summary, "语句被说明挤掉了"
    assert "…" in summary, "说明没有被截断"


def test_summary_statement_is_single_line():
    """★ 语句压成一行（引号外的空白折叠，引号内一字不动 —— 字面量里的空格不能碰）"""
    sug = dict(_item()["suggestions"][0])
    sug["ddl_sql"] = "ALTER TABLE `t`\n  ADD INDEX `i` (`c`);"
    rows = ex.build_rows([_item(suggestions=[sug])])
    summary = rows[0]["summary"]
    assert "\n" not in summary
    assert "ALTER TABLE `t` ADD INDEX `i` (`c`);" in summary


def test_summary_statement_keeps_literal_content():
    """★ 字面量里的空格/换行**一个字都不能动** —— 压掉就等于改了 SQL"""
    sug = dict(_item()["suggestions"][0])
    sug["ddl_sql"] = ""
    sug["rewrite_sql"] = "SELECT id FROM t WHERE name = 'a  b' AND tag = 'x\ty'"
    rows = ex.build_rows([_item(suggestions=[sug])])
    summary = rows[0]["summary"]
    assert "'a  b'" in summary, "字面量里的连续空格被压掉了"
    assert "'x\ty'" in summary, "字面量里的制表符被压掉了"


def test_csv_summary_carries_statement():
    """★ csv 只有「建议摘要」一列 ⇒ 语句必须在这里，
    否则 csv 用户根本拿不到可执行语句（xlsx 还有「建议明细」sheet 兜底）"""
    text = ex.render_csv(_data([_item()])).decode("utf-8-sig")
    assert "索引DDL：" in text
    assert "ALTER TABLE `appdb`.`t_noindex_demo` ADD INDEX" in text


# ---------------------------------------------------------------- xlsx


def _read_xlsx(content):
    from openpyxl import load_workbook

    return load_workbook(io.BytesIO(content))


def test_xlsx_three_sheets():
    wb = _read_xlsx(ex.render_xlsx(_data()))
    assert wb.sheetnames == ["整改清单", "建议明细", "说明"]


def test_xlsx_fixed_sheet_headers_and_rows():
    wb = _read_xlsx(ex.render_xlsx(_data()))
    ws = wb["整改清单"]
    headers = [c.value for c in ws[1]]
    assert headers[0] == "序号"
    assert "SQL" in headers
    assert "扫描放大比" in headers
    assert ws.max_row == 2  # 表头 + 1 行
    assert ws.cell(row=2, column=1).value == 1
    assert ws.cell(row=2, column=4).value == "P1"


def test_xlsx_suggestion_sheet_has_ddl_column():
    """★ 索引 DDL 必须能进导出物（Phase 3 增量的产出不能导不出去）"""
    wb = _read_xlsx(ex.render_xlsx(_data()))
    ws2 = wb["建议明细"]
    headers = [c.value for c in ws2[1]]
    assert "索引DDL" in headers
    assert "改写建议SQL" in headers
    assert ws2.max_row == 3  # 表头 + 2 条建议
    ddl_col = headers.index("索引DDL") + 1
    ddl_values = [ws2.cell(row=r, column=ddl_col).value for r in (2, 3)]
    assert any(v and "ADD INDEX" in str(v) for v in ddl_values)


def test_xlsx_long_sql_is_truncated():
    """★ Excel 单元格硬上限 32767 ⇒ 必须截断，否则 openpyxl 直接抛异常"""
    long_sql = "SELECT * FROM t WHERE x = '" + ("a" * 5000) + "'"
    data = _data([_item(sql_sample=long_sql)])
    wb = _read_xlsx(ex.render_xlsx(data))
    ws = wb["整改清单"]
    headers = [c.value for c in ws[1]]
    sql_col = headers.index("SQL") + 1
    value = ws.cell(row=2, column=sql_col).value
    assert len(value) <= ex.MAX_CELL_SQL + len(ex.TRUNCATE_SQL_MARK)
    assert ex.TRUNCATE_SQL_MARK in value


def test_xlsx_summary_not_truncated_by_renderer():
    """★ 摘要的长度预算统一在**算值处**（``_summary_of``）做 ——
    渲染器不再二次截断，否则四种格式口径会分叉，而且会把语句截掉。"""
    data = _data([_item()])
    wb = _read_xlsx(ex.render_xlsx(data))
    ws = wb["整改清单"]
    headers = [c.value for c in ws[1]]
    col = headers.index("建议摘要") + 1
    value = ws.cell(row=2, column=col).value
    # 渲染器原样输出：语句完整
    assert "ALTER TABLE `appdb`.`t_noindex_demo` ADD INDEX" in value
    assert "ALGORITHM=INPLACE" in value


def test_xlsx_notice_sheet_has_mask_notice():
    wb = _read_xlsx(ex.render_xlsx(_data(mask_literal=False)))
    text = " ".join(
        str(c.value) for row in wb["说明"].iter_rows() for c in row if c.value
    )
    assert "未脱敏" in text
    assert "勿外传" in text

    wb2 = _read_xlsx(ex.render_xlsx(_data(mask_literal=True)))
    text2 = " ".join(
        str(c.value) for row in wb2["说明"].iter_rows() for c in row if c.value
    )
    assert "已脱敏" in text2


# ---------------------------------------------------------------- csv


def test_csv_has_bom_and_headers():
    content = ex.render_csv(_data())
    assert content.startswith(b"\xef\xbb\xbf")
    text = content.decode("utf-8-sig")
    assert "序号" in text.splitlines()[0]
    assert "扫描放大比" in text.splitlines()[0]


def test_csv_keeps_full_sql():
    """★ csv 没有单元格长度限制 ⇒ 给完整 SQL（xlsx 才截断）"""
    long_sql = "SELECT * FROM t WHERE x = '" + ("a" * 5000) + "'"
    content = ex.render_csv(_data([_item(sql_sample=long_sql)]))
    text = content.decode("utf-8-sig")
    assert ("a" * 5000) in text


def test_csv_has_mask_notice():
    text = ex.render_csv(_data(mask_literal=False)).decode("utf-8-sig")
    assert "未脱敏" in text
    assert "勿外传" in text


# ---------------------------------------------------------------- markdown / html


def test_markdown_contains_sql_and_suggestions():
    md = ex.render_markdown(_data())
    assert "慢 SQL 整改单" in md
    assert "```sql" in md
    assert "SELECT * FROM t_noindex_demo" in md
    assert "缺少索引" in md
    assert "ADD INDEX" in md
    assert "扫描放大比" in md


def test_markdown_contains_rewrite_sql_block():
    data = _data()
    data["rows"][0]["suggestions"][0]["rewrite_sql"] = "SELECT * FROM t WHERE biz_no IN ('a','b')"
    md = ex.render_markdown(data)
    assert "biz_no IN ('a','b')" in md


def test_markdown_notice():
    md = ex.render_markdown(_data(mask_literal=False))
    assert "未脱敏" in md
    assert "勿外传" in md


def test_html_contains_structure_and_ddl():
    html = ex.render_html(_data()).decode("utf-8")
    assert "<!DOCTYPE html>" in html
    assert "慢 SQL 整改单" in html
    assert "<pre>" in html
    assert "ADD INDEX" in html
    assert "未脱敏" in html


def test_html_escapes_markup():
    data = _data([_item(sql_sample="SELECT * FROM t WHERE x = '<script>alert(1)</script>'")])
    html = ex.render_html(data).decode("utf-8")
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


# ---------------------------------------------------------------- 耗时精度（2026-12-24 prod 真跑发现）


def test_avg_query_time_keeps_sub_millisecond_precision():
    """★ 亚毫秒耗时**不能被压成 0**。

    110 prod 真跑一批（batch_id=1）时发现：按执行次数倒序的 TOP3 平均耗时只有
    0.000491 / 0.000404 / 0.000367 秒 ⇒ 旧的 ``round(..., 3)`` 全部变成 0.0，
    整改单里「平均耗时(s)」一列全是 0，收件人会以为取数错了。
    ⇒ 秒级以下保留 6 位（与列表页 ``round(avg, 6)`` 口径一致）。
    """
    item = _item(metrics={
        "ts_cnt": 3530340,
        "Query_time_sum": 1733.9881591796875,
        "Query_time_pct_95": 0.0008,
        "Rows_examined_sum": 24985892.0,
        "Rows_sent_sum": 100.0,
    })
    row = ex.build_rows([item])[0]
    assert row["avg_query_time"] == 0.000491
    assert row["avg_query_time"] != 0
    # P95 同口径
    assert row["p95_query_time"] == 0.0008


def test_avg_query_time_keeps_large_value_readable():
    """大数**不要微秒噪声**：>=1s 保留 3 位（1733.9881591796875 -> 1733.988）"""
    item = _item(metrics={
        "ts_cnt": 1000,
        "Query_time_sum": 1733988.1591796875,
        "Query_time_pct_95": 42.123456,
        "Rows_examined_sum": 500000.0,
        "Rows_sent_sum": 10.0,
    })
    row = ex.build_rows([item])[0]
    assert row["avg_query_time"] == 1733.988
    assert row["p95_query_time"] == 42.123


def test_round_time_boundaries():
    """自适应精度的分界：|v| < 1 用 6 位，>= 1 用 3 位"""
    assert ex._round_time(0.9999999) == 1.0  # 0.9999999 -> 6 位 -> 1.0
    assert ex._round_time(0.00000049) == 0.0  # 极小值仍是 0（真的等于 0）
    assert ex._round_time(0.000491) == 0.000491
    assert ex._round_time(1.0) == 1.0
    assert ex._round_time(12.3456789) == 12.346


def test_xlsx_avg_query_time_cell_not_zero():
    """★ 落地核对：xlsx 单元格里**不能是 0**（亚毫秒查询）"""
    import io

    from openpyxl import load_workbook

    item = _item(metrics={
        "ts_cnt": 3530340,
        "Query_time_sum": 1733.9881591796875,
        "Query_time_pct_95": 0.0008,
        "Rows_examined_sum": 24985892.0,
        "Rows_sent_sum": 100.0,
    })
    content = ex.render_xlsx(ex.build_data(_batch_info(), [item]))
    wb = load_workbook(io.BytesIO(content))
    ws = wb["整改清单"]
    header = [c.value for c in ws[1]]
    idx = header.index("平均耗时(s)") + 1
    assert ws.cell(row=2, column=idx).value == 0.000491


def test_all_four_formats_share_same_time_precision():
    """★ 四种格式的耗时**必须是同一个值**（md 曾硬编码 %.3f ⇒ 与其它格式不一致）"""
    item = _item(metrics={
        "ts_cnt": 3530340,
        "Query_time_sum": 1733.9881591796875,
        "Query_time_pct_95": 0.0008,
        "Rows_examined_sum": 24985892.0,
        "Rows_sent_sum": 100.0,
    })
    data = ex.build_data(_batch_info(), [item])
    truth = data["rows"][0]["avg_query_time"]
    assert truth == 0.000491

    csv_text = ex.render_csv(data).decode("utf-8-sig")
    md_text = ex.render_markdown(data)
    html_text = ex.render_html(data).decode("utf-8")

    assert "0.000491" in csv_text
    assert "0.000491" in md_text, "md 仍把耗时压到 3 位"
    assert "0.000491" in html_text
