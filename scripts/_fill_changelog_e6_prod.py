# -*- coding: utf-8 -*-
"""回填 changelog: §4.2 拍板确认 + §7 110 prod 上线记录 (二进制读写, 断言命中数)。"""
import io

P = "docs/changelogs/2026-11-23_ddl-sync-doris-comment-semicolon.md"

d = io.open(P, "rb").read()

# ---- 1. §4.2 补拍板确认 (改前/改后两段) ----
OLD1 = (
    "\u6309**\u9009\u9879\u2460**\u5b9e\u65bd\uff08\u4fdd\u5b88\uff09\uff1a\u53ea\u542f\u7528 Doris "
    "\u5206\u652f\u7684\u65b0\u987a\u5e8f\uff0cMySQL \u8def\u7ebf\u4fdd\u6301\u73b0\u72b6\u3002\n"
    "\n"
    "\u9009\u9879\u2461\u7684\u6570\u636e\u5df2\u6d4b\u51fa\uff08\u89c1 \u00a73.2\uff0c\u5b9e\u9645\u884c\u4e3a\u5f71\u54cd = 0\uff09"
    "\uff0c**\u82e5\u4ea7\u54c1\u8d1f\u8d23\u4eba\u8981\u6c42\u4e00\u5e76\u4fee MySQL \u8def\u7ebf**\uff0c\n"
    "\u53ea\u9700\u628a `_extract_all_alters` \u7684\u8c03\u7528\u6539\u6210 `comment_first=True` \u5e76\u8865\u8dd1\u56de\u5f52\u3002"
).encode("utf-8")

NEW1 = (
    "\u6309**\u9009\u9879\u2460**\u5b9e\u65bd\uff08\u4fdd\u5b88\uff09\uff1a\u53ea\u542f\u7528 Doris "
    "\u5206\u652f\u7684\u65b0\u987a\u5e8f\uff0cMySQL \u8def\u7ebf\u4fdd\u6301\u73b0\u72b6\u3002\n"
    "\n"
    "\u9009\u9879\u2461\u7684\u6570\u636e\u5df2\u6d4b\u51fa\uff08\u89c1 \u00a73.2\uff0c\u5b9e\u9645\u884c\u4e3a\u5f71\u54cd = 0\uff09"
    "\uff1b\u82e5\u672a\u6765\u8981\u4e00\u5e76\u4fee MySQL \u8def\u7ebf\uff0c\n"
    "\u53ea\u9700\u628a `_extract_all_alters` \u7684\u8c03\u7528\u6539\u6210 `comment_first=True` \u5e76\u8865\u8dd1\u56de\u5f52\uff08\u5f00\u5173\u5df2\u7559\u597d\uff09\u3002\n"
    "\n"
    "> **2026-11-23 \u4ea7\u54c1\u8d1f\u8d23\u4eba\u62cd\u677f\u786e\u8ba4**\uff1a\u9009\u9879\u2460\uff08\u53ea\u4fee Doris \u5206\u652f\uff09"
    "\uff0cMySQL \u8def\u7ebf\u4e0d\u52a8\uff1b\u5e76\u540c\u610f\u63a8 110 prod \u5e76\u590d\u9a8c\u3002"
).encode("utf-8")

assert d.count(OLD1) == 1, "OLD1 count=%d" % d.count(OLD1)
d = d.replace(OLD1, NEW1)

# ---- 2. 插入 §7 上线记录 (放在 §6 关联文件 之前) ----
ANCHOR = "## 6. \u5173\u8054\u6587\u4ef6".encode("utf-8")
assert d.count(ANCHOR) == 1, "ANCHOR count=%d" % d.count(ANCHOR)

