# RaccoonX Web 一键打开脚本（134 dev）

日期：2026-10-29
类型：工具 / 运维辅助（新增文件，无业务代码改动）
范围：`raccoonx_web_134.bat`（一键打开）、`raccoonx_web_stop.bat`（断开隧道）、
`scripts/_verify_raccoonx_web_134.ps1`（回归验证脚本）

## 背景

产品负责人需要能直接打开 RaccoonX 的 Web 界面看巡检结果。
但 RaccoonX 只装在 **134 dev**，且 5003 端口在服务器上是 `0.0.0.0` 监听，
被 iptables 挡住：

```
-A INPUT ! -i lo -p tcp -m tcp --dport 5003 -j DROP
```

（`! -i lo` = 只放行回环，外部访问一律 DROP）

这条规则是有意为之：RaccoonX 的 `/api/*` 面**大面积无鉴权**
（含完整规则库、调度器 job 列表、通知配置、报告列表），绝不能对外暴露，
也绝不能反代到 Archery 前面。所以**不放开 iptables**，改走 SSH 本地端口转发。

## 方案

新增仓库根目录 `raccoonx_web_134.bat`（可双击）：

1. 从 134 dev 实时读 admin 口令（`/root/raccoonx_admin_pwd.txt`），**不落盘到本机**
2. 建立 `127.0.0.1:5003 -> 172.20.2.134:5003` 的 SSH 隧道（服务器内部走回环，不需要开防火墙）
3. 延时 6 秒自动打开浏览器
4. 隧道跑在**前台**，**关掉窗口 = 断开隧道**，不留残留进程

## 实测踩坑（3 个，全部已修）

### 坑 1：`.bat` 里的中文被 cmd 按 GBK 解析，脚本直接崩

**现象**：整段 `rem` 注释和 `echo` 中文全部变成 `'xxx' is not recognized as an internal or external command`。

**根因**：cmd.exe 按系统 OEM 代码页（936 GBK）读 `.bat`；
文件是 UTF-8 无 BOM → 中文变乱码；而 GBK 是双字节编码，
某些字节序列会被 cmd 当成命令分隔符，把注释行拆成"命令"。

**修法**：`.bat` 必须存成 **UTF-8 with BOM + CRLF**。
- BOM 让 cmd 认出编码
- CRLF 是 batch 块的硬要求（LF-only 会让 `if (...)` 多行块解析失败）

> 注意：后续任何对 `.bat` 的编辑都要重新套一遍 BOM + CRLF（本仓库的编辑工具写的是 UTF-8 无 BOM + LF）。

### 坑 2：`for /f` 会吃掉 `ssh -o Key=value` 里的 `=`

**现象**：`command-line line 0: no argument after keyword "stricthostkeychecking"`

**根因**：`for /f` 的命令上下文里，`=` 被 FOR 解析器吃掉，
`-o StrictHostKeyChecking=no` 变成 `-o StrictHostKeyChecking`。

**修法**：值加引号 → `-o"StrictHostKeyChecking=no"`（实测 6 种写法中唯一不依赖 `^=` 转义的干净解）。

对照实测（134 dev）：

| 写法 | 结果 |
|------|------|
| `-o StrictHostKeyChecking=no` | ✗ no argument after keyword |
| `-o"StrictHostKeyChecking=no"` | ✓ |
| `-o StrictHostKeyChecking^=no` | ✓ |
| 不带 `-o`（依赖 known_hosts） | ✓ 但不可靠 |

### 坑 3：`echo >>> ...` 被 cmd 当成输出重定向

**现象**：`> was unexpected at this time.`

**根因**：`>>>` 前两个 `>` 是 cmd 的输出追加重定向。

**修法**：提示符改成 `->`。

### 坑 4：PowerShell 5.1 读 UTF-8 无 BOM 的 `.ps1`，中文路径被读坏

**现象**：`Start-Process : ... "WorkingDirectory" has a value that is not valid`
（实际路径 `G:\MiniMax工作空间\archery_dev` 完全正常）

**根因**：PowerShell 5.1 按系统 ANSI 代码页（936 GBK）读 `.ps1`；
文件是 UTF-8 无 BOM → 中文目录名被解成乱码 → 目录找不到。

**修法**：`.ps1` 同样必须存成 UTF-8 with BOM；或脚本里干脆不写死中文路径
（改用 `Start-Process` 不带 `-WorkingDirectory`，继承当前目录）。

> 这条对 `.bat` / `.ps1` / `.cmd` 一律成立，不只是 RaccoonX 这个场景。

## 二轮修复：用户实测反馈「页面打不开」

### 现象

产品负责人双击脚本后，浏览器打开 `127.0.0.1:5003/um/login`，
但页面显示 `ERR_CONNECTION_REFUSED`（127.0.0.1 拒绝连接）。

