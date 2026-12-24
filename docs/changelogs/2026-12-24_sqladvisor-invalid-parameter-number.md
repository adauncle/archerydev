# SQLAdvisor 报 `Invalid parameter number` 的根因与修复

- 日期：2026-12-24
- 影响面：Archery 平台的「获取优化建议」（SQLAdvisor）功能
- 触发条件：SQLAdvisor 需要向目标实例取**索引元数据**时（任何带 FROM 的查询）
- 现象：平台返回 `第3步：SQLAdvisor结束！错误日志:Invalid parameter number`，工具退出码 255

---

## 1. 症状

平台侧日志（110 prod，用户在 UI 点「获取优化建议」时）：

```
2026-12-24 13:58:08 114277 [Note] 第3步：SQLAdvisor结束！错误日志:Invalid parameter number
```

工具自身只跑到第 2 步就结束，从未进入取索引元数据的步骤：

```
[Note] 第1步: 对SQL解析优化之后得到的SQL:select ... from `hly_accesscard`.`accesscard_consume_summarly` where ...
[Note] 第2步：开始解析where中的条件:(...)
[Note] 第3步：SQLAdvisor结束！错误日志:Invalid parameter number      ← rc=255
```

### 1.1 与报错无关的因素（逐项实测排除）

| 变量 | 实测结论 |
|------|----------|
| SQL 内容 | 13 个变体全部失败（只留等值条件、换成超大整数、加引号、去括号、换字段…） |
| 目标实例 | 110 本机 MySQL 5.7.44、134 dev 本机 MySQL 8.0.22、业务实例 172.20.2.205:3306(8.0.22) 全部失败 |
| 目标库 / 表是否存在 | 表不存在（`accesscard_consume_summarly`）与表存在（`accesscard_consumetally_new`）都失败 |
| 账号 / 认证插件 | `instance_info.user/password` 原文与解密值一致；密码里的 `&` 等特殊字符没问题；目标账号是 `mysql_native_password`；MySQL CLI 能连上 |
| 是否需要索引元数据 | **唯一相关项**：不需要查元数据的 SQL（`SELECT 1 AS a`，无 FROM）退出码 0、正常结束 |

⇒ 收敛结论：**只要工具走到「取索引元数据」这一步就必挂**，与 SQL、实例、账号、表都无关；而这一步的前置动作是「建立到目标实例的 MySQL 连接」。

---

## 2. 根因

### 2.1 调用链（gdb 硬件观察点实测，非推断）

在 `mysql->net.last_errno` 上挂观察点，抓到写错误码的那一刻：

```
#0  set_mysql_error (mysql=0x648e30, errcode=2034, sqlstate="HY000")   client.c:221
#1  mysql_options4 (mysql=0x648e30, option=MYSQL_OPT_CONNECT_ATTR_ADD, ...)  client.c:4795
#2  set_connect_attributes (buf_len=340, buff=..., mysql=0x648e30)      client.c:3313
#3  mysql_real_connect (mysql=0x648e30, host="127.0.0.1", user="dbops", ...)  client.c:3367
#4  find_bestIndex (tablename="sql_instance", dbname="archery_prod", field_name="instance_name")  main.cc:423
#5  mysql_sql_parse_field_cardinality_new (...)                          main.cc:527
#6  mysql_sql_parse_field (...)                                          main.cc:776
#7  mysql_sql_parse (...)                                                 main.cc:1186
```

错误码 **2034 = `CR_INVALID_PARAMETER_NO`**，英文串 `Invalid parameter number` 由 libmysqlclient 自带。

关键点：失败发生在 **连库阶段**（`mysql_real_connect` 内部），**一条 SQL 都没发出去**（`mysql_query` 断点一次未命中）。

### 2.2 客户端库里的缺陷

反汇编 `/usr/lib64/mysql/libmysqlclient.so.18`（Tencent `mysql-8.0.22` 包，源码基线是 `mysql-5.6.45` 的混合构建）：

```asm
mysql_options4():
  cmp    $0x21,%esi        ; option 必须 == 0x21 (33 = MYSQL_OPT_CONNECT_ATTR_ADD)
  jne    <报 2034>
  ...
  mov    -0x88(%rbp),%rdx  ; 本次属性长度
  add    0x88(%rax),%rdx   ; + 已累计长度
  cmp    $0x10000,%rdx     ; 超过 64KB 即判非法
  ja     <报 2034>        ; client.c:4795
```

即：客户端在建立连接时会依次注册 5 条 connect attribute（发给服务端的附加元数据）：

| 顺序 | key | value | 结果 |
|------|-----|-------|------|
| 1 | `_client_name` | `libmysql` | 通过 |
| 2 | `_client_version` | `5.6.45` | **2034** |
| 3 | `_os` | `Linux` | **2034** |
| 4 | `_platform` | `x86_64` | **2034** |
| 5 | `_pid` | `<pid>` | **2034** |

