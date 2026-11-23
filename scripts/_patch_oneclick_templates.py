"""二进制精确改模板 (edit 工具匹配不上 emoji 附近的不可见字符时用)。

每条替换都断言命中数 == 1, 命中不了直接报错 —— 不留「以为改了其实没改」的坑。
"""
import io
import os
import sys

ROOT = r"G:\MiniMax工作空间\archery_dev"


def patch(rel_path, old, new, expect=1):
    path = os.path.join(ROOT, rel_path.replace("/", os.sep))
    with io.open(path, "rb") as f:
        data = f.read()
    old_b = old.encode("utf-8")
    new_b = new.encode("utf-8")
    n = data.count(old_b)
    if n != expect:
        raise SystemExit(
            "!! %s: 期望命中 %d 次, 实际 %d 次 —— 终止, 不写文件\n   old=%r"
            % (rel_path, expect, n, old[:120])
        )
    data = data.replace(old_b, new_b, expect)
    with io.open(path, "wb") as f:
        f.write(data)
    print("OK  %s  (命中 %d 次)" % (rel_path, n))


# ---------- 1. pair_detail.html: 按钮带现有配置条数 ----------
patch(
    "sql/extensions/ddl_sync/templates/ddl_sync/pair_detail.html",
    '<button type="button" id="btn-one-click-setup" class="btn-act ddlsync-btn-one-click">',
    '<!-- CUSTOM-MODIFIED: 按钮带上现有配置条数 (一键配覆盖二次确认要用) @ 2026-11-20 @ mavis -->\n'
    '    <!-- 关联: docs/changelogs/2026-11-20_ddl-sync-one-click-overwrite-guard.md -->\n'
    '    <button type="button" id="btn-one-click-setup" class="btn-act ddlsync-btn-one-click"\n'
    '            data-existing-count="{{ table_count }}">',
)

# ---------- 2. _one_click_modal.html: 标题 + hint 位 + Doris 文案 ----------
MODAL = "sql/extensions/ddl_sync/templates/ddl_sync/partials/_one_click_modal.html"

patch(
    MODAL,
    '<h5 class="modal-title">🎯 一键配 (按历史库)</h5>',
    '<!-- CUSTOM-MODIFIED: Doris 目标库的文案改成「按 Doris 目标表」 @ 2026-11-20 @ mavis -->\n'
    '    <!-- 关联: docs/changelogs/2026-11-20_ddl-sync-compute-diff-doris.md -->\n'
    '    <h5 class="modal-title">🎯 一键配 ({% if pair.target_instance.db_type == "doris" %}按 Doris 目标表{% else %}按历史库{% endif %})</h5>',
)

patch(
    MODAL,
    '<span class="ddlsync-badge ddlsync-badge-whitelist">白名单 (业务库 ∩ 历史库)</span>',
    '{% if pair.target_instance.db_type == "doris" %}\n'
    '              <span class="ddlsync-badge ddlsync-badge-whitelist">白名单 (Doris 有对应表)</span>\n'
    '              {% else %}\n'
    '              <span class="ddlsync-badge ddlsync-badge-whitelist">白名单 (业务库 ∩ 历史库)</span>\n'
    '              {% endif %}',
)

patch(
    MODAL,
    '<div class="text-muted" style="margin-left: 24px;">这些表业务库有, 历史库有, 默认要同步</div>',
    '{% if pair.target_instance.db_type == "doris" %}\n'
    '            <div class="text-muted" style="margin-left: 24px;">这些源表在 Doris 里有对应表 '
    '(ods_&lt;库简称&gt;_&lt;表名&gt;_&lt;后缀&gt;), 默认要同步</div>\n'
    '            {% else %}\n'
    '            <div class="text-muted" style="margin-left: 24px;">这些表业务库有, 历史库有, 默认要同步</div>\n'
    '            {% endif %}',
)

patch(
    MODAL,
    '<span class="ddlsync-badge ddlsync-badge-blacklist">黑名单 (业务库 - 历史库)</span>',
    '{% if pair.target_instance.db_type == "doris" %}\n'
    '              <span class="ddlsync-badge ddlsync-badge-blacklist">黑名单 (Doris 无对应表)</span>\n'
    '              {% else %}\n'
    '              <span class="ddlsync-badge ddlsync-badge-blacklist">黑名单 (业务库 - 历史库)</span>\n'
    '              {% endif %}',
)

patch(
    MODAL,
    '<div class="text-muted" style="margin-left: 24px;">这些表业务库独有, 不需要同步</div>',
    '{% if pair.target_instance.db_type == "doris" %}\n'
    '            <div class="text-muted" style="margin-left: 24px;">这些源表在 Doris 里没有对应表, 不需要同步</div>\n'
    '            {% else %}\n'
    '            <div class="text-muted" style="margin-left: 24px;">这些表业务库独有, 不需要同步</div>\n'
    '            {% endif %}',
)

patch(
    MODAL,
    '<div class="text-muted" style="margin-left: 24px;">这些表历史库独有, 业务库没有 (无源表, 无法同步)</div>',
    '{% if pair.target_instance.db_type == "doris" %}\n'
    '            <div class="text-muted" style="margin-left: 24px;">这些是本库简称下、Doris 里有但源库没有对应源表的表 '
    '(无源表, 无法同步)</div>\n'
    '            {% else %}\n'
    '            <div class="text-muted" style="margin-left: 24px;">这些表历史库独有, 业务库没有 (无源表, 无法同步)</div>\n'
    '            {% endif %}',
)

# hint 展示位 (插在差集计算结果标题后面)
patch(
    MODAL,
    '<h6 style="margin-top: 16px;">差集计算结果 (W1-D4 §1.2):</h6>',
    '<h6 style="margin-top: 16px;">差集计算结果 (W1-D4 §1.2):</h6>\n'
    '          <!-- CUSTOM-MODIFIED: 配置异常提示位 (Doris 简称没配 / 一张都没命中) @ 2026-11-20 @ mavis -->\n'
    '          <!-- 关联: docs/changelogs/2026-11-20_ddl-sync-compute-diff-doris.md -->\n'
    '          <div id="one-click-hint" class="alert alert-warning" style="display: none; margin-top: 10px;"></div>',
)

print("ALL_PATCH_OK")
