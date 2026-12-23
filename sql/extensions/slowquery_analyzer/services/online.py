# -*- coding: utf-8 -*-
"""慢查分析 —— L3 在线分析层（取执行计划 + 解读 + 改写建议）。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §3.6 / §3.7.4 / §3.7.5 / §3.7.6
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase2-l3-online-explain.md

## 安全红线（**不可放宽**）

1. **绝不带** ``online-dsn`` / ``test-dsn`` / ``allow-online-as-test`` ——
   soar 的 online-dsn 模式会把线上库的数据表 COPY 到测试库并在那里执行 SQL。
2. **只走只读通道** ``engine.query()`` —— 绝不调用 ``engine.execute()``（那会逐条执行并 commit）。
3. **送进 EXPLAIN 的文本必须是被分类器审计过的那一份**（剥离注释后的 SQL）。
4. **写语句先经 dml2select 转成只读 SELECT**，再对转出来的 SELECT 做 EXPLAIN ——
   原语句**从未被执行**。

## 三层超时

* ① 优化器 hint ``/*+ MAX_EXECUTION_TIME(30000) */``（**仅 MySQL 8.0+**）
* ② ``engine.query(..., max_execution_time=30000)`` → ``set session max_execution_time``
* ③ 分片 900s（**随 Phase 3 的 django-q 交付**，本阶段同步执行不分片）

## soar explain-digest 的输入形态（2026-12-22 在 134 dev 实测）

| 输入 | 输出 |
|---|---|
| **MySQL CLI 竖线表格**（``+---+``） | ✅ 信息最全（带 ``scalability`` 可扩展性评级） |
| MySQL CLI 纵向（``\\G``） | ✅ 但缺 ``scalability`` 列 |
| Markdown 表格 | ❌ **空输出** |

⇒ 本模块自己把 EXPLAIN 的行渲染成竖线表格喂给 soar，**不依赖 mysql 命令行客户端**。
"""

import logging
import re
import subprocess
import time

from . import classifier, explain_rewriter, index_advisor, rewrite_guard

logger = logging.getLogger("default")

#: EXPLAIN 的 session 超时（毫秒）
DEFAULT_TIMEOUT_MS = 30000

#: soar 子进程超时（秒）
SOAR_TIMEOUT_SEC = 30

#: 单条 rewrite 规则的超时（秒）—— 比静态分析短，rewrite 只是一次字符串变换
REWRITE_TIMEOUT_SEC = 15

#: 改写规则白名单（**全部不需要连库**；``star2columns`` 要列名 ⇒ 不纳入）
DEFAULT_REWRITE_RULES = ("or2in", "having", "orderbynull", "distinctstar")

#: 写语句转只读的规则
DML2SELECT_RULE = "dml2select"

#: soar 明确不可用的参数（单元测试对此写死断言）
FORBIDDEN_ARGS = ("online-dsn", "test-dsn", "allow-online-as-test", "blacklist")

#: soar 输出里的**环境噪声行**（形态收得很窄，见 :func:`strip_soar_noise`）
NOISE_LINE_RE = re.compile(
    r"^(?:logs\.BeeLogger\.SetLogger:\s*)?"
    r"(?:open|read|write|stat|create)\s+\S+\s*:\s*"
    r"(?:permission denied|no such file or directory)$",
    re.I,
)


# ---------------------------------------------------------------- 纯函数

def render_box_table(columns, rows):
    """把 EXPLAIN 的行渲染成 **MySQL CLI 竖线表格**（soar explain-digest 认这个格式）。

    :param columns: 列名列表
    :param rows: 行列表（每行是元组/列表）
    :return: 竖线表格文本
    """
    cols = list(columns or [])
    body = []
    for row in rows or []:
        body.append(["" if c is None else str(c) for c in row])
    widths = [len(c) for c in cols]
    for row in body:
        for i, cell in enumerate(row):
            if i < len(widths):
                widths[i] = max(widths[i], len(cell))
    sep = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    lines = [sep]
    lines.append("| " + " | ".join(c.ljust(widths[i]) for i, c in enumerate(cols)) + " |")
    lines.append(sep)
    for row in body:
        cells = []
        for i, cell in enumerate(row):
            cells.append(cell.ljust(widths[i]) if i < len(widths) else cell)
        lines.append("| " + " | ".join(cells) + " |")
    lines.append(sep)
    return "\n".join(lines)


