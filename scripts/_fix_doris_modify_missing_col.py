# -*- coding: utf-8 -*-
"""区分两种「查不到」: 查不动(None) vs Doris 侧没这一列(False)"""
import io
import sys

PATH = r"G:\MiniMax工作空间\archery_dev\sql\extensions\ddl_sync\services\sync_trigger.py"

with io.open(PATH, "rb") as f:
    text = f.read().decode("utf-8").replace("\r\n", "\n")


def replace_once(old, new, tag):
    global text
    if text.count(old) != 1:
        print("!! 锚点命中 %d 次: %s" % (text.count(old), tag))
        sys.exit(1)
    text = text.replace(old, new)
    print("OK  %s" % tag)


OLD1 = '''    def fetch(target_table, column):
        if target_table not in cache:
            cache[target_table] = _doris_table_columns(pair, target_table)
        table_cols = cache[target_table]
        if not table_cols:
            return None
        return table_cols.get(column)
'''

NEW1 = '''    def fetch(target_table, column):
        """None = 查不动 (连不上/表不存在); False = 表在但没这一列; dict = 列定义。"""
        if target_table not in cache:
            cache[target_table] = _doris_table_columns(pair, target_table)
        table_cols = cache[target_table]
        if table_cols is None:
            return None
        if column not in table_cols:
            return False
        return table_cols[column]
'''

replace_once(OLD1, NEW1, "1. fetcher 区分 查不动 / 无此列")

OLD2 = '''    meta = meta_fetcher(target_table, column)
    if meta is None:
        # 查不到目标列 (Doris 连不上 / 表不存在) -> 保守, 走原逻辑
        return "unknown", "", ""
'''

NEW2 = '''    meta = meta_fetcher(target_table, column)
    if meta is None:
        # 查不动 (Doris 连不上 / 表不存在) -> 保守, 走原逻辑
        return "unknown", "", ""
    if meta is False:
        # 表在, 但没有这一列 -> MODIFY 无从谈起
        return "drop", "", (
            "MODIFY COLUMN `%s` 未同步到 Doris: Doris 目标表无该列" % column
        )
'''

replace_once(OLD2, NEW2, "2. 分流处理 无此列")

out = text.replace("\n", "\r\n").encode("utf-8")
with io.open(PATH, "wb") as f:
    f.write(out)
print("写入完成 %d bytes / CRLF=%d" % (len(out), out.count(b"\r\n")))