### 根因

**第一版把隧道跑在 `.bat` 窗口的前台**（`ssh -N -L ...` 直接阻塞在脚本最后一行），
并假设"关窗口 = 断开隧道"。

实际用户行为是：看到窗口里显示的口令 → 浏览器自动打开 → **顺手把那个黑色窗口关了**
→ 前台 `ssh` 进程随 cmd 一起死 → 隧道断开 → 浏览器再刷新就是 refused。

排查证据（本机）：

```
5003 监听: NOT LISTENING
ssh.exe 进程: NO
172.20.2.134:5003 直连: 000        (被 iptables 挡, 符合预期)
134 上 raccoonx: active / 5003 在听 / 本机访问 200   (服务端完全正常)
```

→ 结论：**服务端无罪，是本机隧道没活着**。第一版"关窗口即断"的设计假设不成立。

### 修法

1. **隧道改为后台独立进程**：用 PowerShell `Start-Process ssh -WindowStyle Hidden` 启动。
   该进程**不 attach 当前 console**，因此关掉 `.bat` 窗口它照样活着。
2. **幂等**：先探测 5003 是否已在监听且可访问；已通就直接开浏览器，不重复起隧道。
3. **开浏览器前自检**：起隧道后轮询最多 15 次（每次 `curl` 取真实 HTTP 状态码），
   拿到 `200` 才开浏览器；拿不到就把 ssh 的 stderr 打印出来并中止。
4. **另出 `raccoonx_web_stop.bat`**：按端口找进程（权威）+ PID 文件兜底，双管齐下断开隧道。
5. 浏览器直接开 `/um/login`，少一次 302 跳转。

### 验证（`scripts/_verify_raccoonx_web_134.ps1`，本机真跑）

| # | 场景 | 断言 | 结果 |
|---|------|------|------|
| 1 | 双击启动 | 5003 监听 + HTTP 200 + ssh 进程 = 1 | ✓ |
| 2 | **杀掉 `.bat` 窗口后** | 5003 仍监听 + HTTP 仍 200 + ssh 仍在 | ✓ **PASS**（第一版此处 FAIL） |
| 3 | 幂等：再双击一次 | ssh 进程数仍为 1，不重复起隧道 | ✓ PASS |
| 4 | 跑 `raccoonx_web_stop.bat` | 5003 释放 + HTTP 000 + ssh 进程归 0 | ✓ PASS |

## 验证（134 dev 真跑，第一版）

| 项 | 结果 |
|----|------|
| 本地 5003 监听 | ✓ `127.0.0.1:5003` + `::1:5003` |
| `GET /um/login` 经隧道 | ✓ 200 |
| `POST /api/um/auth/login`（正确口令） | ✓ 200 `{"code":0,...,"roles":["admin"]}` |
| `POST /api/um/auth/login`（错误口令，对照组） | ✓ 401 `{"code":401,"msg":"用户名或密码错误"}` |
| 登录后 `GET /` | ✓ 200 `<title>RaccoonX · Database Inspector</title>` |
| 登录后 `GET /api/um/auth/status` | ✓ `logged_in: true`，42 个可见菜单 |
| 隧道进程 | ✓ `ssh -L 5003:127.0.0.1:5003 -N root@172.20.2.134` |

## 顺带查清的事实（回答"如何打开和登录"）

- **登录页**：`GET /um/login`（`modules/web/app.py:860`）
- **登录方式**：表单是 AJAX，**POST JSON 到 `/api/um/auth/login`**（`modules/user_management/routes/auth_routes.py:22`），
  字段 `username` / `password`；**不是**普通 form POST（`POST /um/login` → 405）
- **账号**：`admin`（id=4，角色 `admin`，昵称"系统管理员"）
- **口令**：存 134 dev 的 `/root/raccoonx_admin_pwd.txt`（20 位，权限 600）
- **会话**：Flask session cookie `session=...`（HttpOnly, Path=/）
- **用户库**：`/opt/raccoonx/data/user_db/um_rbac.db`（表 `um_user` / `um_role` / `um_menu` 等 12 张）
- **未登录时** `GET /` → 302 到 `/um/login`
- **Archery 侧产出的报告在 RaccoonX 界面可见**：`/api/reports` 里能查到
  `MySQL巡检报告_API-archery-<task_id>_*.docx`（实测 26 份），与 Archery 侧 inspector token 对得上

## 影响范围

- **110 prod 零改动**：RaccoonX 本体没装在 110，本脚本只连 134。
  将来 110 部署后需要另出一份指向 110 的脚本。
- 不改任何上游代码，不改 iptables，不改 RaccoonX 任何文件。
