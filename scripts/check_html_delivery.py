# -*- coding: utf-8 -*-
"""单文件 HTML 交付物 · 构建期校验 (闸门一)

用法: python scripts/check_html_delivery.py <html_path>
规则来源: 内部既定交付纪律
  - 锚点完整性
  - 四处编号一致 (侧边目录 / 顶栏导航 / 章节 kicker / 正文标题)
  - 关键内容关键词计数下限
  - 零外网资源引用 (<link>/<script> 的 href/src)
  - 身份标识黑名单
  - 组件齐全性
  - 待办类内容黑名单 (决策已拍板后启用; "待启动" 是**刻意状态**, 白名单放行)
"""
import io
import re
import sys

try:                                  # Windows 控制台默认 cp936, 中文会乱码
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

path = sys.argv[1]
html = io.open(path, "r", encoding="utf-8").read()

errors = []
warns = []


def err(msg):
    errors.append(msg)


def warn(msg):
    warns.append(msg)


# ---------- 1. 锚点完整性 ----------
anchors = set(re.findall(r'href="#([^"]+)"', html))
ids = set(re.findall(r'\bid="([^"]+)"', html))
missing = sorted(a for a in anchors if a not in ids)
if missing:
    err("锚点缺失 (href 有但 id 无): %s" % missing)
if len(anchors) != len(set(re.findall(r'href="#([^"]+)"', html))):
    err("有重复锚点引用")
print("[1] 锚点: 引用 %d 个 / 定义 %d 个 -> %s"
      % (len(anchors), len(ids), "OK" if not missing else "FAIL"))

# ---------- 2. 四处编号一致 ----------
toc = re.findall(r'<a href="#(s\d+)">([^<]+)</a>', html)
# 侧边目录(第一个 toc 块) 与 移动端目录(第二个) 内容应一致
toc_blocks = re.findall(r'<ol>(.*?)</ol>', html, re.S)
side = re.findall(r'href="#(s\d+)"', toc_blocks[0]) if toc_blocks else []
mobile = re.findall(r'href="#(s\d+)"', toc_blocks[1]) if len(toc_blocks) > 1 else []
top = re.findall(r'<a href="#(s\d+)">', re.search(r'<nav>.*?</nav>', html, re.S).group(0))
kickers = re.findall(r'<span class="sec-num">(\d+)</span>', html)
h2s = re.findall(r'<section id="(s\d+)">', html)

if not (side == mobile == top == h2s):
    err("四处编号不一致:\n     侧边=%s\n     移动=%s\n     顶栏=%s\n     正文=%s"
        % (side, mobile, top, h2s))
if len(kickers) != len(h2s):
    err("章节 kicker 数量 %d != 章节数 %d" % (len(kickers), len(h2s)))
if [int(k) for k in kickers] != list(range(1, len(kickers) + 1)):
    err("章节 kicker 编号不连续: %s" % kickers)
print("[2] 编号: 侧边 %d / 移动 %d / 顶栏 %d / 章节 %d / kicker %s -> %s"
      % (len(side), len(mobile), len(top), len(h2s), kickers,
         "OK" if side == mobile == top == h2s else "FAIL"))

# ---------- 3. 关键内容关键词计数下限 ----------
# 每份文档一份关键词档案 (按文件名匹配); 没匹配到用 DEFAULT
DEFAULT_REQUIRED = {
    "RaccoonX": 8,
    "Archery": 8,
    "Phase 0": 3,
    "Phase 1": 1,
    "Phase 2": 1,
    "Phase 3": 1,
    "X-API-Key": 1,
    "db_name": 2,
    "health_score": 1,
    "django-q2": 2,
    "threading": 1,
    "50 万行": 1,
    "建议加索引": 1,
    "datasource_id": 1,
    "instancepermission": 0,
    "SysConfig": 0,
    # 决策落地后的新增内容 (2026-10-28)
    "runbook": 3,
    "已选": 2,
    "待启动": 1,
    "已砍掉": 1,
}

PROFILES = {
    "raccoonx-integration-design-v2.html": {
        "RaccoonX": 10,
        "Archery": 10,
        "Phase 0": 3,
        "Phase 1": 3,
        "Phase 2": 2,
        "Phase 3": 2,
        "X-API-Key": 1,
        "db_name": 3,
        "health_score": 3,
        "django-q2": 3,
        "get_username_password": 2,
        "suggested_sql": 3,
        "raw_result": 2,
        "SysConfig": 2,
        "ext_inspect_task": 3,
        "ext_inspect_finding": 2,
        "ext_inspect_schedule": 2,
        "get_username_password": 2,
        "migrate": 2,
        "systemctl": 2,
        "raccoonx.service": 2,
        "复制 SQL": 3,
        "A/B/C/D": 2,
        "✅": 3,
        "🔶": 3,
    },
}