SECTION = """## 7. 110 prod \u4e0a\u7ebf\u8bb0\u5f55\uff082026-11-23\uff09

| \u9879 | \u5185\u5bb9 |
|---|---|
| \u6388\u6743 | \u4ea7\u54c1\u8d1f\u8d23\u4eba\u5f53\u8f6e\u660e\u786e\u70b9\u5934\u300c\u63a8 110 prod \u5e76\u590d\u9a8c\u300d |
| \u6539\u52a8\u6587\u4ef6 | `sql/extensions/ddl_sync/services/sync_trigger.py`\uff08**\u4ec5\u6b64 1 \u4e2a**\uff09 |
| \u6570\u636e\u5e93\u8fc1\u79fb | \u65e0\uff08\u672c\u6b21\u4e0d\u6539 model\uff09 |
| \u4e0a\u7ebf\u524d md5 | `479e8327af72d6fe978c44f63d272a1b` |
| \u4e0a\u7ebf\u540e md5 | `15394ecbab58aee4f5a3b7750ccc153e`\uff08== \u4ed3\u5e93\u4e00\u81f4\uff09 |
| \u6743\u9650 | `archery:archery` 664\uff08\u4e0e\u73b0\u7f51\u539f\u6709\u4fdd\u6301\u4e00\u81f4\uff09 |
| \u670d\u52a1\u91cd\u542f | `archery-v114-gunicorn` + `archery-v114-qcluster` **\u4e24\u4e2a\u90fd\u91cd\u542f** \u2192 \u5747 active |
| \u56de\u6eda\u951a\u70b9 | `_bak_doris_sync_e6_20261123/sync_trigger.py.bak`\uff08md5 == \u4e0a\u7ebf\u524d\uff09 |

### 7.1 \u4e0a\u7ebf\u540e\u590d\u9a8c\uff0814/14\uff09

**\u5bf9\u7167\u4e0a\u7ebf\u524d\u57fa\u7ebf**\uff08\u57fa\u7ebf\u662f\u6539\u52a8**\u4e4b\u524d**\u843d\u76d8\u7684 JSON\uff0c\u4e0d\u662f\u73b0\u8bfb\u73b0\u6bd4\uff09\uff1a

| \u65ad\u8a00 | \u7ed3\u679c |
|---|---|
| \u90e8\u7f72\u6587\u4ef6 md5 \u4e0e\u4e0a\u7ebf\u524d\u4e0d\u540c\uff08\u4ee3\u7801\u786e\u5b9e\u6362\u6389\u4e86\uff09 | \u2705 |
| DB \u8ba1\u6570\uff1a\u5e93\u5bf9 21 / Doris \u5e93\u5bf9 2 / \u6e05\u5355 1666 / history 50 / \u5ba1\u8ba1\u65e5\u5fd7 13 / \u955c\u50cf\u5de5\u5355 34 / \u5de5\u5355 5105 / Doris \u955c\u50cf\u5de5\u5355 0 | \u2705 \u5168\u90e8\u9010\u9879\u76f8\u7b49 |
| **\u9010\u5e93\u5bf9\u660e\u7ec6**\uff08\u540d / \u767d / \u9ed1 / history\uff0c21 \u4e2a\u5e93\u5bf9\u9010\u9879\uff09 | \u2705 \u5168\u90e8\u76f8\u7b49 |
| Doris \u5206\u652f\u5df2\u80fd\u8bc6\u522b wf#5111 \u7684 DELETE | \u2705 `delete pay_pass_set` |
| Doris \u5206\u652f\u5df2\u80fd\u8bc6\u522b wf#5040 \u7684\u4e24\u6761 DELETE | \u2705 guarantor + order |
| MySQL \u8def\u7ebf\u8bc6\u522b\u7ed3\u679c\u4e0e\u4e0a\u7ebf\u524d**\u9010\u6761\u76f8\u540c** | \u2705 \u90fd\u662f `[]` |
| MySQL \u8def\u7ebf\u9ed8\u8ba4\u62c6\u6cd5\u4ecd\u7b49\u4e8e\u65e7\u7b97\u6cd5 | \u2705 |

\u4e0a\u7ebf\u524d\u73b0\u573a\uff08\u7559\u8bc1\uff09\uff1a\u6539\u524d Doris \u5206\u652f\u628a wf#5111 \u5224\u6210
`('other', '', False)` \u2014\u2014 \u4e0e\u751f\u4ea7 hist id=54 \u5b8c\u5168\u540c\u6b3e\u3002

### 7.2 \u670d\u52a1\u5065\u5eb7

| \u68c0\u67e5 | \u7ed3\u679c |
|---|---|
| `systemctl is-active` gunicorn / qcluster | \u2705 active / active |
| \u771f\u5b9e HTTP `GET /` | \u2705 302\uff08\u8df3\u767b\u5f55\uff09 |
| \u771f\u5b9e HTTP `GET /login/` | \u2705 200 |
| \u771f\u5b9e HTTP `GET /sql/` | \u2705 302\uff08\u8df3\u767b\u5f55\uff09 |
| \u91cd\u542f\u540e gunicorn \u65e5\u5fd7 | \u2705 \u65e0 ERROR / Traceback\uff08\u552f\u4e00\u4e00\u6761 ERROR \u662f\u91cd\u542f\u65f6\u7684 SIGTERM\uff0c\u5c5e\u6b63\u5e38\uff09 |

### 7.3 \u6e05\u7406

110 prod \u4e0a\u672c\u8f6e\u7528\u5230\u7684 4 \u4e2a\u4e34\u65f6\u811a\u672c\uff08`_doris_p2_e6_impact.py` / `_doris_p2_e6_impact2.py` /
`_dump_wf_sql.py` / `_doris_p2_e6_prod_verify.py`\uff09\u4e0e\u57fa\u7ebf JSON \u5df2\u5220\u9664\uff1b
134 dev \u7684\u6f14\u7ec3\u811a\u672c\u4e5f\u5df2\u5220\u9664\u3002\u56de\u6eda\u951a\u70b9\u76ee\u5f55**\u4fdd\u7559**\u3002

"""

d = d.replace(ANCHOR, SECTION.encode("utf-8") + ANCHOR)

io.open(P, "wb").write(d)

d2 = io.open(P, "rb").read()
assert d2.count(SECTION.encode("utf-8")) == 1
assert d2.count(NEW1) == 1
print("OK: changelog updated, bytes=%d, bare_LF=%d"
      % (len(d2), d2.count(b"\n") - d2.count(b"\r\n")))
