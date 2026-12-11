"""110 prod 只读: 只看 #63 的原始值类型 + XLSX 里实际存的 <v> (紧凑输出)"""
import io
import json
import os
import re
import zipfile

from sql.models import SqlExportWorkflow
from sql.engines import get_engine

export = SqlExportWorkflow.objects.get(pk=63)
eng = get_engine(instance=export.instance)

# 1. 车辆id 这一列的原始值 + Python 类型
sql = export.sql_content.rstrip().rstrip(";")
rs = eng.query(db_name=export.db_name, sql=sql + " LIMIT 3")
cols = rs.column_list or []
idx = cols.index("车辆id") if "车辆id" in cols else 1
print("###COLS", json.dumps(cols, ensure_ascii=False))
for r in (rs.rows or [])[:3]:
    v = r[idx]
    print("###RAW value=%r type=%s" % (v, type(v).__name__))

# 2. vehicle_id 的列类型
rs2 = eng.query(db_name=export.db_name, sql="SHOW COLUMNS FROM `tb_vehicle`")
print("###SHOWCOLS_ERR", getattr(rs2, "error", None))
for row in (getattr(rs2, "rows", rs2) or []):
    print("###COL", " | ".join(str(x) for x in row))

# 3. XLSX 里实际存的 <v>
fp = export.file_path
print("###ZIP", fp, os.path.exists(fp))
with zipfile.ZipFile(fp) as zf:
    xlsx_name = [n for n in zf.namelist() if n.endswith(".xlsx")][0]
    data = zf.read(xlsx_name)
with zipfile.ZipFile(io.BytesIO(data)) as xz:
    sheet = xz.read("xl/worksheets/sheet1.xml").decode("utf-8", "replace")
    print("###SHEETLEN", len(sheet))
    rows_xml = re.findall(r"<row[^>]*>.*?</row>", sheet, re.S)
    for i, rx in enumerate(rows_xml[:3]):
        print("###ROW%d" % i, rx[:1500])
    # sharedStrings
    try:
        ss = xz.read("xl/sharedStrings.xml").decode("utf-8", "replace")
        print("###SHARED", ss[:600])
    except Exception as exc:
        print("###SHARED_ERR", exc)
print("###DONE")