def normalize_plan_for_digest(columns, rows):
    """给 soar 的输入做一次归一化：EXPLAIN 里 **id 为空**的行补上**行号**。

    踩坑（2026-12-22 端到端真跑抓出）：UNION 查询的 EXPLAIN 里有一行
    ``select_type = 'UNION RESULT'``，它的 **id 是空的** ⇒ soar 的 ``explain-digest``
    **整张表都解析不出来** —— ``rc=0``、``stdout`` **0 字节**（**不报错，只是没输出**），
    极易被当成"soar 坏了"。

    实测三种输入（134 dev）：

    | 输入 | soar 输出 |
    |---|---|
    | 原样（id 空） | ❌ 0 字节 |
    | **id 补行号** | ✅ 1115 字节（含 UNION RESULT 行的 ``Using temporary`` 告警） |
    | 去掉 id 空行 | ⚠️ 865 字节（**丢了** UNION RESULT 行 ⇒ 丢了该行的告警） |

    ⇒ 选"补行号"：信息不丢。
    ★ **报告里展示的仍是原始行**（我们自己渲染原始行，不做这个归一化）⇒ 不掩盖 MySQL 的真实输出。

    :param columns: EXPLAIN 的列名
    :param rows: EXPLAIN 的行
    :return: 归一化后的行（**新列表**，不改原数据）
    """
    cols = list(columns or [])
    idx = None
    for i, name in enumerate(cols):
        if str(name).strip().lower() == "id":
            idx = i
            break
    if idx is None:
        return [list(r) for r in (rows or [])]

    out = []
    for ordinal, row in enumerate(rows or [], start=1):
        new_row = list(row)
        if idx < len(new_row):
            value = new_row[idx]
            if value is None or str(value).strip() == "":
                new_row[idx] = ordinal
        out.append(new_row)
    return out


#: SQL 字符串字面量（归一化时先摘出来保护，避免字面量里的内容被当成格式差异抹掉）
_LITERAL_RE = re.compile(r"'(?:[^'\\]|\\.|'')*'|\"(?:[^\"\\]|\\.|\"\")*\"")


def normalize_sql(text):
    """归一化 SQL（用于判断「soar 有没有真的改写」）。

    ★ 必须忽略**纯格式差异**，否则 soar 原样回显也会被当成「真的改写了」
    （实测：``SELECT id,user_id`` vs soar 的 ``select id, user_id``，
    以及 ``status`` vs soar 的 ```status``` —— 都是同一条 SQL）。

    归一化掉的东西：反引号、逗号两侧空白、连续空白、关键字大小写、结尾分号。

    ★ **字符串字面量整个摘出来保护** —— 字面量里的空格、大小写、引号都是
    **语义的一部分**（``WHERE name = 'a b'`` 与 ``'a  b'`` 不是同一条 SQL）
    ⇒ 折叠空白、反引号、小写都不能碰它。

    判定方向是保守的：归一化后相同 ⇒ 判为「没有改写」⇒ 不产出建议。
    """
    s = (text or "").strip().rstrip(";").strip()

    # ① 先把字面量摘出来保护
    literals = []

    def _protect(match):
        literals.append(match.group(0))
        return "\x00lit%d\x00" % (len(literals) - 1)

    s = _LITERAL_RE.sub(_protect, s)

    # ② 归一化纯格式差异
    s = s.replace("`", "")          # 标识符反引号
    s = re.sub(r"\s+", " ", s)      # 连续空白
    s = re.sub(r"\s*,\s*", ",", s)  # 逗号两侧空白
    s = s.strip().lower()

    # ③ 字面量**原样**放回去（大小写也不能动）
    for i, literal in enumerate(literals):
        s = s.replace("\x00lit%d\x00" % i, literal)
    return s


