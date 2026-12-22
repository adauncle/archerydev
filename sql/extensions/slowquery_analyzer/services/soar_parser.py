# -*- coding: utf-8 -*-
"""慢查分析 —— L2 soar 静态分析解析器。

## CUSTOM-MODIFIED: 2026-12-22 新增 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §3.3 / §3.7.3 / §3.7.7 / §3.7.8
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md

## 安全红线（**不可放宽**）

1. **绝不带** ``online-dsn`` / ``test-dsn`` / ``allow-online-as-test`` ——
   soar 的 online-dsn 模式会把线上库的数据表 COPY 到测试库并在那里执行 SQL。
   本模块只允许 ``-report-type=json`` 与 ``-query`` 两个参数，**单元测试对此写死断言**。
2. **输入必须是原始 ``sample``**，不能是 ``fingerprint`` ——
   ``fingerprint`` 的 ``?`` 占位符会让 soar 自带解析器直接失败（实测一律 ``ERR.000``）。
3. **长度闸门 30,000 字符**：超限不送 soar（soar 对超长 SQL 的解析是病态级慢：
   实测 10,339 字符一条就要 8.60s，15MB 那条 90s 仍未结束）。
4. **单条超时 30s**。

## 伪建议过滤（**在等级映射之前**）

判据是 ``Item``，**不是** ``Severity``：

* ``Item == "OK"``      —— 未命中任何规则（噪音）
* ``Item == "ERR.000"`` —— soar 内置解析器解析不了这条 SQL
  （**比 OK 更危险，是误导性告警**；markdown 输出是 ``☆ ☆ ☆ ☆ ☆ 0分`` + ``## MySQL execute failed``）

按 Severity 过滤会误杀 ``L0`` 承载的真高危规则（``ALT.003`` / ``ALT.004`` / ``SEC.001`` / ``SEC.003``）。

## 噪声治理（Phase 0.5 实测结论，设计稿 E12）

* **高频低价值规则降级**：命中 SQL 数 > 20% 的规则码不在报告正文逐条列，只在附录汇总；
* **每条 SQL 建议数上限**由 :mod:`engine` 统一执行。

解析部分与 django 无关（只有取 soar 路径时惰性 import SysConfig），可脱离 Django 单测。
"""

import json
import re
import subprocess
import time

# ---------------------------------------------------------------- 常量

#: soar 长度闸门（字符）
LENGTH_GATE = 30000

#: 单条 soar 子进程超时（秒）
TIMEOUT_SEC = 30

#: 伪建议的 Item 值 —— **必须在等级映射之前过滤**
PSEUDO_ITEMS = ("OK", "ERR.000")

#: soar Severity → 我们的等级（设计稿 §3.7.7；soar 实测范围 L0~L8）
SEVERITY_MAP = {
    "L0": "P0",
    "L1": "P0",
    "L2": "P1",
    "L3": "P1",
}

#: inferred 证据等级的等级上限 —— **不得进 P0**
INFERRED_MAX_LEVEL = "P1"

LEVEL_RANK = {"P0": 0, "P1": 1, "P2": 2}

#: 高频低价值规则降级清单（Phase 0.5 在 prod 6,670 条真实指纹上的实测：
#: 命中 SQL 数 > 20% 的规则码）。这些规则不在报告正文逐条列，只在附录汇总。
#: 用途是防止报告被风格类建议淹没（实测 ALI.001 一条就命中 62.95% 的 SQL）。
DEMOTE_CODES = (
    "ALI.001",  # 62.95%  建议用 AS 声明别名（纯风格）
    "CLA.001",  # 33.84%  已知误报：NOT IN 子查询被报"未指定 WHERE"
    "SUB.001",  # 31.30%
    "FUN.005",  # 27.96%
    "ALI.003",  # 26.36%
    "JOI.005",  # 25.80%
    "SUB.006",  # 24.80%
    "ARG.006",  # 23.46%
    "COL.001",  # 22.83%
    "CLA.012",  # 22.34%
)

#: 已知误报规则 + 平台侧自查（设计稿 §3.7.8 治理 2「事实判定优先」）
KNOWN_FP_RULES = ("CLA.001", "FUN.001")

#: 便于单测断言"命令参数里绝不含 dsn"
FORBIDDEN_ARGS = ("online-dsn", "test-dsn", "allow-online-as-test", "blacklist")


def build_cmd(soar_path, sql):
    """构造 soar 命令行（**只允许 report-type 与 query**）。

    单独抽出来是为了让单元测试能直接断言参数里没有任何 dsn。
    """
    return [soar_path, "-report-type=json", "-query=%s" % sql]


