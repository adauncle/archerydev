# -*- coding: utf-8 -*-
"""改进早退路径的说明文案: 「列已存在」与「全是 MySQL 专有子句」要分开说。"""
import io
import sys

PATH = r"G:\MiniMax工作空间\archery_dev\sql\extensions\ddl_sync\services\sync_trigger.py"


def crlf(s: str) -> str:
    return s.replace("\n", "\r\n")


with io.open(PATH, "rb") as f:
    raw = f.read()
text = raw.decode("utf-8")

OLD = crlf('''        if already_existing and not dropped and not dropped_parts:
            # 整条语句的列**全部**已在目标表里 -> 幂等空跑, 不产生任何 Doris 变更
            note = "目标表已有所列的列, 无需变更: %s" % "; ".join(
                "列 `%s` —— %s" % (c, r) for c, r in already_existing)
        else:
            note = "列定义全是 MySQL 专有/不支持的子句"
            if dropped:
                note += " (%s)" % ", ".join(dropped)
            note += ", 无法转换"
            if dropped_parts:
                note += "; " + "; ".join(
                    "%s —— %s" % (p, r) for p, r in dropped_parts)
            if already_existing:
                note += "; 目标表已有所列的列: " + "; ".join(
                    "列 `%s` —— %s" % (c, r) for c, r in already_existing)''')

NEW = crlf('''        if already_existing:
            # 整条语句的列**全部**已在目标表里 -> 幂等空跑, 不产生任何 Doris 变更
            note = "目标表已有所列的列, 无需变更: %s" % "; ".join(
                "列 `%s` —— %s" % (c, r) for c, r in already_existing)
            if dropped or dropped_parts:
                note += "; 其余子句未同步到 Doris"
                if dropped:
                    note += " (MySQL 专有子句: %s)" % ", ".join(dropped)
                if dropped_parts:
                    note += "; " + "; ".join(
                        "%s —— %s" % (p, r) for p, r in dropped_parts)
        else:
            note = "列定义全是 MySQL 专有/不支持的子句"
            if dropped:
                note += " (%s)" % ", ".join(dropped)
            note += ", 无法转换"
            if dropped_parts:
                note += "; " + "; ".join(
                    "%s —— %s" % (p, r) for p, r in dropped_parts)''')

cnt = text.count(OLD)
if cnt != 1:
    print("!! 命中 %d 次 (应为 1) -> 中止" % cnt)
    sys.exit(1)
text = text.replace(OLD, NEW, 1)

with io.open(PATH, "wb") as f:
    f.write(text.encode("utf-8"))

with io.open(PATH, "rb") as f:
    raw2 = f.read()
print("ok; bytes=%d CRLF=%d bareLF=%d 替换字符=%d" % (
    len(raw2), raw2.count(b"\r\n"), raw2.count(b"\n") - raw2.count(b"\r\n"),
    raw2.count(b"\xef\xbf\xbd")))
