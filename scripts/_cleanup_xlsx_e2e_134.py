# -*- coding: utf-8 -*-
"""清理 134 dev 上 XLSX E2E 留下的痕迹

只清理本次 E2E 自己产生的东西:
  1. 测试库 archery_xlsx_e2e
  2. sql_export_workflow 里标题带 [E2E] 的工单行
  3. exports/ 下 archery_xlsx_e2e_* 导出文件
  4. 部署时留的 sql_export.py.fixed.bak
"""
import glob
import os

from sql.models import Instance, SqlExportWorkflow
from sql.engines import get_engine

# 1. 测试库
eng = get_engine(instance=Instance.objects.get(id=1))
rs = eng.query(db_name="", sql="DROP DATABASE IF EXISTS `archery_xlsx_e2e`", max_execution_time=30000)
print("drop db error=", rs.error)

# 2. E2E 工单行
rows = SqlExportWorkflow.objects.filter(title__startswith="[E2E]")
ids = list(rows.values_list("id", flat=True))
print("E2E 工单行:", ids)
deleted = rows.delete()
print("deleted =", deleted)

# 3. 导出文件
files = glob.glob("/opt/archery/prod/exports/archery_xlsx_e2e_*")
print("导出文件:", len(files))
for f in files:
    os.remove(f)
print("已删除导出文件 %d 个" % len(files))

# 4. 部署备份
bak = "/opt/archery/prod/sql/utils/sql_export.py.fixed.bak"
if os.path.exists(bak):
    os.remove(bak)
    print("已删除", bak)

# 复查
left = SqlExportWorkflow.objects.filter(title__startswith="[E2E]").count()
print("复查: 残留 E2E 工单 =", left)
print("复查: 残留导出文件 =", len(glob.glob("/opt/archery/prod/exports/archery_xlsx_e2e_*")))
rs = eng.query(db_name="", sql="SHOW DATABASES LIKE 'archery_xlsx_e2e'", max_execution_time=30000)
print("复查: 测试库是否还在 =", rs.rows)