# ---------------------------------------------------------------- 平台侧事实自查

_WHERE_RE = re.compile(r"\bwhere\b", re.I)
_GROUP_END_RE = re.compile(r"\b(group\s+by|having|order\s+by|limit)\b", re.I)


def _strip_literals(sql):
    """把字符串字面量与数字替换掉，避免字面量里的关键字干扰判断"""
    s = re.sub(r"'(?:[^'\\]|\\.|'')*'", "''", sql or "")
    s = re.sub(r'"(?:[^"\\]|\\.|"")*"', '""', s)
    return s


def _has_where(sql):
    """SQL 里到底有没有 WHERE 子句（字面量已剥离）"""
    return bool(_WHERE_RE.search(_strip_literals(sql)))


def _function_in_where(sql):
    """被报「WHERE 中使用函数」的函数，是不是真的在 WHERE 子句里。

    只做"有没有 WHERE"这一层的判定：
    * 压根没有 WHERE ⇒ 必然是误报（soar 把 HAVING/GROUP BY 里的函数算成了 WHERE 里的）；
    * 有 WHERE ⇒ 保守保留，交人工确认。
    """
    return _has_where(sql)


def is_known_false_positive(code, sql):
    """平台侧判定这条 soar 建议是不是已知误报。

    :return: (是否误报, 说明)
    """
    if code == "CLA.001":
        # "最外层 SELECT 未指定 WHERE 条件" —— 明明有 WHERE 就是误报
        if _has_where(sql):
            return True, "CLA.001 误报：该 SQL 实际存在 WHERE 子句"
        return False, ""
    if code == "FUN.001":
        # "避免在 WHERE 条件中使用函数" —— 没有 WHERE 就是误报（函数在 HAVING 里）
        if not _function_in_where(sql):
            return True, "FUN.001 误报：该 SQL 没有 WHERE 子句，函数不在 WHERE 中"
        return False, ""
    return False, ""


# ---------------------------------------------------------------- 解析


def map_severity(severity):
    """soar Severity → 我们的等级，并按 inferred 上限封顶。

    :param severity: soar 的 Severity 字符串（如 ``L2``）
    :return: ``P0`` / ``P1`` / ``P2``
    """
    sev = (severity or "").strip().upper()
    level = SEVERITY_MAP.get(sev)
    if level is None:
        # L4 ~ L8 都是轻微/风格/提示
        level = "P2"
    # inferred 封顶 P1（设计稿 §3.7.7「等级上限的硬约束」）。
    # LEVEL_RANK 越小等级越高（P0=0 / P1=1 / P2=2），
    # 所以"比 P1 更好"= rank < P1 ⇒ 必须降级到 P1。
    # 踩坑: 曾经写成 `if LEVEL_RANK[level] > LEVEL_RANK[INFERRED_MAX_LEVEL]`
    #       —— 那样 L0/L1 会原样保留成 P0，违反"P0 只收 measured"的红线。
    if LEVEL_RANK[level] < LEVEL_RANK[INFERRED_MAX_LEVEL]:
        level = INFERRED_MAX_LEVEL
    return level


