# -*- coding: utf-8 -*-
"""生成「本轮改动前」的 sync_trigger.py (A/B 对照用)。

本轮改动 = 把 Doris MODIFY COLUMN 的判定基准从「Doris 目标列当前 comment」
改成「源库当前 (改动前) comment」。A/B 对照要把改动前那版**单独**生成一份文件,
部署到 134 dev 跑同一套 E2E, 复现语义反转。

用法:
    python scripts/_make_ab_old_sync_trigger.py
    -> scripts/_ab_old_sync_trigger.py   (只读参考, 不参与发布)
"""
import importlib.util
import io
import os

FIX = os.path.join("scripts", "_fix_doris_modify_source_basis.py")
SRC = "sql/extensions/ddl_sync/services/sync_trigger.py"
OUT = os.path.join("scripts", "_ab_old_sync_trigger.py")

spec = importlib.util.spec_from_file_location("fixmod", FIX)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)   # main() 有 __main__ 守卫, 导入不会改文件

rev_pairs = [(new, old) for old, new in mod.PAIRS]

with io.open(SRC, "rb") as f:
    text = f.read().decode("utf-8")
text = mod.apply_pairs(text, rev_pairs)

with io.open(OUT, "wb") as f:
    f.write(text.encode("utf-8"))

raw = text.encode("utf-8")
print("OK 生成 %s (%d bytes); CRLF=%d, 裸LF=%d, 替换符=%d" % (
    OUT, len(raw), raw.count(b"\r\n"),
    raw.count(b"\n") - raw.count(b"\r\n"), raw.count(b"\xef\xbf\xbd")))
print("### 该版本判定基准 = Doris 目标列当前 comment (改动前)")
