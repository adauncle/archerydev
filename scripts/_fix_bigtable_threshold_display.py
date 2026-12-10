# -*- coding: utf-8 -*-
"""大表告警阈值口径修复 —— 改 3 个 CRLF 文件 (二进制读写, 保住 CRLF)

纪律: CRLF 文件必须用二进制/显式 \\r\\n 替换, 文本模式会把整文件转成 LF。
"""
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = r"G:\MiniMax工作空间\archery_dev"

EDITS = []

# ---------------------------------------------------------------- column_diff.py
EDITS.append((
    r"sql\extensions\ddl_gh_ost\services\column_diff.py",
    '''        return {
            "table_name": size_info["table_name"],
            "rows": size_info["rows"],
            "size_mb": size_info["size_mb"],
            "row_threshold": row_threshold,
            "size_threshold_mb": size_threshold_mb,
        }
    return None''',
    '''        return {
            "table_name": size_info["table_name"],
            "rows": size_info["rows"],
            "size_mb": size_info["size_mb"],
            "row_threshold": row_threshold,
            "size_threshold_mb": size_threshold_mb,
            ## CUSTOM-MODIFIED: 2026-12-10 补人话口径 @ mavis
            ## 关联: docs/changelogs/2026-12-10_big-table-alert-threshold-display-mismatch.md
            ## 业务: table_risk 不可用时走这个 fallback, 模板要显示 threshold_desc,
            ##       不补的话页面会显示空的口径描述。
            "threshold_desc": "旧阈值口径：%d 行 或 %d MB；本表 %s 行 / %s MB" % (
                row_threshold, size_threshold_mb,
                size_info["rows"], size_info["size_mb"]),
        }
    return None''',
))

# ---------------------------------------------------------------- detail.html
EDITS.append((
    r"sql\templates\detail.html",
    '''                    行数 <strong>{{ big_table_alert.rows|default:0 }}</strong> / 数据大小 <strong>{{ big_table_alert.size_mb }} MB</strong>
                    （阈值: {{ big_table_alert.row_threshold }} 行 或 {{ big_table_alert.size_threshold_mb }} MB）''',
    '''                    行数 <strong>{{ big_table_alert.rows|default:0 }}</strong> / 数据大小 <strong>{{ big_table_alert.size_mb }} MB</strong>
                    <!-- CUSTOM-MODIFIED: 2026-12-10 显示**实际生效**的判定口径 @ mavis -->
                    <!-- 关联: docs/changelogs/2026-12-10_big-table-alert-threshold-display-mismatch.md -->
                    <!-- 业务: 原来显示的是旧全局阈值 (10万行 / 100MB), 根本没参与判定 ——
                     <!--       实际判定用分档阈值 (COPY 30MB / INPLACE 50MB / INSTANT 无视),
                     <!--       页面显示的数字跟判定的数字对不上, 用户看不懂。 -->
                    （判定依据: {{ big_table_alert.threshold_desc }}）''',
))

EDITS.append((
    r"sql\templates\detail.html",
    '''                        <code style="background:rgba(176,99,103,0.1);padding:1px 6px;border-radius:3px;color:#b06367;">{{ bt.table_name }}</code>
                        行数 <strong>{{ bt.rows|default:0 }}</strong> / 大小 <strong>{{ bt.size_mb }} MB</strong>
                    </div>''',
    '''                        <code style="background:rgba(176,99,103,0.1);padding:1px 6px;border-radius:3px;color:#b06367;">{{ bt.table_name }}</code>
                        行数 <strong>{{ bt.rows|default:0 }}</strong> / 大小 <strong>{{ bt.size_mb }} MB</strong>
                        <!-- CUSTOM-MODIFIED: 2026-12-10 每张表带自己的判定口径 @ mavis -->
                        <!-- 关联: docs/changelogs/2026-12-10_big-table-alert-threshold-display-mismatch.md -->
                        <!-- 业务: 多表工单里不同表可能一条 COPY 一条 INPLACE, 口径不一样。 -->
                        {% if bt.threshold_desc %}
                        <div style="margin-top:2px;font-size:12px;color:#8a6a6c;">判定依据: {{ bt.threshold_desc }}</div>
                        {% endif %}
                    </div>''',
))

# ---------------------------------------------------------------- sqlsubmit.html
EDITS.append((
    r"sql\templates\sqlsubmit.html",
    """                                    '行数 <strong>' + bta.rows + '</strong> / 数据大小 <strong>' + bta.size_mb + ' MB</strong>' +
                                    ' (阈值: ' + bta.row_threshold + ' 行 或 ' + bta.size_threshold_mb + ' MB)' +""",
    """                                    '行数 <strong>' + bta.rows + '</strong> / 数据大小 <strong>' + bta.size_mb + ' MB</strong>' +
                                    // CUSTOM-MODIFIED: 2026-12-10 显示**实际生效**的判定口径 @ mavis
                                    // 关联: docs/changelogs/2026-12-10_big-table-alert-threshold-display-mismatch.md
                                    // 业务: 原来显示旧全局阈值 (10万行 / 100MB), 不参与判定, 与实际分流对不上。
                                    //       threshold_desc 是人话口径; 老 dict 兜底回旧拼法。
                                    ' (判定依据: ' + (bta.threshold_desc || ('阈值: ' + bta.row_threshold + ' 行 或 ' + bta.size_threshold_mb + ' MB')) + ')' +""",
))

EDITS.append((
    r"sql\templates\sqlsubmit.html",
    """                                '行数 <strong>' + bta.rows + '</strong> / 数据大小 <strong>' + bta.size_mb + ' MB</strong>' +
                                ' (阈值: ' + bta.row_threshold + ' 行 或 ' + bta.size_threshold_mb + ' MB)' +""",
    """                                '行数 <strong>' + bta.rows + '</strong> / 数据大小 <strong>' + bta.size_mb + ' MB</strong>' +
                                // CUSTOM-MODIFIED: 2026-12-10 显示**实际生效**的判定口径 @ mavis
                                // 关联: docs/changelogs/2026-12-10_big-table-alert-threshold-display-mismatch.md
                                ' (判定依据: ' + (bta.threshold_desc || ('阈值: ' + bta.row_threshold + ' 行 或 ' + bta.size_threshold_mb + ' MB')) + ')' +""",
))

# ---------------------------------------------------------------- 执行
for rel, old, new in EDITS:
    path = ROOT + "\\" + rel
    with open(path, "rb") as f:
        data = f.read()
    old_b = old.replace("\n", "\r\n").encode("utf-8")
    new_b = new.replace("\n", "\r\n").encode("utf-8")
    cnt = data.count(old_b)
    if cnt != 1:
        print("!! %s 命中 %d 次 (期望 1) —— 已跳过" % (rel, cnt))
        sys.exit(1)
    data = data.replace(old_b, new_b)
    with open(path, "wb") as f:
        f.write(data)
    print("OK  %s  (%d -> %d bytes)" % (rel, len(data) - len(new_b) + len(new_b),
                                        len(data)))

# ---------------------------------------------------------------- 校验: 无乱码 + CRLF 保持
for rel, _o, _n in EDITS:
    path = ROOT + "\\" + rel
    with open(path, "rb") as f:
        b = f.read()
    crlf = b.count(b"\r\n")
    lf = b.count(b"\n")
    bad = b.count(b"\xef\xbf\xbd")
    print("CHECK %-60s CRLF=%-6d bare_LF=%-4d U+FFFD=%d" % (rel, crlf, lf - crlf, bad))
    if bad:
        print("!! 出现替换字符, 退出")
        sys.exit(1)
print("ALL OK")
