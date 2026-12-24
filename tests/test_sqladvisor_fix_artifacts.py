# -*- coding: utf-8 -*-
"""SQLAdvisor connect-attribute 缺陷补丁 —— 交付物自检。

## 关联变更: docs/changelogs/2026-12-24_sqladvisor-invalid-parameter-number.md

这个补丁是「外部二进制 + 客户端库」层面的修复，不落在 Django 业务逻辑里，
所以这里守的是交付物本身：三个文件在不在、补丁源码里的关键常量对不对、
安装脚本语法过不过。真正的行为验证在 134/110 机器上真跑（见 changelog）。
"""

import os
import re
import subprocess

import pytest

FIX_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "sqladvisor"
)
FIX_SRC = os.path.join(FIX_DIR, "libsqladvisor_connect_attrs_fix.c")
WRAPPER = os.path.join(FIX_DIR, "sqladvisor_wrapper.sh")
INSTALLER = os.path.join(FIX_DIR, "install_sqladvisor_fix.sh")


def test_three_artifacts_exist():
    for path in (FIX_SRC, WRAPPER, INSTALLER):
        assert os.path.isfile(path), f"缺少交付物: {path}"


def test_patch_source_intercepts_connect_attr_add():
    """补丁必须拦 MYSQL_OPT_CONNECT_ATTR_ADD(33)，且只拦这一个 option。"""
    src = open(FIX_SRC, encoding="utf-8").read()
    assert re.search(r"#define\s+CONNECT_ATTR_ADD_OPTION\s+33", src), "option 取值不是 33"
    assert "mysql_options4" in src, "没有拦截 mysql_options4"
    # 补丁本身不负责注入环境变量（那是 wrapper 的活）
    assert "setenv(" not in src and "putenv(" not in src, "补丁源码里不该自己改环境变量"


def test_wrapper_injects_preload_and_execs_real_binary():
    wrapper = open(WRAPPER, encoding="utf-8").read()
    assert "LD_PRELOAD" in wrapper, "wrapper 没有注入 LD_PRELOAD"
    assert "libsqladvisor_connect_attrs_fix.so" in wrapper, "wrapper 没指向补丁库"
    assert "sqladvisor.real" in wrapper, "wrapper 没有 exec 真二进制"


@pytest.mark.skipif(
    subprocess.run(["which", "bash"], capture_output=True).returncode != 0,
    reason="环境无 bash",
)
def test_installer_syntax_ok():
    p = subprocess.run(["bash", "-n", INSTALLER], capture_output=True, text=True)
    assert p.returncode == 0, f"安装脚本语法错误: {p.stderr}"


def test_installer_supports_install_verify_rollback():
    installer = open(INSTALLER, encoding="utf-8").read()
    for action in ("install)", "verify)", "rollback)"):
        assert action in installer, f"安装脚本缺少 {action} 分支"