def _uniq(items):
    """去重且保序（噪声行会重复出现，留痕时只记一份）"""
    seen = set()
    out = []
    for item in items or []:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def strip_soar_noise(text):
    """剔除 soar 输出里的**环境噪声行**。

    踩坑（2026-12-23 端到端真跑抓出）：soar 启动时要打开自己的日志文件，
    而应用用户（134 dev 上 gunicorn 跑在 ``archery`` 用户）对
    ``/opt/archery/bin/`` 没有写权限 ⇒ soar 打不开自己的日志文件，
    于是往 **stdout** 写一行 ``open ...: permission denied``、
    往 **stderr** 写一行 ``logs.BeeLogger.SetLogger: open ...: permission denied``。

    ★ 这行噪声混在 stdout 里会被当成分析结果，三处都受害：

    * ``explain_digest``  —— 解读文本前多一行 ⇒ 报告正文出现环境报错；
    * ``run_rewrite_rules`` —— 「soar 有没有真的改写」的比较被噪声带偏
      ⇒ 原样返回的规则被误判成「改写了」⇒ **产出假改写建议**；
    * ``dml2select`` —— 转出来的 SELECT 前缀着噪声 ⇒ **坏 SQL 被送进 EXPLAIN**。

    ⇒ 所有 soar 子进程的输出**统一**在这里过一道（调用点是 :func:`_run`）。

    匹配规则**刻意收得很窄**：整行必须形如
    ``open <路径>: permission denied`` / ``read <路径>: no such file or directory``，
    前面允许带 ``logs.BeeLogger.SetLogger: `` 前缀。
    SQL 正文里出现 ``open`` / ``write`` 这类词**不会被误伤**
    （判据要求整行以 ``permission denied`` 之类结尾）。

    :param text: soar 的原始输出
    :return: ``(干净文本, 噪声行列表)``
    """
    if not text:
        return "", []
    kept = []
    noise = []
    for line in text.splitlines():
        if NOISE_LINE_RE.match(line.strip()):
            noise.append(line.strip())
        else:
            kept.append(line)
    return "\n".join(kept).strip(), noise


def build_rewrite_cmd(soar_path, rule, sql):
    """构造 soar rewrite 命令行（**逐条规则单独调用**）。

    踩坑（设计稿 §3.7.5 实测）：``-rewrite-rules`` **一次传多条规则时会返回 ``<nil>``**
    ⇒ 必须一条一个进程。
    """
    return [soar_path, "-report-type=rewrite", "-rewrite-rules=%s" % rule, "-query=%s" % sql]


def build_digest_cmd(soar_path):
    """构造 soar explain-digest 命令行（输入走 **stdin**）"""
    return [soar_path, "-report-type=explain-digest"]


def build_rewrite_suggestion(rule, rewritten_sql):
    """把一条 rewrite 结果归一化成 Suggestion（与 L1/L2 同一结构）。

    ★ soar 的 rewrite 输出**不带规则码**，所以只能作为**独立**建议产出，
    硬塞进已有建议就是造假。
    """
    return {
        "rule_code": "REWRITE.%s" % rule,
        "source": "soar_online",
        "evidence_level": "inferred",
        "severity": "P2",
        "title": "soar 改写建议（%s 规则）" % rule,
        "detail": "soar 的 `%s` 规则把这条 SQL 改写成下面的形式。"
                  "**改写后的 SQL 只是建议，未被执行**，请人工评估后再用。" % rule,
        "case": "",
        "evidence": {"rewrite_rule": rule},
        "rewrite_sql": rewritten_sql,
        "rewrite_source": "soar_rewrite",
    }


# ---------------------------------------------------------------- 执行

def get_soar_path():
    """取 soar 可执行文件路径（sys_config.soar）"""
    try:
        from common.config import SysConfig

        return SysConfig().get("soar")
    except Exception:  # pragma: no cover - 配置层异常
        return ""


