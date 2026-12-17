# -*- coding: utf-8 -*-
"""脱敏后的**数值等式 + 结构不变量**校验。

A/B 对照: SQL 块的结构性特征（语句条数 / 表名 / 分号位置 / 换行）一律与
`git show HEAD:<file>` 的原版逐项比对, 而不是跟写死的期望值比。

用法: python scripts/_verify_desensitize_equalities.py
"""
import io
import re
import subprocess
import sys
from decimal import Decimal

CH_XLSX = "docs/changelogs/2026-12-11_sql-export-xlsx-long-int-precision.md"
CH_MR6 = "docs/changelogs/2026-08-04_mr6-bigint-renderer.md"
CH_E8 = "docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md"
CH_E6 = "docs/changelogs/2026-11-23_ddl-sync-doris-comment-semicolon.md"

fails = []


def ok(cond, msg):
    print(("  ✔ " if cond else "  ✘ ") + msg)
    if not cond:
        fails.append(msg)


def read(p):
    with io.open(p, encoding="utf-8") as fh:
        return fh.read()


def read_head(p):
    raw = subprocess.run(["git", "show", "HEAD:%s" % p], capture_output=True).stdout
    return raw.decode("utf-8", "replace")


def g16(v):
    """openpyxl.compat.safe_string 对数值型的格式化"""
    return "%.16g" % v


def js_number(v):
    """JS Number -> String 的最短往返表示"""
    return int(Decimal(repr(float(v))).to_integral_value())


def sql_block(text):
    m = re.search(r"```sql\n(.*?)\n```", text, re.S)
    return m.group(1) if m else None


def skeleton(sql):
    """把一条 SQL 里的**所有数字**抹掉, 只留结构 —— 用于 A/B 比对。"""
    return re.sub(r"\d+", "#", sql)


def stmt_lines(sql):
    """只取 SQL 语句行 (去掉以 -- 开头的注释行) —— 注释里的姓名长度本就参差, 不参与结构比对"""
    return [ln for ln in sql.splitlines() if not ln.strip().startswith("--")]


print("=" * 78)
print("1. changelog 12-11 §2.2 的「输入 -> openpyxl 写进 XML 的值」表")
print("=" * 78)
t = read(CH_XLSX)
row_re = re.compile(r"^\|\s*`(\d+)`(?:（([^）]*)）)?\s*\|\s*`([^`]+)`", re.M)
checked = 0
for m in row_re.finditer(t):
    src, note, dst = m.group(1), m.group(2) or "", m.group(3)
    if "15 位" in note or "2^53" in note:
        continue  # 2^53 那两行是库常量, 与本次脱敏无关
    if src == dst:
        ok(g16(int(src)) == dst, "%s -> %s （不截断, 原样写出）" % (src, dst))
    else:
        ok(g16(int(src)) == dst,
           "%s -> %s（'%%.16g' 实算 = %s）" % (src, dst, g16(int(src))))
    checked += 1
ok(checked >= 3, "至少校验了 3 行（实校验 %d 行）" % checked)

print()
print("=" * 78)
print("2. changelog 12-11 §1 的「真值 -> Excel 里显示」")
print("=" * 78)
m = re.search(r"真值 `(\d+)` → Excel 里显示 `(\d+)`", t)
ok(bool(m), "「真值 -> 显示」这一行还在")
if m:
    truth, shown = int(m.group(1)), int(m.group(2))
    ok(len(str(truth)) == 18 and len(str(shown)) == 18,
       "两处都是 18 位（真值 %d 位 / 显示 %d 位）" % (len(str(truth)), len(str(shown))))
    ok(truth // 100 == shown // 100 and shown % 100 == 0,
       "显示值 = 真值末两位变 0（%d -> %d）" % (truth, shown))
    ok(int(Decimal(g16(truth))) == shown,
       "%%.16g 渲染的整数形 = 文档写的显示值（%s -> %s）" % (g16(truth), shown))

print()
print("=" * 78)
print("3. changelog 12-11 §5.2 的三列 XML 真值互不相同 (不能全塌成同一个)")
print("=" * 78)
vals = re.findall(r'<is><t>(\d{18})</t></is></c>\s*<!--\s*(车辆id|卡片id|账户id)\s*-->', t)
ok(len(vals) == 3, "三列 inlineStr 真值都在（实到 %d 个）" % len(vals))
if len(vals) == 3:
    nums = [int(v) for v, _ in vals]
    ok(len(set(nums)) == 3, "三个真值互不相同: %s" % nums)
    sci = re.findall(r'<v>([\d.]+e\+17)</v>', t)
    ok(len(set(sci)) >= 3, "至少 3 个互不相同的科学计数法形态: %s" % sorted(set(sci)))

