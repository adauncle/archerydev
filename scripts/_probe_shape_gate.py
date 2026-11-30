"""验证 check_alter_shape 形态门对多列 ADD COLUMN 的判定 (只读, 不连库)。"""
import json

from sql.extensions.ddl_gh_ost.services.instant_add_column import (
    check_alter_shape,
)
from sql.extensions.ddl_gh_ost.services.table_risk import (
    classify_alter_operation,
)

CASES = {
    "S1-生产#5156-waybill_info(4列)": (
        "ALTER TABLE waybill_info\n"
        "    ADD down_type     int          NULL DEFAULT NULL COMMENT '下游类型',\n"
        "    ADD down_id       bigint       NULL DEFAULT NULL COMMENT '下游id',\n"
        "    ADD down_name     varchar(100) NULL DEFAULT NULL COMMENT '下游名称',\n"
        "    ADD union_waybill tinyint      NULL DEFAULT NULL COMMENT '是否联合承运运单'"
    ),
    "S2-生产#5156-waybill_pay(2列+decimal逗号)": (
        "ALTER TABLE waybill_pay\n"
        "    ADD down_money        decimal(15, 2) NULL DEFAULT NULL COMMENT '实际支付下游应付',\n"
        "    ADD down_money_status tinyint        NULL DEFAULT NULL COMMENT '下游应付状态'"
    ),
    "S3-单列+decimal(15,2)逗号在类型里": (
        "ALTER TABLE t_demo ADD down_money decimal(15, 2) NULL DEFAULT NULL COMMENT 'x'"
    ),
    "S4-单列+int无逗号(应通过)": (
        "ALTER TABLE t_demo ADD down_type int NULL DEFAULT NULL COMMENT 'x'"
    ),
    "S5-单列+AFTER(按规则应拦)": (
        "ALTER TABLE t_demo ADD down_type int NULL DEFAULT NULL COMMENT 'x' AFTER id"
    ),
    "S6-单列+COMMENT里含after词": (
        "ALTER TABLE t_demo ADD down_type int NULL DEFAULT NULL COMMENT 'after the change'"
    ),
    "S7-单列+COMMENT里含drop词": (
        "ALTER TABLE t_demo ADD down_type int NULL DEFAULT NULL COMMENT 'drop the old col'"
    ),
    "S8-单列+varchar(255)无逗号": (
        "ALTER TABLE t_demo ADD c1 varchar(255) NULL DEFAULT NULL COMMENT 'x'"
    ),
}

out = {}
for name, sql in CASES.items():
    ok, msg, ev = check_alter_shape(sql)
    risk, matched = classify_alter_operation(sql)
    out[name] = {
        "shape_passed": ok,
        "shape_msg": msg,
        "risk_level": risk,
        "matched": matched,
        "verdict": "可走 INSTANT 原生" if ok else "被拦 -> 降级 %s" % risk,
    }

print("###JSON###")
print(json.dumps(out, ensure_ascii=False, indent=1))
