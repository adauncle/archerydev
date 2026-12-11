"""110 prod 只读: 数据导出工单 #63 的原始值 / 列类型 / XLSX 里实际存的值

目的: 定位「XLSX 导出后三位变 0, CSV 正常」的真根因。
"""
import json
import os
import re
import zipfile

from sql.models import SqlExportWorkflow
from sql.engines import get_engine

out = {}

export = SqlExportWorkflow.objects.get(pk=63)
out["export"] = {
    "id": export.id, "title": export.title, "status": export.status,
    "export_format": export.export_format,
    "instance": export.instance.instance_name,
    "instance_id": export.instance.id,
    "db_name": export.db_name,
    "row_count": export.row_count,
    "file_path": export.file_path,
    "file_size": export.file_size,
    "sql_content": export.sql_content,
}

# ---- 跑一次查询, 看原始值与 Python 类型 (只读, LIMIT 3)
eng = get_engine(instance=export.instance)
sql = export.sql_content.rstrip().rstrip(";")
try:
    rs = eng.query(db_name=export.db_name, sql=sql + " LIMIT 3")
    out["query_error"] = getattr(rs, "error", None)
    rows = rs.rows or []
    out["column_list"] = rs.column_list
    sample = []
    for r in rows:
        row = []
        for v in r:
            row.append({"value": str(v), "type": type(v).__name__})
        sample.append(row)
    out["sample_rows"] = sample
except Exception as exc:
    out["query_error"] = str(exc)[:400]

# ---- 列类型
try:
    rs = eng.query(db_name=export.db_name, sql="SHOW COLUMNS FROM `tb_accesscard_account`")
    out["cols_show"] = [[str(x) for x in row] for row in (getattr(rs, "rows", rs) or [])][:40]
except Exception as exc:
    out["cols_show"] = "ERR %s" % str(exc)[:200]

# ---- XLSX 里实际存的 <v> (从导出的 zip 里读 sheet xml)
fp = export.file_path
out["zip_exists"] = bool(fp) and os.path.exists(fp)
if out["zip_exists"]:
    try:
        with zipfile.ZipFile(fp) as zf:
            names = zf.namelist()
            out["zip_names"] = names
            xlsx_name = [n for n in names if n.endswith(".xlsx")]
            if xlsx_name:
                import io
                data = zf.read(xlsx_name[0])
                with zipfile.ZipFile(io.BytesIO(data)) as xz:
                    out["xlsx_inner"] = xz.namelist()
                    sheet = xz.read("xl/worksheets/sheet1.xml").decode("utf-8", "replace")
                    # 取前 3 行原始 xml
                    rows_xml = re.findall(r"<row[^>]*>.*?</row>", sheet, re.S)
                    out["xlsx_first_rows_raw"] = rows_xml[:3]
    except Exception as exc:
        import traceback
        out["zip_err"] = traceback.format_exc()[:600]

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str))
