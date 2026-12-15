# -*- coding: utf-8 -*-
"""修 rebuild_pending_status 的时间处理: 尊重 settings.USE_TZ (项目是 False, MySQL 不接受 aware datetime)。

⚠ views.py 是 CRLF —— 必须二进制读写。
"""
import io
import sys

PATH = "sql/extensions/ddl_gh_ost/views.py"

with io.open(PATH, "rb") as f:
    TEXT = f.read().decode("utf-8")

OLD = """    raw = (request.GET.get("since") or "").strip()
    since = parse_datetime(raw) if raw else None
    if since is None:
        since = timezone.now() - timedelta(seconds=10)
    elif timezone.is_naive(since):
        since = timezone.make_aware(since, timezone.get_current_timezone())
"""

NEW = """    raw = (request.GET.get("since") or "").strip()
    since = parse_datetime(raw) if raw else None
    if since is None:
        since = timezone.now() - timedelta(seconds=10)
    elif settings.USE_TZ:
        if timezone.is_naive(since):
            since = timezone.make_aware(since, timezone.get_current_timezone())
    elif timezone.is_aware(since):
        # ★ 项目 USE_TZ=False —— MySQL 后端不接受 aware datetime, 统一转成 naive 本地时间
        since = timezone.make_naive(since, timezone.get_current_timezone())
"""

old_c = OLD.replace("\n", "\r\n")
new_c = NEW.replace("\n", "\r\n")
n = TEXT.count(old_c)
if n != 1:
    print("!!! 匹配数不对 (%d)" % n)
    sys.exit(1)
TEXT = TEXT.replace(old_c, new_c)

# --- 顺带修: rebuild_pending_status docstring 里关联的 changelog 路径引错了 ---
OLD_REF = "## 关联: docs/changelogs/2026-12-14_ddl-sync-doris-modify-comment-only.md"
NEW_REF = "## 关联: docs/changelogs/2026-12-15_gh-ost-rebuild-progress-new-tab.md"
if OLD_REF in TEXT:
    TEXT = TEXT.replace(OLD_REF, NEW_REF)
    print("OK: changelog 关联路径已修正")
else:
    print("!! changelog 关联路径未找到(可能已修), 跳过")

with io.open(PATH, "wb") as f:
    f.write(TEXT.encode("utf-8"))

raw = TEXT.encode("utf-8")
print("OK CRLF=%d, 裸LF=%d, 替换符=%d" % (
    raw.count(b"\r\n"), raw.count(b"\n") - raw.count(b"\r\n"), raw.count(b"\xef\xbf\xbd")))
