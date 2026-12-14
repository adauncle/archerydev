# -*- coding: utf-8 -*-
"""134 dev: H 组 —— Doris 列的完整类型怎么拿 (SHOW COLUMNS vs information_schema)"""
import pymysql

from sql.models import Instance

_d = Instance.objects.get(id=13)
_u, _p = _d.get_username_password()
conn = pymysql.connect(host=_d.host, port=_d.port, user=_u, password=_p,
                       database="ods", connect_timeout=5, autocommit=True, charset="utf8mb4")
cur = conn.cursor()
TB = "tmp_h_probe"

cur.execute("DROP TABLE IF EXISTS `%s`" % TB)
cur.execute(
    """CREATE TABLE `%s` (
        `id` INT NOT NULL,
        `c_tiny` TINYINT NULL DEFAULT 0 COMMENT "小整型",
        `c_dec` DECIMAL(16,2) NULL COMMENT "金额",
        `c_var` VARCHAR(100) NULL COMMENT "文本",
        `c_dt` DATETIME NULL COMMENT "时间",
        `c_none` INT NULL COMMENT "无默认"
    ) ENGINE=OLAP DUPLICATE KEY(`id`)
    DISTRIBUTED BY HASH(`id`) BUCKETS 1 PROPERTIES ("replication_num" = "1")""" % TB)
print("=== SHOW COLUMNS FROM ===")
cur.execute("SHOW COLUMNS FROM `%s`" % TB)
for r in cur.fetchall():
    print("   ", r)

print("=== information_schema.COLUMNS 可用字段 ===")
cur.execute(
    "SELECT COLUMN_NAME, DATA_TYPE, COLUMN_TYPE, COLUMN_DEFAULT, IS_NULLABLE, COLUMN_COMMENT "
    "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA='ods' AND TABLE_NAME=%s "
    "ORDER BY ORDINAL_POSITION", (TB,))
for r in cur.fetchall():
    print("   ", r)

print("=== 清理 ===")
try:
    cur.execute("DROP TABLE IF EXISTS `%s`" % TB)
    print("   dropped")
except Exception as exc:
    print("   ", str(exc)[:120])
conn.close()
print("=== DONE ===")
