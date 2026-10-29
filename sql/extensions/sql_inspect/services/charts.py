"""趋势图表构建 (pyecharts)。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 2 @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md
##
## 为什么用 pyecharts (决策 6):
##   项目已有依赖 `pyecharts==2.0.4`, `common/dashboard.py` 已在用
##   `Line(...).render_embed()` 的嵌入 HTML 模式 → 沿用, 不引入新库。
##
## ⚠️ 离线可用性
##   pyecharts 默认从公网 CDN 拉 echarts.js。内网环境会白屏。
##   `common/dashboard.py` 的做法是 `CurrentConfig.ONLINE_HOST = "/static/echarts/"`,
##   而 `common/static/echarts/echarts.min.js` (780KB) 就在仓库里 → 离线可渲染。
##   本模块沿用同一路径, 并在 settings.py 里全局设一次 (避免依赖加载顺序)。
"""

import logging

from pyecharts import options as opts
from pyecharts.charts import Bar, Line
from pyecharts.globals import CurrentConfig

from .trend import METRIC_FIELDS

logger = logging.getLogger("default")

# 与 common/dashboard.py 保持一致 —— 走本地 static, 不走公网 CDN
CurrentConfig.ONLINE_HOST = "/static/echarts/"

# 指标分组 → 图表标题
GROUP_TITLES = {
    "连接": "连接水位",
    "性能": "性能指标",
    "内存": "内存水位",
    "空间": "空间使用",
    "锁": "锁等待",
}

# 每组画哪些指标 (顺序 = 图例顺序)
GROUP_KEYS = {}
for _m in METRIC_FIELDS:
    GROUP_KEYS.setdefault(_m["group"], []).append(_m["key"])


def _fmt_bytes(value):
    """字节数 → 人类可读。"""
    if value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(num) < 1024 or unit == "TB":
            return round(num, 2)
        num /= 1024
    return round(num, 2)


def _series(points, key, transform=None):
    """从趋势点里取一列, 缺值补 None (pyecharts 用 None 表示断点)。"""
    out = []
    for point in points:
        value = point.get(key)
        if value is not None and transform is not None:
            value = transform(value)
        out.append(value)
    return out


def build_score_chart(score_points):
    """健康分趋势 (Line)。"""
    if not score_points:
        return ""
    x = [p["t"] for p in score_points]
    y = [p.get("score") for p in score_points]
    chart = Line(init_opts=opts.InitOpts(width="100%", height="340px", bg_color="white"))
    chart.set_global_opts(
        title_opts=opts.TitleOpts(title="健康分趋势"),
        legend_opts=opts.LegendOpts(selected_mode="single"),
        tooltip_opts=opts.TooltipOpts(trigger="axis"),
        xaxis_opts=opts.AxisOpts(axislabel_opts=opts.LabelOpts(rotate=30)),
        yaxis_opts=opts.AxisOpts(name="健康分", min_=0, max_=100),
    )
    chart.add_xaxis(x)
    chart.add_yaxis(
        "健康分", y, is_smooth=True,
        markpoint_opts=opts.MarkPointOpts(data=[opts.MarkPointItem(type_="average")]),
        label_opts=opts.LabelOpts(is_show=False),
    )
    return chart.render_embed()


def build_risk_chart(score_points):
    """各级风险数趋势 (堆叠 Bar)。"""
    if not score_points:
        return ""
    x = [p["t"] for p in score_points]
    chart = Bar(init_opts=opts.InitOpts(width="100%", height="340px", bg_color="white"))
    chart.set_global_opts(
        title_opts=opts.TitleOpts(title="风险条目趋势"),
        tooltip_opts=opts.TooltipOpts(trigger="axis"),
        legend_opts=opts.LegendOpts(),
        xaxis_opts=opts.AxisOpts(axislabel_opts=opts.LabelOpts(rotate=30)),
        yaxis_opts=opts.AxisOpts(name="条目数", min_=0),
    )
    chart.add_xaxis(x)
    for level, label in (("high", "高风险"), ("medium", "中风险"),
                         ("low", "低风险"), ("info", "提示")):
        chart.add_yaxis(
            label, [p.get(level) or 0 for p in score_points],
            stack="risk", category_gap="60%",
        )
    return chart.render_embed()


def build_metric_chart(group, metric_points, coverage):
    """某个指标分组的折线图。

    Args:
        group: 分组名 (连接 / 性能 / 内存 / 空间 / 锁)
        metric_points: 趋势点
        coverage: {key: 非空点数} —— 没有数据的指标不进图例
    """
    keys = [k for k in GROUP_KEYS.get(group, []) if coverage.get(k)]
    if not keys or not metric_points:
        return ""

    x = [p["t"] for p in metric_points]
    title = GROUP_TITLES.get(group, group)
    chart = Line(init_opts=opts.InitOpts(width="100%", height="320px", bg_color="white"))
    chart.set_global_opts(
        title_opts=opts.TitleOpts(title=title),
        legend_opts=opts.LegendOpts(selected_mode="multiple"),
        tooltip_opts=opts.TooltipOpts(trigger="axis"),
        xaxis_opts=opts.AxisOpts(axislabel_opts=opts.LabelOpts(rotate=30)),
        yaxis_opts=opts.AxisOpts(name="", min_=0),
    )
    chart.add_xaxis(x)

    labels = {m["key"]: m["label"] for m in METRIC_FIELDS}
    for key in keys:
        transform = _fmt_bytes if key.endswith("_bytes") or key == "buffer_pool_size" else None
        series = _series(metric_points, key, transform)
        unit = next((m["unit"] for m in METRIC_FIELDS if m["key"] == key), "")
        name = labels.get(key, key)
        if unit and unit != "B":
            name = "%s(%s)" % (name, unit)
        elif unit == "B":
            name = "%s(B→GB)" % name
        chart.add_yaxis(
            name, series, is_smooth=True,
            label_opts=opts.LabelOpts(is_show=False),
        )
    return chart.render_embed()


def build_overview_charts(overview):
    """一次性构建全部图表。

    Args:
        overview: services/trend.py::get_instance_overview 的返回

    Returns:
        dict: {"score": html, "risk": html, "groups": {group: html}}
    """
    score_points = overview.get("score_points") or []
    metric_points = overview.get("metric_points") or []
    coverage = overview.get("coverage") or {}

    groups = {}
    for group in GROUP_KEYS:
        html = build_metric_chart(group, metric_points, coverage)
        if html:
            groups[group] = html

    return {
        "score": build_score_chart(score_points),
        "risk": build_risk_chart(score_points),
        "groups": groups,
    }
