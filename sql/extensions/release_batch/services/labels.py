# -*- coding: utf-8 -*-
"""上线批次的「工单标识」显示规则：名称优先，编号兜底。

## CUSTOM-MODIFIED: 2026-12-29 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-29_release-batch-workflow-label.md

## 为什么单独一个模块

工单在界面上的标识有**四个地方**要用：

1. 批次看板的成员表格；
2. 批次列表页的「下一个该执行」；
3. 工单详情页「上线批次」区块的「上一个 / 下一个 / 下一个该执行」；
4. 操作提示消息与卡点话术（里面点名了哪张单）。

规则必须**只有一份** —— 各写一遍的话，漏改一处又是一处"这个页面没换名字"的症状。

## 三条硬约束（设计见 changelog §2）

1. **格式统一为「名称（wf#编号）」** —— 名称在前、编号在后。
   编号**必须保留**：同一批次里可能有同名工单（现场就有两张都叫「测试2」的），
   只给名称 ⇒ DBA 分不清是哪一张。
2. **名称过长要截断**（:data:`NAME_MAX_LEN`）—— 工单名是自由文本，表格列宽有限。
3. **无权查看的成员不能露名称** —— 只给 ``wf#编号``。
   判定复用平台既有的 ``sql.utils.sql_review.can_view``，与看板的跨组打码同一口径。

## 为什么 ``can_view_workflow`` 放在这里

它原本在 ``board.py``，但 ``board.py`` 会 import ``gate.py`` ——
让 ``gate.py``（卡点话术也要按权限打码）反向 import ``board.py`` 会成环。
⇒ 下沉到本模块，``board.py`` 再原样 re-export，
``board_service.can_view_workflow(...)`` 的既有调用点一行都不用改。
"""

__all__ = [
    "NAME_MAX_LEN",
    "truncate_name",
    "workflow_label",
    "workflow_label_seq",
    "can_view_workflow",
]

#: 工单名称在界面上的最大显示长度（超出截断并加省略号）
NAME_MAX_LEN = 30


def truncate_name(name):
    """工单名称截断（超长加省略号）。

    :param name: 原始名称
    :return: 截断后的名称；空名称返回空串
    """
    text = (name or "").strip()
    if len(text) <= NAME_MAX_LEN:
        return text
    return text[:NAME_MAX_LEN] + "…"


def workflow_label(workflow_id, name="", masked=False):
    """工单在界面上的标识。

    :param workflow_id: 工单 id
    :param name: 工单名称（可为空）
    :param masked: 该用户**无权查看**这个工单 ⇒ 只给编号，不露名称
    :return: ``名称（wf#编号）``；无权查看或名称为空时返回 ``wf#编号``
    """
    id_text = "wf#%s" % workflow_id
    if masked:
        return id_text
    short_name = truncate_name(name)
    if not short_name:
        return id_text
    return "%s（%s）" % (short_name, id_text)


def workflow_label_seq(workflow_id, name="", seq=None, masked=False):
    """带顺序号的工单标识（卡点话术里点名前置成员时用）。

    - 有权查看：``名称（wf#编号，顺序 N）``
    - 无权查看 / 没有名称：``wf#编号（顺序 N）``（与改动前的说法逐字一致）
    """
    if masked:
        return "wf#%s（顺序 %s）" % (workflow_id, seq)
    short_name = truncate_name(name)
    if not short_name:
        return "wf#%s（顺序 %s）" % (workflow_id, seq)
    return "%s（wf#%s，顺序 %s）" % (short_name, workflow_id, seq)


def can_view_workflow(user, workflow_id):
    """该用户能不能查看某个工单（用于跨组成员的打码判定）。

    复用平台既有的 ``sql.utils.sql_review.can_view``：
    超管全量；有审核 / 组粒度执行权限的看本组；其他人只看自己提交的。

    ## CUSTOM-MODIFIED: 2026-12-29 从 board.py 移到这里 @ mavis
    ## 关联: docs/changelogs/2026-12-29_release-batch-workflow-label.md §3.1
    （``gate.py`` 也要用它打码，而 ``board.py`` import ``gate.py`` ⇒ 不能反向依赖）
    """
    if not workflow_id:
        return False
    try:
        from sql.utils.sql_review import can_view

        return bool(can_view(user, workflow_id))
    except Exception:
        return False
