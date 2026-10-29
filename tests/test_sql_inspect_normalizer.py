"""RaccoonX 巡检 Phase 1 · issue 归一化单测。

## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md §4
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md
##           §「Phase 1 路线修订（路 2）」§D

覆盖:
1. ★ col2 级别归一 (中英文混用 → 四档)
2. ★ col1..col5 + fix_sql → finding 字段映射 (实测真值, 不是 v2 原假设)
3. category 自归类 (RaccoonX 不给)
4. 受影响对象提取
5. 敏感字段脱敏
6. 同一 category+title 多条 finding 不冲突 (不加唯一约束的回归, DBA-bug 51 教训)
"""
import pytest

from sql.extensions.sql_inspect.services import issue_normalizer as nz


# ===========================================================================
# 1) 级别归一
# ===========================================================================

@pytest.mark.parametrize("raw,expect", [
    # 中文档位 (规则类)
    ("高风险", "high"), ("中风险", "medium"), ("低风险", "low"), ("建议", "info"),
    ("高", "high"), ("中", "medium"), ("低", "low"),
    # 英文档位 (基线类)
    ("HIGH", "high"), ("MEDIUM", "medium"), ("LOW", "low"), ("INFO", "info"),
    # 小写也要认 (实测上游大小写不统一)
    ("high", "high"), ("medium", "medium"), ("low", "low"), ("info", "info"),
    # 带前后缀
    ("高风险 (High)", "high"), ("  MEDIUM  ", "medium"),
    # 认不出来的 → 保守当 low
    ("未知", "low"), ("", "low"), (None, "low"),
])
def test_normalize_level(raw, expect):
    assert nz.normalize_level(raw) == expect


def test_level_map_has_four_levels():
    """四档: high / medium / low / info"""
    assert set(nz.LEVEL_ORDER) == {"high", "medium", "low", "info"}
    assert set(nz.LEVEL_MAP.values()) == {"high", "medium", "low", "info"}


# ===========================================================================
# 2) 字段映射 (实测真值)
# ===========================================================================

REAL_ITEM = {
    "col1": "缺失索引",
    "col2": "高风险",
    "col3": "表 raccoonx_probe.big_scan 的 create_time 字段缺少索引, 全表扫描 1500000 行",
    "col4": "为 create_time 建立索引",
    "col5": "DBA",
    "fix_sql": "CREATE INDEX idx_big_scan_create_time ON big_scan (create_time);",
}


def test_normalize_issue_maps_real_fields():
    out = nz.normalize_issue(REAL_ITEM)
    assert out["title"] == "缺失索引"          # col1
    assert out["level"] == "high"               # col2
    assert "big_scan" in out["description"]     # col3
    assert out["suggested_sql"].startswith("CREATE INDEX")   # fix_sql
    assert out["extra"]["col4"] == "为 create_time 建立索引"
    assert out["extra"]["col5"] == "DBA"
    assert out["category"] == "index"           # 自归类
    # 受影响对象: 描述里 "raccoonx_probe.big_scan" 是连续的两段式 → 取两段
    assert out["affected_object"] == "raccoonx_probe.big_scan"


def test_normalize_issue_non_dict_returns_empty():
    assert nz.normalize_issue("not a dict") == {}
    assert nz.normalize_issue(None) == {}


def test_normalize_issue_missing_fields_does_not_crash():
    out = nz.normalize_issue({})
    assert out["title"] == ""
    assert out["level"] == "low"
    assert out["category"] == "other"


# ===========================================================================
# 3) category 自归类
# ===========================================================================

@pytest.mark.parametrize("title,expect", [
    ("缺失索引", "index"),
    ("冗余索引检查", "redundant_index"),
    ("字符集不统一", "charset"),
    ("锁等待分析", "lock"),
    ("长事务检测", "transaction"),
    ("慢查询 TOP", "slow_query"),
    ("表空间使用率", "table_space"),
    ("关键参数基线", "baseline"),
    ("权限检查", "permission"),
    ("完全看不出来的问题", "other"),
])
def test_classify_category(title, expect):
    assert nz.classify_category(title) == expect


def test_category_uses_description_too():
    assert nz.classify_category("某项检查", "该表缺少索引") == "index"


# ===========================================================================
# 4) 受影响对象提取
# ===========================================================================

def test_extract_affected_object_three_parts():
    assert nz.extract_affected_object(
        "表 raccoonx_probe.big_scan.create_time 缺少索引") == \
        "raccoonx_probe.big_scan.create_time"


def test_extract_affected_object_two_parts():
    assert nz.extract_affected_object("archery_prod.query_log 有问题") == \
        "archery_prod.query_log"


def test_extract_affected_object_not_found():
    assert nz.extract_affected_object("没有任何对象名") == ""
    assert nz.extract_affected_object("") == ""


# ===========================================================================
# 5) 敏感字段脱敏
# ===========================================================================

def test_sanitize_removes_sensitive_keys():
    raw = {"col1": "x", "password": "p", "api_key": "k", "nested": {"token": "t"}}
    out = nz.sanitize(raw)
    assert "password" not in out
    assert "api_key" not in out
    assert "token" not in out["nested"]
    assert out["col1"] == "x"


def test_normalize_issue_sanitizes_raw():
    out = nz.normalize_issue({"col1": "x", "password": "secret"})
    assert "password" not in out["extra"]["raw"]


# ===========================================================================
# 6) 统计 + 同名多条不冲突 (DBA-bug 51 回归)
# ===========================================================================

def test_count_by_level():
    findings = [
        {"level": "high"}, {"level": "high"}, {"level": "medium"},
        {"level": "low"}, {"level": "info"}, {"level": "bogus"},
    ]
    counts = nz.count_by_level(findings)
    assert counts == {"high": 2, "medium": 1, "low": 1, "info": 1}


def test_same_title_multiple_findings_do_not_conflict(db):
    """同一 category + title 多条 finding 是合法场景 → 明细表不能加唯一约束。"""
    from sql.extensions.sql_inspect.models import InspectFinding, InspectTask
    from sql.models import Instance
    from sql.models import Users

    inst = Instance.objects.create(
        instance_name="si_same_title", type="master", db_type="mysql",
        host="127.0.0.1", port=3306, user="u", password="p",
    )
    su = Users.objects.create_superuser(
        username="si_same_title_admin", password="pwd", email="si@test.local",
    )
    task = InspectTask.objects.create(
        instance=inst, db_name="d", status="success", created_by=su,
    )
    # 两条 title/category 完全一样 → 若有唯一约束, 第二条会 IntegrityError
    for _ in range(2):
        InspectFinding.objects.create(
            task=task, level="high", category="index", title="缺失索引",
            description="同一张表同一字段被两条 SQL 命中",
        )
    assert task.findings.count() == 2, "同名 finding 必须能同时存在"
