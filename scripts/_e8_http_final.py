# -*- coding: utf-8 -*-
"""110 prod —— 真实 HTTP 打**运行中的 gunicorn**, 验详情页跨库同步块的新展示。

⚠ 本脚本**不往 110 prod 传任何文件**: 远端命令整条内联, 只做
   - curl GET http://127.0.0.1:9123/detail/5113/ (落到 /tmp 临时文件)
   - grep **直接查文件**(不用管道)
   - 临时文件用完即删
   ⇒ 对 110 prod 的应用状态零变更。

⚠ 踩坑 (2026-11-23): **不要用 `printf '%s' "$body" | grep -qF "$needle"` 做断言**
   `set -o pipefail` + `grep -q` = 假阴性:
     grep -q 找到第一个匹配就立刻退出 -> 上游 printf 收到 SIGPIPE (141)
     -> pipefail 下 pipeline 的退出码变成 141 而不是 grep 的 0
     -> 「页面里有没有 X」的断言**恒为「没有」**
   修法: curl 已经把 body 写到文件了, **直接 grep 文件**。
"""
import subprocess
import sys

HOST = "root@172.20.2.110"
BASE = "http://127.0.0.1:9123"
SESS_FILE = "/tmp/_doris_p2_e8_sess.txt"
BODY = "/tmp/_e8_final_body.html"

# (needle, 期望: "YES" 表示页面里应当出现, "NO" 表示应当不出现)
NEEDLES = [
    ("\u6761\u540c\u6b65\u5224\u5b9a", "YES", "\u65b0\u6587\u6848\u300c\u6761\u540c\u6b65\u5224\u5b9a\u300d"),
    ("\u6761\u5df2\u751f\u6210\u955c\u50cf\u5de5\u5355", "YES", "\u65b0\u6587\u6848\u300c\u6761\u5df2\u751f\u6210\u955c\u50cf\u5de5\u5355\u300d"),
    ("\u672a\u751f\u6210\u955c\u50cf\u5de5\u5355", "YES", "\u663e\u793a\u300c\u672a\u751f\u6210\u955c\u50cf\u5de5\u5355\u300d (D2)"),
    ("Doris \u4fa7\u53ea\u540c\u6b65 ADD COLUMN \u4e0e DELETE", "YES",
     "\u663e\u793a\u771f\u5b9e\u8df3\u8fc7\u539f\u56e0 (D1)"),
    ("accesscard_cardaccount", "YES", "\u663e\u793a\u771f\u5b9e\u8868\u540d accesscard_cardaccount (D4)"),
    ("accesscard_obuinfo", "YES", "\u663e\u793a\u771f\u5b9e\u8868\u540d accesscard_obuinfo (D4)"),
    ("wf#None", "NO", "\u6574\u9875\u4e0d\u518d\u51fa\u73b0 wf#None (D2)"),
    ("\u5171\u89e6\u53d1", "NO", "\u65e7\u7684\u300c\u5171\u89e6\u53d1 N \u4e2a\u955c\u50cf\u5de5\u5355\u300d\u5df2\u6d88\u5931 (D3)"),
    ("(\u672a\u8bc6\u522b)", "NO", "\u4e0d\u518d\u663e\u793a\u300c(\u672a\u8bc6\u522b)\u300d (D4)"),
]
SPOT_IDS = ["5104", "5103", "5102"]


def build_remote_cmd():
    """整条远端命令内联生成 (远端 shell 解析)。"""
    parts = []
    parts.append("set -uo pipefail")
    parts.append("S=%s" % SESS_FILE)
    parts.append("B=%s" % BODY)
    parts.append("if [ ! -f \"$S\" ]; then echo 'NO_SESSION_FILE'; exit 2; fi")
    parts.append("COOKIE=$(cat \"$S\")")
    parts.append("code=$(curl -s -o \"$B\" -w '%{http_code}' "
                 "-H \"Cookie: $COOKIE\" -H 'User-Agent: Mozilla/5.0 (E8-final)' "
                 "\"" + BASE + "/detail/5113/\")")
    parts.append("size=$(wc -c < \"$B\" 2>/dev/null || echo 0)")
    parts.append("echo \"STATUS=$code SIZE=$size\"")
    for needle, want, label in NEEDLES:
        parts.append(
            "if grep -qF '" + needle + "' \"$B\" 2>/dev/null; then hit=YES; else hit=NO; fi; "
            "echo \"HIT|" + needle + "|" + want + "|" + label + "|$hit\""
        )
    for wid in SPOT_IDS:
        parts.append(
            "c=$(curl -s -o /dev/null -w '%{http_code}' -H \"Cookie: $COOKIE\" "
            "-H 'User-Agent: Mozilla/5.0 (E8-final)' \"" + BASE + "/detail/" + wid + "/\"); "
            "echo \"SPOT|" + wid + "|$c\""
        )
    parts.append("rm -f \"$B\"")
    return " ; ".join(parts)


def main():
    cmd = build_remote_cmd()
    r = subprocess.run(
        ["ssh", "-o", "StrictHostKeyChecking=no", HOST, cmd],
        capture_output=True, timeout=300,
    )
    out = r.stdout.decode("utf-8", errors="replace")
    err = r.stderr.decode("utf-8", errors="replace")
    sys.stdout.write(out)
    if err.strip():
        sys.stderr.write(err[:2000])
    print("__RC__=%d" % r.returncode)
    sys.exit(r.returncode)


if __name__ == "__main__":
    main()
