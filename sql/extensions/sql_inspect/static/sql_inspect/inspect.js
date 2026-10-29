/*
 * 数据库巡检 —— 前端交互脚本。
 *
 * ## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
 * ## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §4.4
 * ## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md
 *
 * ## 复制 SQL 交互规格 (决策 C 下唯一的落地通道, 8 条逐条落地)
 * 1. 一键复制    —— AJAX 取原文 → navigator.clipboard.writeText, 带 document.execCommand 降级
 * 2. 复制反馈    —— 按钮变绿 + 「✓ 已复制」2 秒后还原, **不弹 alert**
 * 3. 可编辑      —— readonly textarea, 「✏️ 编辑」去掉 readonly; 编辑后能重新复制
 * 4. 保留上下文  —— 规则名 + 级别 + 受影响对象 都在复制按钮旁边
 * 5. 提工单指引  —— 固定文案「提工单请到『SQL 上线』→ 库表变更」
 * 6. 空 SQL 兜底 —— 禁用复制按钮, 提示「该条目无修复 SQL, 仅供参考」
 * 7. 多语句      —— 原样复制全部, 不擅自截断
 * 8. XSS         —— SQL 走 AJAX 取, 只用 textContent / value 赋值, **绝不塞 innerHTML**
 *
 * ⚠️ 本文件是 **JavaScript**, 不是 Python!
 *    (浏览器验收时发现: 文件头误用了 Python 的 """docstring""" 语法 →
 *     整份 JS 解析失败 → 前端所有交互静默失效, 而后端单测/E2E 全绿。
 *     教训: **静态资源文件必须在浏览器里真跑一遍**, 后端测试覆盖不到。)
 */