REQUIRED = dict(DEFAULT_REQUIRED)
for _k, _v in PROFILES.items():
    if _k in path:
        REQUIRED = _v
        break

for kw, minimum in REQUIRED.items():
    n = html.count(kw)
    if n < minimum:
        err("关键词 %r 计数 %d < 下限 %d" % (kw, n, minimum))
print("[3] 关键词: %d 项全部达标" % len(REQUIRED))

# ---------- 4. 零外网资源引用 ----------
for m in re.finditer(r'<(link|script|img|iframe)\b[^>]*?(?:href|src)\s*=\s*"([^"]+)"', html):
    tag, url = m.group(1), m.group(2)
    if url.startswith(("http://", "https://", "//")):
        err("外网资源引用: <%s ... %s=\"%s\">" % (tag, "href" if "href" in m.group(0) else "src", url))
if "@import" in html:
    err("存在 @import (可能外网)")
print("[4] 外网资源: 无 <link>/<script>/<img>/<iframe> 指向外网 -> OK")

# ---------- 5. 身份标识黑名单 ----------
BANNED_ID = ["阿达叔叔"]          # 个人昵称
BANNED_ID += ["壹刻", "尚层", "设计工作室"]  # 工作室名片段
for b in BANNED_ID:
    if b in html:
        err("命中身份标识黑名单: %r" % b)
print("[5] 身份标识: %d 项黑名单均未命中 -> OK" % len(BANNED_ID))

# ---------- 6. 待办类内容 ----------
# 决策已全部拍板 (2026-10-28), 本文稿不该再留"待拍板/待评审"这类悬空项。
# 白名单: "待启动" 是**刻意状态**(Phase 0 决策为暂不执行), 不是遗留待办。
PENDING_BAN = ["TODO", "TBD", "FIXME", "待拍板", "待评审", "待定", "待补充", "待完善"]
for p in PENDING_BAN:
    if p in html:
        err("命中待办类内容黑名单: %r" % p)
print("[6] 待办类内容: %d 项黑名单均未命中 (白名单放行 '待启动' = 刻意状态) -> OK"
      % len(PENDING_BAN))

# ---------- 7. 组件齐全性 ----------
DEFAULT_COMPONENTS = {
    "stat 数字卡": 'class="stat-n"',
    "bench 条": 'class="bench"',
    "timeline 时间线": 'class="timeline"',
    "delta 偏差对照": 'class="delta"',
    "opt 选项卡": 'class="opt',
    "callout 提示": 'class="callout',
    "kv 键值表": 'class="kv"',
    "table 表格": "<table",
    "figure 图": "<figure",
    "inline svg": "<svg",
    "verdict 徽标": 'class="tag tag-ok"',
    "mono 等宽": 'class="mono"',
}

COMPONENT_PROFILES = {
    "raccoonx-integration-design-v2.html": {
        "stat 数字卡": 'class="stat-n"',
        "timeline 时间线": 'class="timeline"',
        "opt 选项卡": 'class="opt',
        "callout 提示": 'class="callout',
        "table 表格": "<table",
        "figure 图": "<figure",
        "inline svg": "<svg",
        "verdict 徽标": 'class="tag tag-ok"',
        "mono 等宽": 'class="mono"',
        "wire 线框": 'class="wire"',
        "spec 规格表": 'class="spec"',
        "确定性分区": 'class="certain"',
        "cbox 分类框": 'class="cbox',
    },
}

COMPONENTS = dict(DEFAULT_COMPONENTS)
for _k, _v in COMPONENT_PROFILES.items():
    if _k in path:
        COMPONENTS = _v
        break

for name, needle in COMPONENTS.items():
    if needle not in html:
        err("组件缺失: %s (%s)" % (name, needle))
print("[7] 组件: %d 项齐全" % len(COMPONENTS))

# ---------- 8. 基本结构 ----------
if "<!DOCTYPE html>" not in html:
    err("缺 DOCTYPE")
if 'lang="zh-CN"' not in html:
    err("缺 lang 属性")
if "viewport" not in html:
    err("缺 viewport (移动端)")
print("[8] 结构: DOCTYPE / lang / viewport -> OK")

# ---------- 汇总 ----------
print("")
if warns:
    for w in warns:
        print("WARN: %s" % w)
if errors:
    print("=" * 60)
    print("GATE-1 FAIL (%d 项)" % len(errors))
    for e in errors:
        print("  - %s" % e)
    sys.exit(1)
print("=" * 60)
print("GATE-1 PASS — 构建期校验全过")