def _run(cmd, stdin_text=None, timeout=SOAR_TIMEOUT_SEC):
    """跑一个 soar 子进程，返回 ``(returncode, stdout, stderr, 噪声行列表)``

    ★ stdout / stderr **在这里统一**过一遍 :func:`strip_soar_noise`
    —— 这是本模块与 soar 噪声的**唯一接触点**（soar 打不开自己的日志文件时
    会往 stdout 写一行报错，混在结果里会被当成分析内容）。
    """
    for bad in FORBIDDEN_ARGS:
        assert bad not in cmd, "soar 命令参数里出现了危险参数 %s" % bad
    try:
        proc = subprocess.run(
            cmd,
            input=stdin_text,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return -1, "", "超时（>%ds）" % timeout, []
    except Exception as exc:  # pragma: no cover - 兜底
        return -1, "", "%s: %s" % (type(exc).__name__, exc), []
    out, noise_out = strip_soar_noise(proc.stdout or "")
    err, noise_err = strip_soar_noise(proc.stderr or "")
    return proc.returncode, out, err, noise_out + noise_err


def dml2select(sql, soar_path=None):
    """写语句 → 等价只读 SELECT。

    :return: ``(select_sql, message, 噪声行列表)`` —— 转换失败时 select_sql 为空串
    """
    path = soar_path or get_soar_path()
    if not path:
        return "", "未配置 soar 可执行文件路径（sys_config.soar）", []
    cmd = build_rewrite_cmd(path, DML2SELECT_RULE, sql)
    rc, out, err, noise = _run(cmd, timeout=REWRITE_TIMEOUT_SEC)
    text = (out or "").strip()
    if not text or text == "<nil>":
        return "", "soar 无法把该写语句转成只读 SELECT（%s）" % (
            (err or "").strip()[:120] or "输出为空"
        ), noise
    # ★ 噪声必须已经剔干净 —— 否则转出来的 SELECT 是坏的，会被送进 EXPLAIN
    return text, "", noise


def run_rewrite_rules(sql, rules=DEFAULT_REWRITE_RULES, soar_path=None):
    """逐条跑 rewrite 规则，收集**真正改写了**的结果。

    :return: ``(suggestions, elapsed_ms, 噪声行列表)``
    """
    path = soar_path or get_soar_path()
    suggestions = []
    noise_all = []
    if not path or not sql:
        return suggestions, 0, noise_all
    t0 = time.time()
    original = normalize_sql(sql)
    for rule in rules:
        cmd = build_rewrite_cmd(path, rule, sql)
        rc, out, err, noise = _run(cmd, timeout=REWRITE_TIMEOUT_SEC)
        noise_all.extend(noise)
        text = (out or "").strip()
        if rc != 0 or not text or text == "<nil>":
            continue
        if normalize_sql(text) == original:
            continue  # 这条规则对这条 SQL 没有改写
        suggestions.append(build_rewrite_suggestion(rule, text))
    return suggestions, int((time.time() - t0) * 1000), _uniq(noise_all)


def explain_digest(box_text, soar_path=None):
    """把 EXPLAIN 的竖线表格交给 soar 解读。

    :return: ``(digest_text, message, 噪声行列表)``
    """
    path = soar_path or get_soar_path()
    if not path:
        return "", "未配置 soar 可执行文件路径（sys_config.soar）", []
    cmd = build_digest_cmd(path)
    rc, out, err, noise = _run(cmd, stdin_text=box_text, timeout=SOAR_TIMEOUT_SEC)
    text = (out or "").strip()
    if rc != 0 or not text:
        return "", "soar 解读执行计划失败（%s）" % ((err or "").strip()[:120] or "输出为空"), noise
    return text, "", noise


def _server_version(engine, db_name):
    """取 MySQL 版本（**必须在带默认库的连接上取**）。

    ★ 踩坑（2026-12-22 端到端真跑抓出）：``MysqlEngine.server_version`` 属性内部是
    ``self.get_connection()`` —— 建的是一条**不带默认库**的连接，而且**缓存在
    ``self.conn``** 里；同一个 engine 随后再 ``query(db_name="appdb")`` 时，
    ``get_connection`` 会**直接返回那条没有默认库的连接**
    ⇒ MySQL 报 ``1046 No database selected``。

    ⇒ 正解：**先用 ``db_name`` 建好连接**再读版本 ⇒ 版本探测复用这条"带库的"连接，
    不会污染后面的查询，也不需要多开一条连接。
    """
    if not db_name:
        return None
    try:
        engine.get_connection(db_name=db_name)
        return engine.server_version
    except Exception:  # pragma: no cover - 版本探测失败不该挡住分析
        return None


def fetch_explain(engine, db_name, explain_sql, timeout_ms=DEFAULT_TIMEOUT_MS):
    """走**只读通道**取 EXPLAIN 结果。

    :return: ``(columns, rows, error)``
    """
    try:
        rs = engine.query(
            db_name=db_name,
            sql=explain_sql,
            close_conn=True,
            max_execution_time=int(timeout_ms),
        )
    except Exception as exc:  # pragma: no cover - 兜底
        return [], [], "%s: %s" % (type(exc).__name__, exc)
    error = getattr(rs, "error", "") or ""
    if error:
        return [], [], error
    return list(getattr(rs, "column_list", []) or []), [list(r) for r in (getattr(rs, "rows", []) or [])], ""


# ---------------------------------------------------------------- 编排

def run_online(
    instance,
    db_name,
    sql,
    classification,
    timeout_ms=DEFAULT_TIMEOUT_MS,
    soar_path=None,
    rewrite_rules=DEFAULT_REWRITE_RULES,
    do_rewrite=True,
):
    """跑一次 L3 在线分析。

    :param instance: ``sql.models.Instance``
    :param db_name: 目标库
    :param sql: 原始 sample（**不是 fingerprint** —— fingerprint 的 ``?`` 占位符会让 soar 解析失败）
    :param classification: :func:`classifier.classify` 的返回值
    :return: dict::

        {
            "status": "ok" | "degraded" | "not_applicable",
            "scope": "full" | "dml_to_select" | "static_only",
            "explain": {...} | None,
            "suggestions": [...],
            "message": "",
            "elapsed_ms": n,
        }
    """
    t0 = time.time()
    result = {
        "status": "not_applicable",
        "scope": "static_only",
        "explain": None,
        "suggestions": [],
        "message": "",
        "elapsed_ms": 0,
    }
    #: soar 的环境噪声行（去重、保序）—— 落库留痕，不进报告正文
    noise_all = []

    category = (classification or {}).get("category")
    stripped = (classification or {}).get("stripped_sql") or ""
    if category == classifier.REJECT:
        result["message"] = classification.get("reason") or "语句未通过安全检查"
        result["elapsed_ms"] = int((time.time() - t0) * 1000)
        return result
    if category not in (classifier.SELECT, classifier.WRITE, classifier.META):
        result["message"] = "该语句类型（%s）不参与在线分析" % category
        result["elapsed_ms"] = int((time.time() - t0) * 1000)
        return result

    path = soar_path or get_soar_path()

    # ---- 写语句：先转只读
    dml_converted = False
    source_sql = stripped
    if category == classifier.WRITE:
        converted, msg, noise = dml2select(sql or stripped, soar_path=path)
        noise_all.extend(noise)
        if not converted:
            result["message"] = msg or "写语句无法转成只读 SELECT，本次只做静态分析"
            result["elapsed_ms"] = int((time.time() - t0) * 1000)
            return result
        source_sql = converted
        dml_converted = True

    # ---- meta 语句：只读直查，不加 EXPLAIN 前缀（EXPLAIN SHOW 不是合法语法）
    if category == classifier.META:
        return _run_meta(instance, db_name, source_sql, result, t0)

    # ---- EXPLAIN 改写（白名单 + 双重校验）
    explain_sql, reason = explain_rewriter.build_explain_sql(source_sql)
    if not explain_sql:
        result["message"] = reason or "改写器拒绝该语句"
        result["elapsed_ms"] = int((time.time() - t0) * 1000)
        return result

    # ---- 第一层超时：优化器 hint（仅 MySQL 8.0+）
    try:
        from sql.engines import get_engine

        engine = get_engine(instance=instance)
    except Exception as exc:  # pragma: no cover - 兜底
        result["status"] = "degraded"
        result["message"] = "取数据库引擎失败：%s" % exc
        result["elapsed_ms"] = int((time.time() - t0) * 1000)
        return result

    server_version = _server_version(engine, db_name)
    hinted = explain_rewriter.insert_timeout_hint(
        explain_sql, timeout_ms, server_version=server_version
    )

    columns, rows, error = fetch_explain(engine, db_name, hinted, timeout_ms=timeout_ms)
    if error:
        result["status"] = "degraded"
        result["message"] = "在线分析失败，已降级为静态分析：%s" % error
        result["elapsed_ms"] = int((time.time() - t0) * 1000)
        return result

    box = render_box_table(columns, normalize_plan_for_digest(columns, rows))
    digest, digest_msg, noise = explain_digest(box, soar_path=path)
    noise_all.extend(noise)

    result["status"] = "ok"
    result["scope"] = "dml_to_select" if dml_converted else "full"
    result["explain"] = {
        "columns": columns,
        "rows": rows,
        "explain_sql": hinted,
        "source_sql": source_sql,
        "dml_to_select": dml_converted,
        "digest": digest,
        "digest_message": digest_msg,
        "degrade_reason": "",
        "soar_noise": _uniq(noise_all),
    }

    if do_rewrite:
        suggestions, _, noise = run_rewrite_rules(sql or stripped, rules=rewrite_rules, soar_path=path)
        noise_all.extend(noise)
        # ★ 改写产物守卫（2026-12-23）：soar 的产物可能「改坏了」——
        #   实测 `having` 规则的产物在 MySQL 上直接报 1054（跑不了），
        #   `distinctstar` 规则的产物把 DISTINCT 删了（语义变了）。
        #   ⇒ 过两道守卫（语义守卫 + EXPLAIN 试跑），不合格就**降级为文字建议**
        #     （清空 rewrite_sql，但保留规则含义 + 写明原因），不是丢弃。
        #
        #   EXPLAIN 试跑**只对 SELECT 做**，两个前提：
        #     ① 原 SQL 的 EXPLAIN 成功 —— 否则说明是库/表本身的问题，判不了改写；
        #     ② 语句类别是 SELECT —— 写语句不做试跑
        #        （`EXPLAIN INSERT` 在某些场景会占用自增号号段，且写语句的改写
        #          由语义守卫兜底）。
        can_explain = bool(result.get("explain")) and category == classifier.SELECT
        suggestions = [
            rewrite_guard.guard_rewrite(
                s,
                original_sql=sql or stripped,
                engine=engine,
                db_name=db_name,
                do_explain=can_explain,
                timeout_ms=timeout_ms,
            )
            for s in suggestions
        ]
        result["suggestions"] = suggestions
        result["explain"]["soar_noise"] = _uniq(noise_all)

    # ★ 索引顾问（2026-12-23）：全表扫描 + 无候选索引 ⇒ 给具体的 ADD INDEX DDL。
    #   **只读元数据**（SHOW INDEX / SHOW COLUMNS），不执行任何 DDL，
    #   也不使用 soar 的连库模式（红线）⇒ 见 services/index_advisor.py 的模块说明。
    if result.get("explain") and not result["explain"].get("meta"):
        try:
            idx_suggestions = index_advisor.advise(
                engine=engine,
                db_name=db_name,
                sql=result["explain"].get("source_sql") or source_sql,
                explain_columns=result["explain"].get("columns"),
                explain_rows=result["explain"].get("rows"),
            )
        except Exception as exc:  # pragma: no cover - 索引顾问不该挡住分析
            logger.warning("索引顾问失败（不影响主流程）：%s" % exc)
            idx_suggestions = []
        if idx_suggestions:
            result["suggestions"] = idx_suggestions + (result.get("suggestions") or [])

    result["elapsed_ms"] = int((time.time() - t0) * 1000)
    return result


def _run_meta(instance, db_name, sql, result, t0):
    """meta 语句（SHOW / DESC）：只读直查，**不产出执行计划**。"""
    try:
        from sql.engines import get_engine

        engine = get_engine(instance=instance)
        rs = engine.query(db_name=db_name, sql=sql, close_conn=True, limit_num=20)
    except Exception as exc:  # pragma: no cover - 兜底
        result["status"] = "degraded"
        result["message"] = "在线分析失败，已降级为静态分析：%s" % exc
        result["elapsed_ms"] = int((time.time() - t0) * 1000)
        return result

    error = getattr(rs, "error", "") or ""
    if error:
        result["status"] = "degraded"
        result["message"] = "在线分析失败，已降级为静态分析：%s" % error
        result["elapsed_ms"] = int((time.time() - t0) * 1000)
        return result

    rows = [list(r) for r in (getattr(rs, "rows", []) or [])]
    result["status"] = "ok"
    result["scope"] = "full"
    result["explain"] = {
        "columns": list(getattr(rs, "column_list", []) or []),
        "rows": rows,
        "explain_sql": "",
        "source_sql": sql,
        "dml_to_select": False,
        "digest": "",
        "digest_message": "",
        "degrade_reason": "",
        "meta": True,
    }
    result["message"] = "元数据语句已只读执行，返回 %d 行；EXPLAIN 不适用于元数据语句" % len(rows)
    result["elapsed_ms"] = int((time.time() - t0) * 1000)
    return result
