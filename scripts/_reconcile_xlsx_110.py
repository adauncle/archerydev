# -*- coding: utf-8 -*-
"""110 prod: XLSX 精度修复发布后的零副作用对账

对比基线 (上一轮 Doris 修复上线后):
    SqlWorkflow 5225 / SqlWorkflowContent 5225 / DdlSyncHistory 464
    DdlSyncAuditLog 39 / DdlSyncPair 32
本次只应变动: sql_export_workflow 的 #63 一行 (file_path/file_size/finished_at/sys_time)
"""
import os

from sql.models import SqlExportWorkflow
from sql.models import SqlWorkflow
from sql.models import SqlWorkflowContent
from sql.extensions.ddl_sync.models import DdlSyncHistory, DdlSyncAuditLog, DdlSyncPair

print("=== 全局行数对账 ===")
print("  SqlWorkflow        =", SqlWorkflow.objects.count())
print("  SqlWorkflowContent =", SqlWorkflowContent.objects.count())
print("  DdlSyncHistory     =", DdlSyncHistory.objects.count())
print("  DdlSyncAuditLog    =", DdlSyncAuditLog.objects.count())
print("  DdlSyncPair        =", DdlSyncPair.objects.count())
print("  SqlExportWorkflow  =", SqlExportWorkflow.objects.count(), "(基线 62, 本次 #63 重跑不新增行)")

print("=== 最近被修改的导出工单 (按 sys_time 倒序前 5) ===")
for e in SqlExportWorkflow.objects.order_by("-sys_time")[:5]:
    print("  id=%s sys_time=%s status=%s title=%r" % (e.id, e.sys_time, e.status, e.title))

print("=== #63 终态 ===")
e63 = SqlExportWorkflow.objects.get(pk=63)
print("  status      =", e63.status)
print("  file_path   =", e63.file_path)
print("  file_size   =", e63.file_size)
print("  row_count   =", e63.row_count)
print("  finished_at =", e63.finished_at)
print("  新文件存在   =", os.path.exists(e63.file_path))
print("  旧文件仍在   =", os.path.exists(
    "/dbdata/archery_v114_c9236a0/exports/hly_accesscard_20261211092641_62a991f9.zip"))

print("=== exports 目录 #63 相关文件 ===")
import glob
for f in sorted(glob.glob("/dbdata/archery_v114_c9236a0/exports/hly_accesscard_*.zip")):
    print("  %s  %s bytes" % (os.path.basename(f), os.path.getsize(f)))