def parse_soar_output(stdout, sql="", source="soar_static"):
    """把 soar 的 json 输出解析成 Suggestion 列表（**纯函数**）。

    :param stdout: soar 的 stdout
    :param sql: 原始 sample（用于平台侧事实自查）
    :param source: 建议来源标记
    :return: dict::

        {
            "status": "ok" | "no_hit" | "unparsable" | "json_fail",
            "suggestions": [...],
            "raw": {},                 # soar 原始 json
            "demoted": [rule_code],    # 被降级（高频低价值）的规则码
            "dropped_fp": [(code, reason)],
            "parsed_rules": n,
            "message": "",
        }
    """
    out = stdout or ""
    lo = out.find("{")
    hi = out.rfind("}")
    if lo < 0 or hi <= lo:
        return {
            "status": "json_fail",
            "suggestions": [],
            "raw": {},
            "demoted": [],
            "dropped_fp": [],
            "parsed_rules": 0,
            "message": "soar 输出不是合法 json",
        }
    try:
        data = json.loads(out[lo : hi + 1])
    except ValueError as exc:
        return {
            "status": "json_fail",
            "suggestions": [],
            "raw": {},
            "demoted": [],
            "dropped_fp": [],
            "parsed_rules": 0,
            "message": "soar 输出 json 解析失败：%s" % exc,
        }

    suggestions = []
    demoted = []
    dropped_fp = []
    pseudo = []
    parsed = 0

    for _md5, rules in (data or {}).items():
        if not isinstance(rules, dict):
            continue
        for code, item in rules.items():
            if not isinstance(item, dict):
                continue
            parsed += 1
            item_name = item.get("Item")
            # ① 伪建议过滤 —— **在等级映射之前**
            if item_name in PSEUDO_ITEMS:
                pseudo.append(code)
                continue
            # ② 平台侧事实自查（已知误报）
            fp, reason = is_known_false_positive(code, sql)
            if fp:
                dropped_fp.append((code, reason))
                continue
            # ③ 高频低价值规则降级 —— 不进正文，只在附录汇总
            if code in DEMOTE_CODES:
                demoted.append(code)
                continue
            severity = map_severity(item.get("Severity"))
            suggestions.append(
                {
                    "rule_code": code,
                    "source": source,
                    "evidence_level": "inferred",
                    "severity": severity,
                    "title": item.get("Summary") or code,
                    "detail": item.get("Content") or "",
                    "case": item.get("Case") or "",
                    "evidence": {
                        "soar_severity": item.get("Severity"),
                        "position": item.get("Position"),
                    },
                    "rewrite_sql": "",
                    "rewrite_source": "",
                }
            )

    if not suggestions and not pseudo and not dropped_fp and not demoted:
        status = "no_hit"
        message = "soar 静态层未命中文本反模式"
    elif not suggestions and pseudo:
        status = "pseudo_only"
        message = "soar 静态层未给出有效建议"
    else:
        status = "ok"
        message = ""

    return {
        "status": status,
        "suggestions": suggestions,
        "raw": data,
        "demoted": sorted(set(demoted)),
        "dropped_fp": dropped_fp,
        "pseudo": sorted(set(pseudo)),
        "parsed_rules": parsed,
        "message": message,
    }


# ---------------------------------------------------------------- 执行


def run_static(sql, soar_path=None, length_gate=LENGTH_GATE, timeout=TIMEOUT_SEC):
    """跑一次 soar 静态分析并解析。

    :param sql: 原始 sample
    :param soar_path: soar 二进制路径（不给就查 sys_config.soar）
    :param length_gate: 长度闸门
    :param timeout: 单条超时（秒）
    :return: 同 :func:`parse_soar_output` 的结构，额外含 ``elapsed_ms`` / ``skipped``
    """
    base = {
        "status": "",
        "suggestions": [],
        "raw": {},
        "demoted": [],
        "dropped_fp": [],
        "pseudo": [],
        "parsed_rules": 0,
        "message": "",
        "elapsed_ms": 0,
        "skipped": False,
    }

    text = sql or ""
    if len(text) > length_gate:
        base["status"] = "skipped_length"
        base["skipped"] = True
        base["message"] = (
            "语句长度 %d 字符，超过 soar 静态分析上限 %d，本次未做 soar 静态分析"
            % (len(text), length_gate)
        )
        return base

    if not soar_path:
        try:
            from common.config import SysConfig

            soar_path = SysConfig().get("soar")
        except Exception as exc:  # pragma: no cover - 配置层异常
            base["status"] = "error"
            base["message"] = "读取 soar 路径失败：%s" % exc
            return base

    if not soar_path:
        base["status"] = "not_configured"
        base["message"] = "未配置 soar 可执行文件路径（sys_config.soar）"
        return base

    cmd = build_cmd(soar_path, text)
    # 安全断言：命令里绝不能出现 dsn 类参数
    for bad in FORBIDDEN_ARGS:
        assert bad not in cmd, "soar 命令参数里出现了危险参数 %s" % bad

    t0 = time.time()
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            universal_newlines=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        base["status"] = "timeout"
        base["elapsed_ms"] = int((time.time() - t0) * 1000)
        base["message"] = "soar 静态分析超时（>%ds）" % timeout
        return base
    except Exception as exc:
        base["status"] = "error"
        base["elapsed_ms"] = int((time.time() - t0) * 1000)
        base["message"] = "soar 调用失败：%s" % exc
        return base

    base["elapsed_ms"] = int((time.time() - t0) * 1000)
    stdout = (proc.stdout or "") + (proc.stderr or "")
    parsed = parse_soar_output(stdout, sql=text)
    parsed["elapsed_ms"] = base["elapsed_ms"]
    parsed["skipped"] = False
    return parsed
