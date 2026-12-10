# -*- coding: utf-8 -*-
"""本地快速自检: _doris_unsupported_part 判定逻辑 (不依赖 Django)"""
import re
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

_DORIS_UNSUPPORTED_ALTER_HEADS = ("MODIFY", "CHANGE", "DROP", "ALTER")
_DORIS_UNSUPPORTED_INDEX_HEADS = (
    "INDEX", "KEY", "PRIMARY", "UNIQUE",
    "CONSTRAINT", "FOREIGN", "CHECK", "FULLTEXT", "SPATIAL",
)


def _doris_unsupported_part(part):
    toks = part.split()
    if not toks:
        return ""
    first = toks[0]
    if first.startswith("`"):
        return ""
    head = first.upper()
    if head == "ADD":
        if len(toks) >= 2:
            kw = toks[1].upper().strip("`")
            if kw in _DORIS_UNSUPPORTED_INDEX_HEADS:
                return "ADD %s" % kw
        return ""
    if head in _DORIS_UNSUPPORTED_ALTER_HEADS:
        if len(toks) < 2:
            return ""
        second = toks[1].upper().strip("`")
        if head == "DROP" and second in _DORIS_UNSUPPORTED_INDEX_HEADS:
            return head
        if second == "COLUMN" or len(toks) >= 3:
            return head
    return ""


CASES = [
    ("`withdrawable_amount` DECIMAL(16,2) NOT NULL DEFAULT 0.00 COMMENT '可提现金额'", ""),
    ("MODIFY COLUMN `settle_status` tinyint NOT NULL DEFAULT 0 COMMENT '结算状态'", "MODIFY"),
    ("ADD COLUMN `settle_rule` tinyint NULL DEFAULT 0 COMMENT '结算规则'", ""),
    ("ADD COLUMN commission_type INT NOT NULL DEFAULT 0 COMMENT '结算类型'", ""),
    ("ADD INDEX idx_settle_config_create (`settle_config_id`, `create_time`)", "ADD INDEX"),
    ("ADD UNIQUE KEY uk_x (a)", "ADD UNIQUE"),
    ("ADD CONSTRAINT fk_x FOREIGN KEY (a) REFERENCES b (c)", "ADD CONSTRAINT"),
    ("ADD PRIMARY KEY (id)", "ADD PRIMARY"),
    ("DROP COLUMN c1", "DROP"),
    ("DROP INDEX idx_x", "DROP"),
    ("CHANGE COLUMN `a` `b` INT NULL", "CHANGE"),
    ("ALTER COLUMN `b` SET DEFAULT 1", "ALTER"),
    # 防误伤
    ("`drop` INT NULL", ""),
    ("`modify` INT NOT NULL DEFAULT 0", ""),
    ("`change` VARCHAR(10) NULL", ""),
    ("`key` INT NULL", ""),
    ("`index` INT NULL", ""),
    ("drop int", ""),
]

bad = 0
for part, expect in CASES:
    got = _doris_unsupported_part(part)
    flag = "OK " if got == expect else "FAIL"
    if got != expect:
        bad += 1
    print("%s expect=%-14r got=%-14r  %s" % (flag, expect, got, part[:60]))
print("----")
print("FAIL count = %d" % bad)
sys.exit(1 if bad else 0)
