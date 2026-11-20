"""发布脚本 md5 断言表审计 —— 发布前的硬闸口。

校验两件事:
  1. want_md5() 里每个值 == 本地工作区对应文件的 md5
     （证明「我要发的就是这个版本」）
  2. base_md5() 里每个值 == git c61ce0d 里对应文件的 md5
     （证明「我断言的现网基线 == 仓库基线」）

**为什么必须有这个闸口**: 发布脚本里的 md5 是手抄的, 抄错一个字符就会在 Phase A
中止发布（fail-safe 方向, 不会发错版本）—— 但会浪费一整轮。
2026-11-20 就实测踩到: migration 的 md5 第 20 位 c711 抄成 c311, 发布在 Phase A 中止。

用法: python scripts/_doris_p2_md5audit.py
退出码: 0 = 全部一致; 2 = 有不一致
"""
import hashlib
import io
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SH = os.path.join(ROOT, "scripts", "dev_verify", "_doris_p2_push_110.sh")
BASE_COMMIT = "c61ce0d"


def md5_bytes(b):
    return hashlib.md5(b).hexdigest()


def local_md5(rel):
    p = os.path.join(ROOT, rel.replace("/", os.sep))
    if not os.path.exists(p):
        return None
    return md5_bytes(open(p, "rb").read())


def git_md5(rel, commit=BASE_COMMIT):
    r = subprocess.run(
        ["git", "-C", ROOT, "show", "%s:%s" % (commit, rel)],
        capture_output=True,
    )
    if r.returncode != 0:
        return None
    return md5_bytes(r.stdout)


def main():
    s = io.open(SH, encoding="utf-8").read()

    # 取 MIG 变量的值, 用于把 case 模式里的 $MIG 还原成真实路径
    m_mig = re.search(r"^MIG=(\S+)\s*$", s, re.M)
    mig = m_mig.group(1) if m_mig else ""
    if not mig:
        print("!!! 发布脚本里找不到 MIG= 变量")
        return 2

    # 切出两个函数体
    def func_body(name):
        m = re.search(r"%s\(\)\s*\{\s*\n(.*?)\n\}\s*" % name, s, re.S)
        return m.group(1) if m else ""

    pat = re.compile(r"(\S+)\)\s+echo\s+([0-9a-fA-F]{32})\s*;;")
    bad = 0
    checked = 0

    for fn, resolver, label in (
        ("want_md5", local_md5, "新版(工作区)"),
        ("base_md5", lambda p: git_md5(p), "旧版(git %s)" % BASE_COMMIT),
    ):
        body = func_body(fn)
        if not body:
            print("!!! 发布脚本里找不到函数 %s" % fn)
            bad += 1
            continue
        print("=== %s  (%s) ===" % (fn, label))
        for raw_path, hard in pat.findall(body):
            path = mig if raw_path == "$MIG" else raw_path
            real = resolver(path)
            checked += 1
            if real is None:
                print("  ?    %-64s (取不到参照值)" % path)
                bad += 1
                continue
            ok = (hard == real)
            if not ok:
                bad += 1
            print("  %s %-64s hard=%s real=%s" % (
                "OK  " if ok else "DIFF", path, hard, real))
            if not ok:
                for i, (a, b) in enumerate(zip(real, hard)):
                    if a != b:
                        print("       首个不同位 %d: real=%s hard=%s" % (i, a, b))
                        break
        print()

    print("=== 汇总 ===")
    print("  校验条目 = %d, 不一致 = %d" % (checked, bad))
    if bad == 0:
        print("MD5_HARDCODED_ALL_OK")
        return 0
    print("MD5_HARDCODED_MISMATCH —— 不要发布, 先修发布脚本里的 md5")
    return 2


if __name__ == "__main__":
    sys.exit(main())
