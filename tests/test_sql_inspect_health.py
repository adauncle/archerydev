"""RaccoonX 巡检 Phase 1 · 健康分口径单测。

## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md §8
## 口径: penalty = high×8 + medium×3 + low×1 + info×0 ; score = max(0, 100-penalty)
"""
from sql.extensions.sql_inspect.services.health_score import compute_health_score


def test_zero_issues_is_100():
    assert compute_health_score(0, 0, 0, 0) == 100


def test_one_high_is_92():
    assert compute_health_score(1, 0, 0, 0) == 92


def test_weights():
    assert compute_health_score(0, 1, 0, 0) == 97   # medium 扣 3
    assert compute_health_score(0, 0, 1, 0) == 99   # low 扣 1
    assert compute_health_score(0, 0, 0, 1) == 100  # info 不扣分


def test_mixed_case_from_design_doc():
    """设计稿解读: 5 高 + 5 中 + 10 低 → 100 - (40+15+10) = 35"""
    assert compute_health_score(5, 5, 10, 0) == 35


def test_penalty_truncated_at_zero():
    assert compute_health_score(100, 100, 100, 0) == 0


def test_none_values_treated_as_zero():
    assert compute_health_score(None, None, None, None) == 100