第 1 次注册成功后，存放「已累计长度」的字段（`mysql->options.extension + 0x88`）里留下的是**指针级垃圾值**（实测 `140737344632417` ≈ 140 TB），于是第 2 次起长度校验 `本次长度 + 140TB > 64KB` 恒成立 → 报 2034 → `mysql_real_connect` 失败 → 工具取不到索引元数据。

### 2.3 结论

**这是该机器上 libmysqlclient 自身的缺陷**（混合构建里 connect-attribute 的长度记账与结构体字段语义不一致），与业务侧任何配置无关。表现为「连不上库」，但错误串被翻译成了 `Invalid parameter number`，极易被误判成 SQL 或账号问题——本次排查前半程正是被这一点带偏。

---

## 3. 修法

### 3.1 采纳方案：`LD_PRELOAD` 短路 connect-attribute 注册

connect attributes 只是随连接发给服务端的**附加元数据**（服务端在 `performance_schema.session_connect_attrs` 里能看到），**服务端不强制要求**。因此让客户端「不注册任何 connect attribute」即可：

- 不注册 → 累计长度字段保持 0 → 长度校验恒成立 → 连接正常；
- 不注册 → 不发送 connect-attributes 载荷 → 不会因长度错乱产生畸形报文。

补丁实现（`scripts/sqladvisor/libsqladvisor_connect_attrs_fix.c`）：拦截导出的 `mysql_options4`，当 `option == 33 (MYSQL_OPT_CONNECT_ATTR_ADD)` 时直接返回成功，其余选项原样透传。

落位方式：`/opt/archery/bin/sqladvisor` 换成一层 wrapper，真二进制保留为 `sqladvisor.real`：

```bash
#!/bin/bash
export LD_PRELOAD=/opt/archery/lib/libsqladvisor_connect_attrs_fix.so
exec /opt/archery/bin/sqladvisor.real "$@"
```

- `LD_PRELOAD` 只对该进程生效，不影响平台其它进程；
- 不动系统包、不改平台代码、不需要重启服务；
- 回滚 = 还原原二进制并删除 wrapper 与 .so。

### 3.2 已试过并否决的其它方案

| 方案 | 实测结果 | 否决理由 |
|------|----------|----------|
| 换用 `libmysqlclient.so.18.0.0`（机器上另一份旧库） | rc=139 SIGSEGV | 与工具编译时的 MYSQL 结构体 ABI 不匹配，直接崩 |
| `LD_PRELOAD` 官方 8.0.22 客户端 `libmysqlclient.so.21` | 报错一字不变 | 工具引用的是 `libmysqlclient_18` 版本符号，与 `libmysqlclient_21` 不匹配，预加载不生效 |
| 直接改系统库 / 重编 SQLAdvisor 二进制 | — | 前者动系统包、后者机器上没有 `/opt/SQLAdvisor` 源码，均不采纳 |
| 平台侧改用 SOAR 兜底 | SOAR 在本机可用（无 mysqlclient 依赖） | 属另一条产品线（在线分析需连测试实例），与本工单「修好 SQLAdvisor」不同，且不解决根因；留作备选 |

---

## 4. 验证

### 4.1 环境（134 dev 真跑）

环境：134 dev（`/opt/archery/prod`），工具 `/opt/archery/bin/sqladvisor`，目标 127.0.0.1:3306（MySQL 8.0.22），实例「测试 MySQL 8.0」，库 `archery_prod`。

### 4.1 工具层 A/B 对照（同一条 SQL、同一个目标）

| 场景 | 结果 |
|------|------|
| 原始二进制（基线） | 第3步 `Invalid parameter number`，rc=**255** |
| 打补丁后（wrapper + .so） | 第1步→第5步完整跑完，rc=**0**；实测执行了 `show index from sql_instance`、`show table status like 'sql_instance'`、选择度统计 `select count(*) from (...)` 等取元数据语句 |

### 4.2 平台端到端（走 Archery 自身的 `optimize_sqladvisor` 视图路径）

以平台真实调用链（`optimize_sqladvisor` 视图 → `SQLAdvisor` 插件 → 真实实例 + 真实库 + 真实 SQL）：

| 形态 | 平台返回 |
|------|----------|
| wrapper + 补丁 | `status=0`，data 内含完整报告：`show index from sql_instance` / `show table status like 'sql_instance'` / 选择度统计 / `第5步: SQLAdvisor结束!` |
| 绕开 wrapper 直跑原始二进制 | rc=255，`第3步：SQLAdvisor结束！错误日志:Invalid parameter number` |

### 4.3 补丁无副作用对照

