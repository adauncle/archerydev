# -*- coding: utf-8 -*-
"""134 dev: 造一张带碎片的测试表 (给碎片回收真跑用) + 检查 gh-ost 前提 (binlog)。

用法: python scripts/_probe_run.py 134 scripts/_e2e_rebuild_setup_134.py 400
"""
from sql.models import Instance

TBL = "e2e_rebuild_t1"
DB = "archery"

inst = Instance.objects.filter(id=1).first()
user, pwd = inst.get_username_password()
import pymysql  # noqa: E402

conn = pymysql.connect(
    host=inst.host, port=inst.port, user=user, password=pwd,
    database=DB, connect_timeout=5, autocommit=True, charset="utf8mb4",
)
try:
    cur = conn.cursor()
    for v in ("log_bin", "binlog_format", "binlog_row_image", "server_id"):
        cur.execute("SHOW VARIABLES LIKE %s", (v,))
        row = cur.fetchone()
        print("### %s = %s" % (v, row[1] if row else "?"))

    cur.execute("DROP TABLE IF EXISTS `%s`" % TBL)
    cur.execute(
        "CREATE TABLE `%s` ("
        "`id` bigint NOT NULL,"
        "`val` varchar(64) NOT NULL DEFAULT '' COMMENT '测试值',"
        "`filler` varchar(255) NOT NULL DEFAULT '',"
        "PRIMARY KEY (`id`)"
        ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='碎片回收 E2E 测试表'" % TBL)
    print("### 建表 OK: %s.%s" % (DB, TBL))

    cur.execute(
        "INSERT INTO `%s` (id, val, filler) "
        "SELECT n, CONCAT('v', n), REPEAT('x', 200) FROM ("
        "  SELECT a.N + b.N*10 + c.N*100 + d.N*1000 + 1 AS n FROM "
        "  (SELECT 0 AS N UNION SELECT 1 UNION SELECT 2 UNION SELECT 3 UNION SELECT 4 UNION SELECT 5 UNION SELECT 6 UNION SELECT 7 UNION SELECT 8 UNION SELECT 9) a, "
        "  (SELECT 0 AS N UNION SELECT 1 UNION SELECT 2 UNION SELECT 3 UNION SELECT 4 UNION SELECT 5 UNION SELECT 6 UNION SELECT 7 UNION SELECT 8 UNION SELECT 9) b, "
        "  (SELECT 0 AS N UNION SELECT 1 UNION SELECT 2 UNION SELECT 3 UNION SELECT 4 UNION SELECT 5 UNION SELECT 6 UNION SELECT 7 UNION SELECT 8 UNION SELECT 9) c, "
        "  (SELECT 0 AS N UNION SELECT 1 UNION SELECT 2 UNION SELECT 3 UNION SELECT 4 UNION SELECT 5 UNION SELECT 6 UNION SELECT 7 UNION SELECT 8 UNION SELECT 9) d"
        ") seq LIMIT 3000" % TBL)
    print("### 插入行数: %s" % cur.rowcount)
    cur.execute("DELETE FROM `%s` WHERE id %% 5 <> 0" % TBL)
    print("### 删除行数: %s" % cur.rowcount)
    cur.execute("SELECT COUNT(*) FROM `%s`" % TBL)
    print("### 剩余行数: %s" % cur.fetchone()[0])
    cur.execute(
        "SELECT TABLE_NAME, DATA_LENGTH, INDEX_LENGTH, DATA_FREE "
        "FROM information_schema.TABLES WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s",
        (DB, TBL))
    row = cur.fetchone()
    if row:
        total = (int(row[1]) + int(row[2])) or 1
        pct = round(int(row[3]) * 100.0 / total, 1)
        print("### 表空间: data=%s idx=%s data_free=%s 碎片率=%s%%" % (
            row[1], row[2], row[3], pct))
    cur.execute("SHOW CREATE TABLE `%s`" % TBL)
    print("### DDL: %s" % cur.fetchone()[1])
finally:
    conn.close()
