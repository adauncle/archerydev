# -*- coding: utf-8 -*-
"""给 _doris_after_clause 的词扫描加保护 (中文字符 isalpha() 也为 True)。"""
import io
import sys

PATH = r"G:\MiniMax工作空间\archery_dev\sql\extensions\ddl_sync\services\sync_trigger.py"


def crlf(s: str) -> str:
    return s.replace("\n", "\r\n")


with io.open(PATH, "rb") as f:
    raw = f.read()
text = raw.decode("utf-8")

OLD = crlf('''        if depth == 0 and (ch.isalpha() or ch == "_"):
            word = re.match(r"[A-Za-z_][\\w$]*", text[i:]).group(0)
            if word.upper() == "AFTER":
                positions.append(i)
            i += len(word)
            continue''')

NEW = crlf('''        if depth == 0 and (ch.isalpha() or ch == "_"):
            # ⚠ ch.isalpha() 对**中文字符**也成立 -> 正则可能匹配不到 (只认 ASCII 词)
            m = re.match(r"[A-Za-z_][\\w$]*", text[i:])
            if m:
                word = m.group(0)
                if word.upper() == "AFTER":
                    positions.append(i)
                i += len(word)
                continue''')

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
