# -*- coding: UTF-8 -*-
"""134 dev 真跑用：在目标 MySQL 上制造「长事务」+「锁等待」。

跑法（后台常驻，指定秒后自动清理）：
    cd /opt/archery/prod && venv/bin/python manage.py shell < /tmp/_dd_hold.py

制造四种现场：
  C1 Query  型长事务 —— BEGIN + UPDATE + SELECT SLEEP(600)
       连接 command='Query'，事务持续秒数在涨
       ★ 旧口径 (COMMAND='Sleep' AND p.time>3) 抓不到它，新口径能抓到 —— 这是修复的核心证明
  C2 Sleep  型长事务 —— BEGIN + UPDATE 后连接空闲
       旧口径也能抓到，新口径同样能抓到（证明新口径是旧口径的超集，不是换了口径）
  A  持锁方 —— BEGIN + UPDATE id=1 后挂着，持有行锁
  B  等待方 —— BEGIN + UPDATE id=1，被 A 阻塞 → 产生真实的 data_lock_waits

阻塞类语句（SLEEP / 等待锁）必须放线程里，否则主线程会被卡住。
退出前自动清理：ROLLBACK 全部连接 + DROP SCHEMA ddtest。
"""
import io
import logging
import threading
import time

logging.disable(logging.CRITICAL)

import MySQLdb

from sql.models import Instance

HOLD_SECONDS = 1500
SCHEMA = "ddtest"

LOG = io.open("/tmp/_dd_hold.log", "w", encoding="utf-8")


def log(s):
    msg = "[%s] %s" % (time.strftime("%H:%M:%S"), s)
    LOG.write(msg + "\n")
    LOG.flush()
    print(msg)


inst = Instance.objects.get(id=1)
user, pwd = inst.get_username_password()
host, port = inst.host, inst.port
log("target = %s:%s user=%s" % (host, port, user))


def conn():
    return MySQLdb.connect(
        host=host, port=port, user=user, passwd=pwd, charset="utf8mb4"
    )


conns = []
lock = threading.Lock()


def track(c):
    with lock:
        conns.append(c)
    return c


def run_bg(fn, *args):
    t = threading.Thread(target=fn, args=args, daemon=True)
    t.start()
    return t


def c1_worker(c):
    """Query 型长事务：在服务端 SLEEP，连接 command='Query'"""
    try:
        cur = c.cursor()
        cur.execute("SELECT SLEEP(%d)" % (HOLD_SECONDS + 300))
        cur.fetchall()
    except Exception as e:
        log("C1 worker end: %r" % (e,))


def b_worker(c):
    """等待方：UPDATE 会被 A 持有的行锁阻塞"""
    try:
        cur = c.cursor()
        # 默认 innodb_lock_wait_timeout=50s，等待很快就超时断开了
        # 这里调大，让锁等待能持续到浏览器验收结束
        cur.execute("SET SESSION innodb_lock_wait_timeout = %d" % (HOLD_SECONDS + 300))
        cur.execute("BEGIN")
        log("B (lock waiter) about to block on row lock...")
        cur.execute("UPDATE %s.t1 SET v = v + 1 WHERE id = 1" % SCHEMA)
        log("B (lock waiter) update finished (lock was released)")
    except Exception as e:
        log("B worker end: %r" % (e,))


try:
    # ---------- 建现场 ----------
    c = conn()
    cur = c.cursor()
    cur.execute("DROP DATABASE IF EXISTS %s" % SCHEMA)
    cur.execute("CREATE DATABASE %s DEFAULT CHARSET utf8mb4" % SCHEMA)
    cur.execute(
        "CREATE TABLE %s.t1 (id INT PRIMARY KEY, v INT, note VARCHAR(64)) "
        "ENGINE=InnoDB" % SCHEMA
    )
    cur.execute("INSERT INTO %s.t1 (id, v, note) VALUES (1,100,'a'),(2,200,'b'),"
                "(3,300,'c'),(4,400,'d')" % SCHEMA)
    c.commit()
    cur.close()
    c.close()
    log("schema %s + table %s.t1 ready" % (SCHEMA, SCHEMA))

    # ---------- C1: Query 型长事务（旧口径抓不到的那批）----------
    # 注意：这里绝对不能 commit —— commit 了事务就结束，就不再是「长事务」了
    c1 = track(conn())
    cur = c1.cursor()
    cur.execute("BEGIN")
    cur.execute("UPDATE %s.t1 SET v = v WHERE id = 3" % SCHEMA)
    cur.close()
    run_bg(c1_worker, c1)
    log("C1 (Query long trx) started, trx still open")

    # ---------- C2: Sleep 型长事务 ----------
    c2 = track(conn())
    cur = c2.cursor()
    cur.execute("BEGIN")
    cur.execute("UPDATE %s.t1 SET v = v WHERE id = 4" % SCHEMA)
    cur.close()
    log("C2 (Sleep long trx) started, trx still open")

    # ---------- A: 持锁方 ----------
    ca = track(conn())
    cur = ca.cursor()
    cur.execute("BEGIN")
    cur.execute("UPDATE %s.t1 SET v = v + 1 WHERE id = 1" % SCHEMA)
    cur.close()
    log("A (lock holder) started, holds row lock on id=1")

    # ---------- B: 等待方（线程里阻塞）----------
    cb = track(conn())
    run_bg(b_worker, cb)
    time.sleep(3)

    io.open("/tmp/_dd_ready", "w").write("ready")
    log("READY")

    # ---------- 挂着直到超时 ----------
    time.sleep(HOLD_SECONDS)

except Exception as e:
    log("ERROR: %r" % (e,))
    import traceback

    log(traceback.format_exc())
finally:
    # 先回滚（把 A 的锁放掉，B 的等待才会解除）
    for cn in list(conns):
        try:
            cn.rollback()
            cn.close()
        except Exception:
            pass
    try:
        c = conn()
        cur = c.cursor()
        cur.execute("DROP DATABASE IF EXISTS %s" % SCHEMA)
        c.commit()
        cur.close()
        c.close()
        log("schema %s dropped" % SCHEMA)
    except Exception as e:
        log("cleanup error: %r" % (e,))
    try:
        import os

        if os.path.exists("/tmp/_dd_ready"):
            os.remove("/tmp/_dd_ready")
    except Exception:
        pass
    log("done")
    LOG.close()
