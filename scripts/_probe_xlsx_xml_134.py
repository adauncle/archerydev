# -*- coding: utf-8 -*-
"""抓 xlsx 内部 sheet XML 的原始 <v> —— 证明「文件里存的就是错的」而不是「显示问题」"""
import glob
import os
import zipfile

files = sorted(glob.glob("/opt/archery/prod/exports/archery_xlsx_e2e_*"), key=os.path.getmtime)
print("导出文件:", len(files))
for f in files[-4:]:
    print("\n=== %s (zip=%s) ===" % (os.path.basename(f), zipfile.is_zipfile(f)))
    if not zipfile.is_zipfile(f):
        print("   [跳过: 不是 zip]")
        continue
    with zipfile.ZipFile(f) as zf:
        inner = zf.namelist()[0]
        data = zf.read(inner)
    import io
    if not zipfile.is_zipfile(io.BytesIO(data)):
        print("   [内层不是 xlsx, 跳过: %s]" % inner)
        continue
    with zipfile.ZipFile(io.BytesIO(data)) as zf2:
        sheet = zf2.read("xl/worksheets/sheet1.xml").decode("utf-8")
    # 只看第 2 行 (第一条数据行)
    start = sheet.find("<row r=\"2\"")
    end = sheet.find("</row>", start) + 6
    print(sheet[start:end][:900])
