"""健康分口径 —— Archery 侧自算。

## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §「Phase 1 路线修订（路 2）」§D
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md §8

## 为什么不用 RaccoonX 的 health_score
Phase 0 实测: 报告里 `health_score=100` / `high=1` / `mid=1` / `low=3`,
但同一份巡检的真实 issue 是 5 条且含 2 条 HIGH → **上游计数与健康分都不可信**。
→ Archery 侧自己归一化计数, 自己算分。

## 口径 (2026-10-29 定版)
    penalty = high * 8 + medium * 3 + low * 1 + info * 0
    score   = max(0, 100 - penalty)

解读:
  - 0 个问题            → 100 分
  - 1 个高风险         → 92 分
  - 5 高 + 5 中 + 10 低 → 100 - (40 + 15 + 10) = 35 分
  - info 不扣分 (纯提示)

口径变更必须写 changelog, 不许静默改 —— 看板的历史趋势依赖口径稳定。
"""

## 高风险扣分
PENALTY_HIGH = 8
## 中风险扣分
PENALTY_MEDIUM = 3
## 低风险扣分
PENALTY_LOW = 1
## 提示扣分 (info 不扣分)
PENALTY_INFO = 0
## 满分
MAX_SCORE = 100


def compute_health_score(high=0, medium=0, low=0, info=0):
    """按定版口径算健康分。

    Returns:
        int —— 0 ~ 100
    """
    penalty = (
        (high or 0) * PENALTY_HIGH
        + (medium or 0) * PENALTY_MEDIUM
        + (low or 0) * PENALTY_LOW
        + (info or 0) * PENALTY_INFO
    )
    return max(0, MAX_SCORE - penalty)
