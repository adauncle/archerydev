# -*- coding: utf-8 -*-
"""134 dev: 生成碎片回收选表页的**浏览器行为测试页** (真实渲染 HTML + 桩 fetch)。

用途: 验证「点开始回收 -> 进度页新标签页打开、当前页不跳转」这条**浏览器行为**。
做法:
  1. 用 Django test client 以 e2e_rebuild_user 登录, GET /gh_ost/rebuild/select/ 取**真实渲染后**的 HTML
  2. 在页面内联脚本之前注入桩: confirm() 自动同意 + fetch 打桩 (不碰真接口)
  3. 写到 /opt/archery/prod/static/e2e_rebuild_harness.html (whitenoise 可直接访问)
     —— 跑完用 scripts/_e2e_rebuild_cleanup_134.py 删掉

用法: python scripts/_probe_run.py 134 scripts/_e2e_rebuild_harness_134.py 300
"""
import os

from django.test import Client
from sql.models import Users

OUT = "/opt/archery/prod/static/e2e_rebuild_harness.html"
UNAME = "e2e_rebuild_user"

STUB = """<script>
  // ====== E2E 桩 (只验浏览器行为, 不打真接口) ======
  window.__E2E = { calls: [], alerts: [], startUrl: location.href, opens: [] };
  window.confirm = function () { return true; };
  // alert 改成收集文本 (不阻塞页面), 真实页面行为不变
  window.alert = function (m) { window.__E2E.alerts.push(String(m)); };
  // 探针: 记录 window.open 的真实返回值
  var __realOpen = window.open;
  window.open = function (url, target) {
    var w = __realOpen.apply(window, arguments);
    var rec = {url: String(url), returned: !!w, isNull: (w === null), type: typeof w};
    try { rec.winHref = w ? String(w.location.href) : null; } catch (e) { rec.winHref = 'read-fail:' + e; }
    window.__E2E.opens.push(rec);
    return w;
  };
  var __realFetch = window.fetch;
  window.fetch = function (url, opts) {
    var u = String(url);
    window.__E2E.calls.push(u);
    if (u.indexOf('/gh_ost/rebuild/list/') >= 0) {
      return Promise.resolve({
        ok: true,
        json: function () { return Promise.resolve({
          ok: true, instance_id: 1, instance_name: 'E2E 实例',
          tables: [{ db: 'e2e_db', table: 'e2e_tbl', data_free_mb: 4,
                     size_mb: 8, data_free_pct: 50 }]
        }); }
      });
    }
    if (u.indexOf('/gh_ost/rebuild/start/') >= 0) {
      return Promise.resolve({
        ok: true,
        json: function () { return Promise.resolve({
          ok: true, task_id: 987654, status: 'running',
          target_table: 'e2e_db.e2e_tbl'
        }); }
      });
    }
    return __realFetch.apply(this, arguments);
  };
</script>
"""

user = Users.objects.get(username=UNAME)
c = Client()
c.force_login(user)
# test client 默认 Host=testserver, 不在 ALLOWED_HOSTS 里 -> 400, 换成 127.0.0.1
resp = c.get("/gh_ost/rebuild/select/", HTTP_HOST="127.0.0.1")
html = resp.content.decode("utf-8")
print("### 渲染状态码: %s, 长度: %s" % (resp.status_code, len(html)))

marker = "  // ====== 状态 ======"
idx = html.find(marker)
assert idx > 0, "找不到页面内联脚本标记"
# 往前找该 marker 所属的 <script> 开标签
script_start = html.rfind("<script>", 0, idx)
assert script_start > 0, "找不到 <script> 开标签"
html2 = html[:script_start] + STUB + html[script_start:]

with open(OUT, "w", encoding="utf-8") as f:
    f.write(html2)
print("### 已写: %s (%d bytes)" % (OUT, len(html2)))
print("### 桩已注入位置: %d (原内联脚本 %d)" % (script_start, idx))
print("### 关键标记: window.open=%s, progressWin.location=%s, window.location.href=%s" % (
    "window.open('', '_blank')" in html2,
    "progressWin.location = url" in html2,
    "window.location.href = '/gh_ost/rebuild/progress/" in html2,
))