(function (global) {
  "use strict";

  var BASE = "/sql_inspect/";
  var POLL_INTERVAL = 5000;
  var POLL_MAX = 60; /* 5 分钟 */

  /* ------------------------------------------------------------------ */
  /* 复制                                                                */
  /* ------------------------------------------------------------------ */

  function fallbackCopy(text) {
    /* execCommand 降级: 内网老 Chrome / http 非 https 时 clipboard API 不可用
       ⚠️ 内网 Archery 走 http → 页面不是 secure context → navigator.clipboard
          **不存在**, 所以这条降级路径才是生产环境的实际路径, 必须可靠。 */
    var ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "readonly");
    /* 不用 opacity:0 —— 部分引擎会跳过"不可见"元素的选区, 导致 execCommand 返回 false。
       改成移到视口外但仍然渲染。 */
    ta.style.position = "fixed";
    ta.style.top = "0";
    ta.style.left = "-9999px";
    ta.style.fontSize = "12pt";
    ta.style.whiteSpace = "pre";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, ta.value.length);
    var ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (e) {
      ok = false;
    }
    document.body.removeChild(ta);
    return ok;
  }

  function flashCopied(btn) {
    var old = btn.getAttribute("data-old-text");
    if (!old) {
      old = btn.textContent;
      btn.setAttribute("data-old-text", old);
    }
    btn.classList.add("done");
    btn.textContent = "✓ 已复制";
    /* 状态标记常驻 (不随文字还原而清掉) —— 用来给"点到底有没有反应"留可断言的证据 */
    btn.setAttribute("data-copy-state", "done");
    global.setTimeout(function () {
      btn.classList.remove("done");
      btn.textContent = old;
    }, 2000);
  }

  function flashCopyFailed(btn, ta) {
    /* ⚠️ 两条路都失败时**绝不能静默** —— 用户点了没反应会以为功能坏了。
       给出可执行的兜底: 选中文本 + 提示手动 Ctrl+C。 */
    var old = btn.getAttribute("data-old-text");
    if (!old) {
      old = btn.textContent;
      btn.setAttribute("data-old-text", old);
    }
    btn.classList.add("failed");
    btn.textContent = "复制失败，请手动复制";
    btn.setAttribute("data-copy-state", "failed");
    if (ta) {
      ta.focus();
      ta.select();
      ta.setSelectionRange(0, ta.value.length);
    }
    global.setTimeout(function () {
      btn.classList.remove("failed");
      btn.textContent = old;
    }, 4000);
  }

  /* clipboard promise 挂起时的兜底超时 (ms)
     ⚠️ 浏览器验收时踩到: 内网走 http → 非 secure context → navigator.clipboard 可能
        存在但 writeText 的 promise **既不 resolve 也不 reject**, 结果两个分支都不进,
        用户点了按钮完全没反应。现在用超时强制走 execCommand 降级, 保证一定有反馈。 */
  var CLIPBOARD_TIMEOUT = 1500;

  function copyText(text, btn, ta) {
    if (!text || !text.trim()) {
      flashCopyFailed(btn, ta);
      return false;
    }

    var settled = false;
    /* 统一的"降级复制"出口: 只执行一次 */
    function viaExecCommand() {
      if (settled) { return; }
      settled = true;
      if (fallbackCopy(text)) {
        flashCopied(btn);
      } else {
        flashCopyFailed(btn, ta);
      }
    }

    if (global.navigator && global.navigator.clipboard && global.navigator.clipboard.writeText) {
      try {
        var p = global.navigator.clipboard.writeText(text);
        if (p && typeof p.then === "function") {
          p.then(
            function () {
              if (settled) { return; }
              settled = true;
              flashCopied(btn);
            },
            function () { viaExecCommand(); }
          );
          /* 兜底: promise 挂起时也能落到 execCommand, 保证用户点了一定有反馈 */
          global.setTimeout(viaExecCommand, CLIPBOARD_TIMEOUT);
          return true;
        }
      } catch (e) {
        /* writeText 同步抛异常 → 落到 execCommand */
      }
    }
    viaExecCommand();
    return true;
  }

  function sqlinsCopy(btn) {
    var card = btn.closest ? btn.closest(".sqlins-card") : null;
    var ta = card ? card.querySelector("textarea.sqlins-sql") : null;
    if (!ta) { return; }

    /* 已经取过 (或用户编辑过) → 直接复制当前内容 (规格 3 / 7) */
    if (ta.value && ta.value.trim()) {
      copyText(ta.value, btn, ta);
      return;
    }

    var url = btn.getAttribute("data-copy-url");
    if (!url) { return; }

    fetch(url, {credentials: "same-origin"})
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (!j || j.status !== 0) {
          global.alert((j && j.msg) || "取 SQL 失败");
          return;
        }
        var sql = (j.data && j.data.suggested_sql) || "";
        if (!sql.trim()) {
          btn.disabled = true;
          btn.textContent = "无修复 SQL";
          ta.value = "";
          return;
        }
        /* 只用 value 赋值, 不用 innerHTML (规格 8) */
        ta.value = sql;
        copyText(ta.value, btn, ta);
      })
      .catch(function () {
        global.alert("取 SQL 失败, 请检查网络或稍后重试");
      });
  }

  function sqlinsToggleEdit(btn) {
    var card = btn.closest ? btn.closest(".sqlins-card") : null;
    var ta = card ? card.querySelector("textarea.sqlins-sql") : null;
    if (!ta) { return; }
    if (ta.readOnly) {
      ta.readOnly = false;
      ta.classList.add("editable");
      btn.textContent = "✓ 完成编辑";
      ta.focus();
    } else {
      ta.readOnly = true;
      ta.classList.remove("editable");
      btn.textContent = "✏️ 编辑";
    }
  }

  /* ------------------------------------------------------------------ */
  /* 一键巡检                                                            */
  /* ------------------------------------------------------------------ */

  function sqlinsOpenStartModal() {
    var m = document.getElementById("sqlins-start-modal");
    if (m) { m.style.display = "flex"; }
  }

  function sqlinsCloseStartModal() {
    var m = document.getElementById("sqlins-start-modal");
    if (m) { m.style.display = "none"; }
    var msg = document.getElementById("sqlins-m-msg");
    if (msg) { msg.textContent = ""; }
  }

  function sqlinsStartInspect() {
    var inst = document.getElementById("sqlins-m-instance");
    var db = document.getElementById("sqlins-m-db");
    var msg = document.getElementById("sqlins-m-msg");
    var btn = document.getElementById("sqlins-m-submit");
    if (!inst || !inst.value) {
      if (msg) { msg.textContent = "请选择实例"; }
      return;
    }
    if (btn) { btn.disabled = true; btn.textContent = "提交中..."; }

    var body = new URLSearchParams();
    body.append("instance_id", inst.value);
    body.append("db_name", db ? db.value : "");

    fetch(BASE + "api/start/", {
      method: "POST",
      credentials: "same-origin",
      headers: {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                "X-CSRFToken": sqlinsCsrf()},
      body: body.toString()
    })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (btn) { btn.disabled = false; btn.textContent = "开始巡检"; }
        if (!j || j.status !== 0) {
          if (msg) { msg.textContent = (j && j.msg) || "提交失败"; }
          return;
        }
        global.location.href = BASE + "task_list/";
      })
      .catch(function () {
        if (btn) { btn.disabled = false; btn.textContent = "开始巡检"; }
        if (msg) { msg.textContent = "提交失败, 请稍后重试"; }
      });
  }

  function sqlinsCsrf() {
    var m = document.cookie.match(/csrftoken=([^;]+)/);
    if (m) { return m[1]; }
    var el = document.querySelector("[name=csrfmiddlewaretoken]");
    return el ? el.value : "";
  }

  /* ------------------------------------------------------------------ */
  /* 任务操作                                                            */
  /* ------------------------------------------------------------------ */

  function sqlinsRerun(taskId) {
    if (!global.confirm("确认重新发起一次巡检?")) { return; }
    fetch(BASE + "api/rerun/" + taskId + "/", {
      method: "POST",
      credentials: "same-origin",
      headers: {"X-CSRFToken": sqlinsCsrf()}
    })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (!j || j.status !== 0) {
          global.alert((j && j.msg) || "重新巡检失败");
          return;
        }
        global.location.href = BASE + "task_list/";
      })
      .catch(function () { global.alert("重新巡检失败"); });
  }

  function sqlinsCancel(taskId) {
    if (!global.confirm("确认取消该巡检任务?")) { return; }
    fetch(BASE + "api/cancel/" + taskId + "/", {
      method: "POST",
      credentials: "same-origin",
      headers: {"X-CSRFToken": sqlinsCsrf()}
    })
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (!j || j.status !== 0) {
          global.alert((j && j.msg) || "取消失败");
          return;
        }
        global.location.reload();
      })
      .catch(function () { global.alert("取消失败"); });
  }

  /* ------------------------------------------------------------------ */
  /* 列表页状态轮询 (只刷状态列, 不整页 reload)                         */
  /* ------------------------------------------------------------------ */

  function sqlinsBindList() {
    var badges = document.querySelectorAll("[data-task-status]");
    if (!badges.length) { return; }
    var pending = [];
    badges.forEach(function (b) {
      var st = b.getAttribute("data-task-status");
      var cls = b.className || "";
      if (cls.indexOf("queued") >= 0 || cls.indexOf("running") >= 0) {
        pending.push(b.getAttribute("data-task-status"));
      }
    });
    if (!pending.length) { return; }

    var rounds = 0;
    var timer = global.setInterval(function () {
      rounds += 1;
      if (rounds > POLL_MAX) {
        global.clearInterval(timer);
        return;
      }
      pending.forEach(function (taskId) {
        fetch(BASE + "api/task_status/" + taskId + "/", {credentials: "same-origin"})
          .then(function (r) { return r.json(); })
          .then(function (j) {
            if (!j || j.status !== 0) { return; }
            var badge = document.querySelector('[data-task-status="' + taskId + '"]');
            if (!badge) { return; }
            var st = j.data.status;
            badge.className = "sqlins-badge " + st;
            badge.textContent = j.data.status_display;
            if (st !== "queued" && st !== "running") {
              pending = pending.filter(function (x) { return x !== taskId; });
              /* 状态变了 → 整页刷新拿最新统计 (只变一次, 不是轮询循环) */
              global.setTimeout(function () { global.location.reload(); }, 800);
            }
          })
          .catch(function () {});
      });
    }, POLL_INTERVAL);
  }

  function sqlinsBindDetail() {
    /* 详情页的复制/编辑按钮用 inline onclick, 这里无需额外绑定 */
  }

  global.sqlinsCopy = sqlinsCopy;
  global.sqlinsToggleEdit = sqlinsToggleEdit;
  global.sqlinsOpenStartModal = sqlinsOpenStartModal;
  global.sqlinsCloseStartModal = sqlinsCloseStartModal;
  global.sqlinsStartInspect = sqlinsStartInspect;
  global.sqlinsRerun = sqlinsRerun;
  global.sqlinsCancel = sqlinsCancel;
  global.sqlinsBindList = sqlinsBindList;
  global.sqlinsBindDetail = sqlinsBindDetail;
}(window));
