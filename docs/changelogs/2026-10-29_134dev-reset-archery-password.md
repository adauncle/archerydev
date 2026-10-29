# 134 dev · 重置 archery 超管密码（含账号解锁）

- 日期：2026-10-29
- 范围：`scripts/`（运维工具）+ 134 dev 账号状态
- 决策人：产品负责人
- 执行：mavis
- 目标环境：`172.20.2.134`（**DEV**，非生产）

## 症状

产品负责人在浏览器登录 `http://172.20.2.134:9003/login/`，用户名填 `archery`，弹出提示「**用户名或密码错误，请重新输入！**」，无法进入系统。

## 根因（两条叠加，都不是 bug）

1. **密码不符** —— 原密码已不是产品负责人手上的那个。
2. **账号已被登录失败锁定** —— `Users.failed_login_count = 5`，已达 `lock_cnt_threshold`（默认 5）阈值，`last_login_failed_at = 2026-10-29 14:36:53`。
   Archery 的 `common/auth.py::ArcheryAuth.authenticate()` 在失败时累加计数，达阈值后先返回
   `status=3`「登录失败超过限制，该账号已被锁定」（锁定 300 秒）。
   用户截图中看到的是 `status=1`「用户名或密码错误」——说明那几次尝试尚未到阈值，
   但计数已累加到 5，**再试一次就会变成锁死态**。

## 处置

新增两个只读/受控脚本（**密码不落盘**，从环境变量 `NEWPW` 读）：

| 文件 | 用途 |
|---|---|
| `scripts/_reset_user_pw.py` | 重置指定用户密码（`PWUSER` 环境变量指定，默认 `archery`）；重置前记录「旧密码是否已相同」，重置后 `check_password` 复核 |
| `scripts/_verify_login_134.py` | 走**真实**登录接口验证 + 解锁 + 巡检页面元素断言 |
| `scripts/_verify_menu_134.py` | 跟随重定向后确认侧边栏菜单与任务行渲染 |

```bash
# 远端执行
scp scripts/_reset_user_pw.py scripts/_verify_login_134.py scripts/_verify_menu_134.py root@172.20.2.134:/root/
cd /opt/archery/prod && source venv/bin/activate
NEWPW='实际密码' PWUSER='archery' python manage.py shell < /root/_reset_user_pw.py
NEWPW='实际密码' PWUSER='archery' python manage.py shell < /root/_verify_login_134.py
NEWPW='实际密码' PWUSER='archery' python manage.py shell < /root/_verify_menu_134.py
```

重置结果：`is_active=True` / `is_superuser=True` / `check_password=True` / hash 前缀 `pbkdf2_sha25`。
同时把 `failed_login_count` 清零、`last_login_failed_at` 置空，解除锁。

## 踩坑：Archery 的登录**不是**标准 Django LoginView POST

第一次验证用 `client.post("/login/", {...})` → **status=200、session 为空**，看起来像密码没生效。

真实拓扑是：
- 前端先 AJAX `POST /authenticate/`（路由在 `sql/urls.py:84` → `common/auth.py::authenticate_entry`）
- `authenticate_entry` 内部走 `ArcherAuth.authenticate()` 校验，通过后调 `login(request, user)` **才**建立 session
- 开启全局 2FA 时走另一条分支（先建"无登录状态 session"再验证，逻辑完全不同）

→ 验证登录必须打 `/authenticate/`（看返回 JSON 的 `status` 字段），打 `/login/` 永远得不到 session。

其它两个连带坑：
- `Client(HTTP_HOST="172.20.2.134")` —— test Client 第二位是 query 不是 kwargs，把 `HTTP_HOST` 塞进 `get()` 的 kwargs 会拿到 `testserver` → `DisallowedHost` 400。
- `GET /` 会 302 到 `/sqlworkflow/`，**必须 `follow=True`** 才能读到侧边栏；不跟随时侧边栏「数据库巡检」会误判为 False。

## 验证结果（全部实测）

| 项 | 结果 |
|---|---|
| `POST /authenticate/` | `{"status": 0, "msg": "ok", "data": null}` |
| session | `_auth_user_id=1` / `_auth_user_backend` / `_auth_user_hash` 齐 |
| `GET /`（follow） | 200，最终路径 `/sqlworkflow/`，侧边栏含「数据库巡检」✔「巡检任务」✔ `fa-heartbeat` 图标 ✔ |
| `GET /sql_inspect/task_list/` | 200，63564 字节，含「一键巡检」「健康分」「重跑」「状态徽章」 |
| 任务行 | 16 行，ID `25,24,22,20,19,16,15,12,11,9...`（与库内一致） |

## 清理

远端 `/root/_reset_user_pw.py` / `_verify_login_134.py` / `_verify_menu_134.py` 用完即删。

## 关联

- `docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md`（Phase 1 实施 + §16 验证证据）
- `docs/changelogs/2026-10-29_raccoonx-verify-helper-scripts.md`（验收期探查脚本）
