# -*- coding: utf-8 -*-
"""134 dev: 摸清做 XLSX 精度 E2E 需要的环境 (实例 / 库 / openpyxl 版本)

只读探查, 不写数据。
"""
from sql.models import Instance

print("=== openpyxl 版本 ===")
import openpyxl
print("openpyxl", openpyxl.__version__)

print("=== 实例列表 ===")
for i in Instance.objects.all().order_by("id"):
    print(
        "id=%s name=%r type=%r host=%s port=%s db_name=%r charset=%s"
        % (
            i.id,
            i.instance_name,
            i.type,
            i.host,
            i.port,
            i.db_name,
            getattr(i, "charset", ""),
        )
    )

print("=== 本机 MySQL 连接测试 (走 134 dev 的 archery 库引擎) ===")
from sql.engines import get_engine

for iid in (1,):
    try:
        eng = get_engine(instance=Instance.objects.get(id=iid))
        rs = eng.query(db_name="information_schema", sql="SELECT VERSION() AS v", max_execution_time=10000)
        print("instance", iid, "error=", rs.error, "rows=", rs.rows)
    except Exception as e:
        print("instance", iid, "ERR", type(e).__name__, e)