| 场景 | 原始二进制 | 打补丁后 |
|------|-----------|----------|
| 不传库名（`-d` 缺省） | rc=255，仅 1 行输出 | rc=255，仅 1 行输出（**一致**） |

⇒ 补丁只影响 connect-attribute 注册这一条路径，其余行为前后完全一致。

### 4.4 安装 / 校验 / 回滚全流程演练

| 动作 | 结果 |
|------|------|
| `install` | 生成 `.so`、备份原二进制到 `_bak_sqladvisor_fix_<时间戳>/sqladvisor.orig`、装上 wrapper；smoke 自检通过（故意连不通的端口，期望报 `Can't connect to MySQL server on '127.0.0.1' (111)` 而非 `Invalid parameter number`） |
| `verify` | 正确识别当前形态与补丁库状态 |
| `rollback` | 还原原二进制、删除 `.so`；随后 `verify` 正确判定「补丁未生效」 |
| 再次 `install` | 幂等，正常生效 |

当前状态：**134 dev 已安装补丁并保持生效**。

### 4.5 110 prod 上线记录（2026-12-24 14:55，已获授权）

上线范围：**只装补丁，不改平台代码**。

| 项 | 实际结果 |
|----|----------|
| 落位 | `/opt/archery/bin/sqladvisor` = wrapper（652 B）；真二进制 `/opt/archery/bin/sqladvisor.real`（455184 B）；补丁库 `/opt/archery/lib/libsqladvisor_connect_attrs_fix.so`（8104 B）；三者属主 `archery:archery` |
| 回滚保险 | 原二进制备份于 `/opt/archery/bin/_bak_sqladvisor_fix_20261224_145556/sqladvisor.orig`，md5 `e481a3ba669880d45a4c7e56f325d92e` 与 `sqladvisor.real` **逐字节一致** |
| 服务 | `archery-v114-gunicorn` / `archery-v114-qcluster` **未重启**仍 active（工具每次请求现 spawn，改磁盘文件即时生效） |
| smoke 自检 | 期望「连不上」而非 `Invalid parameter number` ⇒ 通过 |
| 平台端到端 | 走 `optimize_sqladvisor` 视图路径（真实实例 `prod core for etc慢日志` = 172.20.2.205:3306，真实库 `hly_accesscard`）⇒ 返回完整报告，含 `show index from …`；**不再出现** `Invalid parameter number` |
| A/B 对照 | 同一实例、同一库、同一张真表：wrapper+补丁 **rc=0**（实测 `show index` / `show table status` / 选择度：表 48472 行、选择度 18）；原始二进制 **rc=255 + `Invalid parameter number`** |
| 只读性 | 全程仅执行 `SHOW INDEX` / `SHOW TABLE STATUS` / `SELECT count(*)`；未写入、未删除任何库表 |
| 临时物 | 本次 `/tmp` 临时文件已清理 |

补充事实（与本工单根因无关，另记）：目标实例上 `hly_accesscard` 库中 **不存在** `accesscard_consume_summarly` 这张表
（`information_schema` 查无此表；同系列真实表名带下划线前缀，如 `____accesscard_consumetally_new`）。
因此对该 SQL 求建议时，工具会如实回报 `Table 'hly_accesscard.accesscard_consume_summarly' doesn't exist` ——
这属于**表名/库名问题**，与本次修掉的客户端库缺陷是两回事。


---

## 5. 影响与边界

- **不再发送 connect attributes**：服务端 `performance_schema.session_connect_attrs` 里看不到该工具连接的 `client_name/client_version/os`；仅影响 SQLAdvisor 进程发出的连接，其它客户端不受影响。
- 补丁是**用户态库注入**，不改任何系统文件、不改平台代码、不改数据库。
- 若目标机器上的 libmysqlclient 换了版本（`mysql_options4` 的 option 取值不再是 33），补丁需同步调整对应常量。

## 6. 回滚

```bash
# 还原原二进制、删除 wrapper 与补丁库
bash scripts/sqladvisor/install_sqladvisor_fix.sh rollback
```

## 7. 遗留

- **110 prod 已上线补丁**（2026-12-24 14:55），平台代码未改、服务未重启。
- `mysql_options4` 只接受 `option == 33`、其余选项一律报 2034，说明该客户端库的 `mysql_options4` 已被改造成只服务 connect-attribute 的私有函数；同一库若被其它程序以通用 options 语义调用，会以同样方式失败——本工单范围外，但值得在该机器上留意。
- 若将来 libmysqlclient 换版本（`MYSQL_OPT_CONNECT_ATTR_ADD` 不再等于 33），补丁需同步调整 `CONNECT_ATTR_ADD_OPTION` 常量；平台侧未做「补丁是否生效」的提示（按上线范围约定，平台代码不动）。

