"""数据库巡检 —— 模板过滤器。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md

详情页要按级别分组渲染 finding / advice, Django 模板没有"按 key 取字典值"的原生过滤器,
这里补一个 get_item。
"""

from django import template

register = template.Library()


@register.filter
def get_item(container, key):
    """按 key 取字典值; 取不到返回空串。

    模板里 {{ grouped|get_item:'high' }} 取分组列表,
    {{ level_labels|get_item:'high' }} 取级别中文名。
    """
    if container is None:
        return ""
    try:
        return container[key]
    except (KeyError, IndexError, TypeError):
        return ""