print()
print("=" * 78)
print("4. changelog mr6 的「差 33」")
print("=" * 78)
tm = read(CH_MR6)
m = re.search(r"\| DB 原值 \| (\d+) \|", tm)
ok(bool(m), "「DB 原值」行还在")
if m:
    x = int(m.group(1))
    js = js_number(x)
    ok(len(str(x)) == 19, "DB 原值是 19 位（%d）" % len(str(x)))
    ok(x > 2 ** 53, "DB 原值 > 2^53（会触发前端 double 丢精度）")
    ok(js - x == 33, "前端 JSON.parse 后 = %d, 与文档写的「差 33」一致" % (js - x))
    ok("`%d`" % js in tm, "文档里的 JSON.parse 后值就是 %d" % js)
    ok(tm.count(str(x)) >= 5, "该真值在文档里前后一致（出现 %d 次）" % tm.count(str(x)))

print()
print("=" * 78)
print("5. e8 changelog 的 SQL 块: 与 HEAD 原版做结构 A/B 对照")
print("=" * 78)
new8, old8 = sql_block(read(CH_E8)), sql_block(read_head(CH_E8))
ok(bool(new8), "SQL 代码块还在")
if new8 and old8:
    ok(skeleton("\n".join(stmt_lines(new8))) == skeleton("\n".join(stmt_lines(old8))),
       "抹掉数字后的 SQL **语句行**与原版逐字符相同（表名/分号位置/空白）")
    ok(len(stmt_lines(new8)) == len(stmt_lines(old8)), "语句行数不变（%d 行）" % len(stmt_lines(new8)))
    ups = re.findall(r"^update (\S+) +set vehicle_id = (\d+) where id = (\d+);$", new8, re.M)
    ok(len(ups) == 4, "4 条 UPDATE（实到 %d 条）" % len(ups))
    ok([u[0] for u in ups] == ["accesscard_cardaccount", "accesscard_obuinfo",
                               "accesscard_cardaccount", "accesscard_obuinfo"],
       "表名与顺序不变")
    ok(len(set(u[1] for u in ups)) == 2, "vehicle_id 只有 2 个不同值（与原文一致）")
    ok(len(set(u[2] for u in ups)) == 4, "4 个 id 互不相同")
    ok(all(len(u[1]) == 18 for u in ups), "vehicle_id 仍是 18 位（与原值等长）")
    ok(all(len(u[2]) == 19 for u in ups), "id 仍是 19 位（与原值等长）")
    ok(new8.count(";") == old8.count(";"),
       "分号总数与原版一致（%d）" % new8.count(";"))
    ok("测试员提交的数据调用" in new8, "姓名已换成构造值")
    ok("各位好！" in new8 and "望审批人通过为感！" in new8, "称谓已改成角色词")
    m = re.search(r"审批编号：(\d+),", new8)
    ok(bool(m) and len(m.group(1)) == 21, "审批编号仍是 21 位（与原值等长）")

print()
print("=" * 78)
print("6. e6 changelog 的 SQL 块: 与 HEAD 原版做结构 A/B 对照")
print("=" * 78)
new6, old6 = sql_block(read(CH_E6)), sql_block(read_head(CH_E6))
ok(bool(new6), "SQL 代码块还在")
if new6 and old6:
    ok(skeleton("\n".join(stmt_lines(new6))) == skeleton("\n".join(stmt_lines(old6))),
       "抹掉数字后的 SQL **语句行**与原版逐字符相同")
    ok("delete from" in new6 and "pay_pass_set" in new6, "delete from pay_pass_set 还在")
    ok(new6.count(";") == old6.count(";"), "分号总数与原版一致（%d）" % new6.count(";"))
    ok("AND user_id = 757;" in new6, "AND user_id = 757; 结构不变")
    ok("请审批人批准" in new6, "称谓已改")
    ok("138****0001" in new6, "手机号已掩码")
    m = re.search(r"审批编号：(\d+),", new6)
    ok(bool(m) and len(m.group(1)) == 21, "审批编号仍是 21 位（与原值等长）")
    m = re.search(r"id = (\d+)", new6)
    ok(bool(m) and len(m.group(1)) == 19, "工单主键仍是 19 位（与原值等长）")

