"""Phase 2-E3 —— 修生产审计日志 bulk_import 的 detail schema (不删只改)。

背景: 模板 _audit_log_detail.html line 63 写的是
      {% with tables=detail.tables|default:detail.table_names %}
Django 的 {% with %} 解析 filter 参数时不带 ignore_failures,
缺 key 会直接抛 VariableDoesNotExist -> 库对详情页 500。

正式的 bulk_import_view 同时写 tables + table_names 两个 key, 所以平时不炸;
但按 models.py docstring 里记的 schema ({"sync_type","count","tables"}) 写的行会炸。
本脚本把这类行补齐成正式 schema。

不删任何行, 只 UPDATE detail_json。
"""
import json

from sql.extensions.ddl_sync.models import DdlSyncAuditLog

p = print

p("=" * 78)
p("修复 bulk_import 审计日志 detail schema (110 prod)")
p("=" * 78)

fixed = 0
for log in DdlSyncAuditLog.objects.filter(action="bulk_import").order_by("id"):
    try:
        d = json.loads(log.detail_json) if log.detail_json else {}
    except (ValueError, TypeError):
        continue
    if not isinstance(d, dict):
        continue
    if "table_names" in d:
        p("  log_id=%s pair_id=%s 已有 table_names, 跳过" % (log.id, log.pair_id))
        continue

    old_keys = sorted(d.keys())
    tables = d.get("tables") or []
    d["table_names"] = tables
    d.setdefault("imported_count", d.get("count", len(tables)))
    d.setdefault("skipped_count", 0)
    d.setdefault("duration_ms", 0)
    log.detail_json = json.dumps(d, ensure_ascii=False)
    log.save(update_fields=["detail_json"])
    fixed += 1
    p("  log_id=%s pair_id=%s 已修复" % (log.id, log.pair_id))
    p("     修复前 keys = %s" % old_keys)
    p("     修复后 keys = %s" % sorted(d.keys()))
    p("     tables 条数 = %d, table_names 条数 = %d, imported_count = %s" % (
        len(d.get("tables") or []), len(d["table_names"]), d["imported_count"]))

p("")
p("共修复 %d 条" % fixed)

# 复核: 现在没有任何 bulk_import 行缺 table_names
left = 0
for log in DdlSyncAuditLog.objects.filter(action="bulk_import"):
    try:
        d = json.loads(log.detail_json) if log.detail_json else {}
    except (ValueError, TypeError):
        d = {}
    if isinstance(d, dict) and "table_names" not in d:
        left += 1
p("复核: 仍缺 table_names 的 bulk_import 行 = %d (期望 0)" % left)
p("复核: 审计日志总条数 = %d (期望 9, 没删任何行)" % DdlSyncAuditLog.objects.count())
p("AUDIT_FIX_OK" if left == 0 else "AUDIT_FIX_FAILED")
