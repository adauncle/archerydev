# -*- coding: utf-8 -*-
"""110 prod —— 真实 HTTP 打**运行中的 gunicorn**, 验 E9 的新展示。

⚠ 本脚本**不往 110 prod 传任何文件**: 远端命令整条内联, 只做
   - curl GET http://127.0.0.1:9123/detail/<id>/ (落到 /tmp 临时文件)
   - grep **直接查文件**(不用管道)
   - 临时文件用完即删
   ⇒ 对 110 prod 的应用状态零变更。

⚠ 踩坑 (2026-11-23): **不要用 `printf '%s' "$body" | grep -qF "$needle"` 做断言**
   `set -o pipefail` + `grep -q` = 假阴性:
     grep -q 找到第一个匹配就立刻退出 -> 上游 printf 收到 SIGPIPE (141)
     -> pipefail 下 pipeline 的退出码变成 141 而不是 grep 的 0
     -> 「页面里有没有 X」的断言**恒为「没有」**
   本机 locale = en_US.UTF-8, 页面本身完全正常, 但 6 个「应有」全判 MISS。
   修法: curl 已经把 body 写到文件了, **直接 grep 文件**。
"""
import subprocess
import sys

HOST = "root@172.20.2.110"
BASE = "http://127.0.0.1:9123"
SESS_FILE = "/tmp/_doris_p2_e9_sess.txt"
BODY = "/tmp/_e9_final_body.html"

# (工单 id, needle, 期望 "YES"/"NO", 说明)
CASES = [
    # 生产 wf#5113: 4 条全 skipped, 一条镜像工单都没有 -> 整块不该出现
    ("5113", "DDL 跨库同步 - 已配置", "NO", "全 skipped 的工单 -> 整块不出现"),
    # 生产 wf#4886: 1 个镜像工单 + 1 条跳过 -> 只显示镜像工单那条
    ("4886", "共触发 <strong>1</strong> 个镜像工单", "YES", "混合工单 -> 计数是镜像工单数 1"),
    ("4886", "wf#4894", "YES", "混合工单 -> 镜像工单链接在"),
    ("4886", "联动中", "YES", "混合工单 -> 徽标是「联动中」"),
    # 生产 wf#4821: 4 个镜像工单
    ("4821", "共触发 <strong>4</strong> 个镜像工单", "YES", "多镜像工单 -> 计数是 4"),
    # 全页字面量残留检查 (E8 踩过两次的坑: HTML 注释会原样输出)
    ("5113", "未生成镜像工单", "NO", "整页不出现「未生成镜像工单」"),
    ("5113", "wf#None", "NO", "整页不出现 wf#None"),
    ("4886", "未生成镜像工单", "NO", "整页不出现「未生成镜像工单」"),
    ("4886", "wf#None", "NO", "整页不出现 wf#None"),
]
SPOT_IDS = ["5104", "5103", "5102"]


def build_remote_cmd():
    parts = []
    parts.append("set -uo pipefail")
    parts.append("S=%s" % SESS_FILE)
    parts.append("B=%s" % BODY)
    parts.append("if [ ! -f \"$S\" ]; then echo 'NO_SESSION_FILE'; exit 2; fi")
    parts.append("COOKIE=$(cat \"$S\")")
    for wid, needle, want, label in CASES:
        parts.append(
            "code=$(curl -s -o \"$B\" -w '%{http_code}' -H \"Cookie: $COOKIE\" "
            "-H 'User-Agent: Mozilla/5.0 (E9-final)' \"" + BASE + "/detail/" + wid + "/\") ; "
            "size=$(wc -c < \"$B\" 2>/dev/null || echo 0) ; "
            "if grep -qF '" + needle + "' \"$B\" 2>/dev/null; then hit=YES; else hit=NO; fi ; "
            "echo \"CASE|" + wid + "|" + want + "|" + label + "|$hit|$code|$size\""
        )
    for wid in SPOT_IDS:
        parts.append(
            "c=$(curl -s -o /dev/null -w '%{http_code}' -H \"Cookie: $COOKIE\" "
            "-H 'User-Agent: Mozilla/5.0 (E9-final)' \"" + BASE + "/detail/" + wid + "/\") ; "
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