print()
print("=" * 78)
print("7. 脚本里的断言与造数仍然自洽")
print("=" * 78)
e2e = read("scripts/_e2e_xlsx_precision_134.py")
real = re.search(r"REAL = \[\s*([\d,\s]+?)\]", e2e)
cards = re.search(r"CARDS = \[([^\]]+)\]", e2e)
plates = re.search(r"PLATES = \[([^\]]+)\]", e2e)
ok(bool(real and cards and plates), "REAL / CARDS / PLATES 三组造数都在")
if real:
    nums = [int(x) for x in real.group(1).replace("\n", "").split(",") if x.strip()]
    ok(len(nums) == 4, "REAL 4 个（实 %d）" % len(nums))
    ok(all(len(str(n)) == 18 and n > 10 ** 15 for n in nums),
       "4 个都是 18 位且 > 10**15（Excel 存不下的量级）")
    ok(len(set(nums)) == 4, "4 个值互不相同")
if cards:
    cs = re.findall(r'"(\d+)"', cards.group(1))
    ok(len(cs) == 4 and all(len(c) == 16 for c in cs),
       "CARDS 4 个 16 位 VARCHAR 卡号（不截断）: %s" % cs)
if plates:
    ps = re.findall(r'"([^"]+)"', plates.group(1))
    ok(len(ps) == 4 and len(set(ps)) == 4, "PLATES 4 个互不相同的车牌: %s" % ps)

rr = read("scripts/_rerun_export63_110.py")
m = re.search(r'_xlsx_cell_value\((\d+)\)\s*\n\s*check\([^,]+,\s*v == "(\d+)"', rr)
ok(bool(m), "prod 复验脚本的取值与断言成对出现")
if m:
    ok(m.group(1) == m.group(2), "取值与断言一致: %s" % m.group(1))

mr = read("scripts/test_mr6_bigint.py")
m = re.search(r"\[4100, (\d+), 4, \"x\"\]", mr)
ok(bool(m), "mr6 脚本的造数行还在")
if m:
    v = m.group(1)
    ok(len(v) == 19, "mr6 造数是 19 位")
    ok(mr.count('"%s"' % v) >= 4, "带引号的字面量前后一致（%d 处）" % mr.count('"%s"' % v))
    ok(mr.count(v) >= 15, "该真值在脚本里处处一致（%d 处）" % mr.count(v))

print()
print("=" * 78)
print("8. 全仓换行/BOM 未被破坏（改动的 17+4 个文件）")
print("=" * 78)
CHANGED = [
    "docs/changelogs/2026-11-23_ddl-sync-doris-comment-semicolon.md",
    "docs/changelogs/2026-11-23_ddl-sync-detail-reason-and-table.md",
    "docs/changelogs/2026-12-11_sql-export-xlsx-long-int-precision.md",
    "docs/changelogs/2026-10-14_dba-bug-40-detail-comment-fallback.md",
    "docs/changelogs/2026-10-14_dba-bug-40.1-detail-comment-no-dup.md",
    "docs/changelogs/2026-10-14_v0.9.7-sqlexport-release-pack.md",
    "docs/changelogs/2026-08-04_mr6-bigint-renderer.md",
    "scripts/_doris_p2_e6_prod_verify.py",
    "scripts/_doris_p2_e8_drill.py",
    "scripts/_e2e_xlsx_precision_134.py",
    "scripts/_commit_msg_20261211_xlsx_precision.txt",
    "scripts/_probe_decimal_branch_134.py",
    "scripts/_probe_decimal_type_134.py",
    "scripts/_probe_openpyxl_134.py",
    "scripts/_rerun_export63_110.py",
    "scripts/test_mr6_bigint.py",
    "sql/utils/sql_export.py",
    "tests/test_db_diagnostic_display.py",
    "tests/test_ddl_sync_detail_reason_and_table.py",
    "tests/test_ddl_sync_doris_comment_semicolon.py",
    "tests/test_sql_export_xlsx_precision.py",
]
for p in CHANGED:
    newb = open(p, "rb").read()
    oldb = subprocess.run(["git", "show", "HEAD:%s" % p], capture_output=True).stdout
    same_eol = (newb.count(b"\r\n") == oldb.count(b"\r\n")
                and newb.count(b"\n") == oldb.count(b"\n"))
    same_bom = (newb[:3] == b"\xef\xbb\xbf") == (oldb[:3] == b"\xef\xbb\xbf")
    ok(same_eol and same_bom,
       "%-64s CRLF=%d LF=%d BOM=%s（与原版一致）"
       % (p.split("/")[-1], newb.count(b"\r\n"), newb.count(b"\n"),
          newb[:3] == b"\xef\xbb\xbf"))

print()
print("=" * 78)
if fails:
    print("❌ %d 项不通过:" % len(fails))
    for f in fails:
        print("   - %s" % f)
    sys.exit(1)
print("✔ 全部数值等式与结构不变量校验通过")
