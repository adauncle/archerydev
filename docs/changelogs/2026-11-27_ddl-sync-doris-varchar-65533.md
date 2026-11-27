# DDL 跨库同步 → Doris：varchar()/char() 列统一转 varchar(65533)

> **日期**：2026-11-27
> **性质**：Doris 路线**唯一**的行为变更；MySQL 历史库路线**一行都不改**
> **产品负责人需求**（原话）：
> 「DDL跨库同步倒doris，增加一个需求：要求源工单增加字段 是varchar() 和char() 类型的，
> 统一生成doris镜像工单为varchar(65533)。仅限同步到doris是这个需求，其他不变」

## 1. 需求拆解

源工单里的 `ALTER TABLE ... ADD COLUMN`，如果新增列的类型是 `varchar(n)` 或 `char(n)`，
生成到 Doris 的**镜像工单**里，这个列的类型统一写成 `varchar(65533)`。

| 项 | 值 |
|---|---|
| 生效范围 | **仅 Doris 目标库**（`pair.target_instance.db_type == "doris"`） |
| 生效语句 | 仅 `ALTER TABLE ... ADD COLUMN`（Doris 分支只放行 ADD COLUMN / DELETE） |
| 改写结果 | `varchar(n)` → `varchar(65533)`；`char(n)` → `varchar(65533)` |
| 不生效 | MySQL→MySQL 历史库路线（**零改动**）、DELETE 分支、源库本身 |

`65533` = Doris 的 VARCHAR 最大长度（**字节**）。utf8mb4 下一个字符最多 4 字节，
所以实际能存约 16383 个字符 —— 相对源库的 `varchar(n)` 是**放宽**，不会截断源数据。

### 1.1 为什么是 65533 —— 生产 ODS 库本来就是这么建的

110 prod 只读实测（2026-11-27，抽样 15 张 ods 表）：

| 项 | 实测值 |
|---|---|
| ods 库表数 | 334 |
| 抽样的 varchar 列 | **93 个，长度全部 = 65533** |
| 抽样的 char 列 | **0 个** |

⇒ **生产 ODS 库的字符列统一就是 `varchar(65533)`**（Doris 侧没有 char 列）。

而现在的同步逻辑是把源库列定义**原样**搬过去（源库 `varchar(128)` → Doris `varchar(128)`），
跟 ODS 库既有列的形态**不一致**。本需求就是把新建列拉回跟既有列一致的口径 ——
不是拍脑袋定一个数，是**对齐 ODS 库自己已经在用的形态**。

历史镜像工单里能看到这个不一致的实证（38 个镜像工单里含 varchar/char 的 ADD COLUMN 共 52 条），
其中 Doris 路线的如：

```
wf#5125  ALTER TABLE `ods_accard_accesscard_vehicle_change_di`
         ADD COLUMN license_owner_name VARCHAR(128) DEFAULT NULL COMMENT '行驶证所有人（正本）', ...
```

⇒ ODS 表里那一列建成了 `varchar(128)`，而同一张表既有的列全是 `varchar(65533)`。
本需求上线后，新加的列就统一是 65533 了。

> 已有列**不回溯改写**（改既有列需要 `MODIFY COLUMN`，Doris 上是 schema change，
> 风险和影响面都远超本需求范围）。

## 2. 为什么 char 也要转成 varchar

MySQL 的 `CHAR(n)` 是**定长补空格**语义，Doris 的 `CHAR` 语义不同（且 Doris 的
CHAR 本身就是定长补空格）。两边语义不一致时，同一份数据在源库和 ODS 里的
`CHAR` 列取值可能不同（尾部空格）。统一落成 `varchar(65533)` 后：

- Doris 侧不补空格 → 存的是**源库真实值**
- 长度上限放大 → 源库后来 `ALTER` 放宽长度时不需要再改 ODS 表

代价：源库 `char(n)` 里的尾部空格在 Doris 侧会保留（不再被补齐/截断），
这是**忠实于源值**的表现，不是数据丢失。

## 3. 实现

### 3.1 改动位置

`sql/extensions/ddl_sync/services/sync_trigger.py` → `_to_doris_add_column()`

选这里的理由：这是**唯一**做「MySQL 列定义 → Doris 列定义」改写的地方，
Doris 分支 `_sync_doris_pair()` 生成镜像工单 SQL 时必经它。
MySQL 分支走的是 `_apply_transform_rule()`，**不经过这个函数** ⇒ MySQL 路线天然零影响。

### 3.2 改写规则

```
列定义 = <列名> <类型> [NOT NULL] [DEFAULT ...] [COMMENT ...] [AFTER col]

匹配:  ^(?P<head>\s*(?:`[^`]+`|[A-Za-z_][\w$]*)\s+)(?P<type>VARCHAR|CHAR)\s*\(\s*\d+\s*\)(?P<tail>.*)$
改写:  <head>VARCHAR(65533)<tail>
```

| 要点 | 说明 |
|---|---|
| 只认**段首**的列名+类型 | `COMMENT 'varchar(10)'` / `DEFAULT 'char(1)'` 里的字样**不会被碰** |
| 只认 `VARCHAR` / `CHAR` | `DECIMAL(10,2)` / `ENUM(...)` / `TEXT` / `BINARY(16)` / `VARBINARY(16)` / `DATETIME` 一律不动 |
| 大小写不敏感 | `varchar(64)` / `VARCHAR(64)` / `Char(10)` 都改 |
| 长度可有空格 | `varchar ( 64 )` 也改 |
| `CHAR(n) BINARY` | `BINARY` 是 MySQL 的 CHAR/VARCHAR 属性（定长转变长），Doris 没有 ⇒ 一并剥掉 |
| 多列 ADD COLUMN | 逗号分段后**每段**各自判定（`ADD COLUMN a int, b varchar(10)` → 只改 b） |

### 3.3 转换说明写进日志

镜像工单的转换 note 会带上「`varchar(64)` → `varchar(65533)`」，
DBA 在详情页/日志里能看到这次改写，不至于对着源工单和镜像工单对不上而怀疑系统。

## 4. 边界（明确不改的东西）

| 项 | 说明 |
|---|---|
| MySQL→MySQL 路线 | `_to_doris_add_column()` 不在 MySQL 分支的调用链上 ⇒ **零影响** |
| 已有 Doris 表的存量列 | **不改**。本需求只作用于「源工单新增列」生成的镜像工单，不去动已存在的列 |
| 历史镜像工单 | **不回溯改写**。已经生成的 34 个镜像工单 SQL 保持原样 |
| `char` / `varchar` 以外的类型 | 一律不动 |
| `CHARACTER SET` / `COLLATE` 列属性 | **本次不动**（既有的已知缺口：Doris 不认，详见 §7） |

## 5. 影响面

- 新生成的 Doris 镜像工单：只要源工单的 ADD COLUMN 里有 `varchar(n)` / `char(n)`，
  镜像工单里该列变成 `varchar(65533)`。
- 不新增任何库/表/字段；纯代码 + 纯行为变更。
- 现有 13 个 Doris 库对（Phase 3 新建的 11 个仍 disabled）行为口径一致。

## 6. 验证

### 6.1 单元测试：25 项新增，全绿

`tests/test_ddl_sync_doris_varchar_widen.py`（新增 25 项）

| 块 | 覆盖 | 结果 |
|---|---|---|
| 改写规则 | varchar / char / 大小写 / `varchar ( 64 )` 带空格 / 保留 NOT NULL·DEFAULT·COMMENT·AFTER / **不误伤** `COMMENT 'varchar(10)'` 与 `DEFAULT 'char(1)'` / **不动** INT·DECIMAL·TEXT·DATETIME·BINARY·VARBINARY·ENUM·JSON·FLOAT / varchar 无长度不动 / 已 65533 幂等 / `CHAR(n) BINARY` 剥 BINARY / 列名就叫 `char`·`varchar` / 不带反引号的列名 | 17/17 PASS |
| 叠加既有逻辑 | 与 ALGORITHM/LOCK/CHARSET 剥离叠加 / DECIMAL 逗号 / 多列 ADD COLUMN 只改 varchar 那列 / note 同时说明「剥了什么」和「放大了什么」 | 5/5 PASS |
| handler 端到端 | Doris 目标 + varchar → 镜像 SQL `VARCHAR(65533)` / Doris 目标 + char → `VARCHAR(65533)` / **MySQL 目标 → 镜像 SQL 仍是 `VARCHAR(64)`** / DELETE 分支不受影响 | 4/4 PASS |

### 6.2 全量回归：零回归

| 范围 | 结果 |
|---|---|
| `tests/` -k "ddl_sync" | **198 passed**（既有 173 + 新增 25） |
| 全仓 `tests/`（`--deselect tests/test_sql_inspect_tasks.py`） | **648 passed / 7 failed** —— 失败的 7 条全是**钉钉 OA 线的既有夹具 bug**（`ext_group_dingtalk_auditor` 外键 1452），与本次改动无关，失败集合与改动前**完全一致**（改动前 623 passed / 7 failed，623 + 25 = 648 吻合） |

### 6.3 134 dev 端到端真跑：17/17 全绿

`scripts/_phase4_drill_134dev.py` —— 真造源工单、真过审、走平台自己的 post_save 信号、
**把镜像工单的 SQL 真的执行到 134 dev 的 Doris**，再用 `DESC` 读回列类型。

| 段 | 内容 | 结果 |
|---|---|---|
| S1 | **Doris 能力验证**：真实 `ALTER TABLE ... ADD COLUMN c_direct VARCHAR(65533)` → 成功，`DESC` 回读 = `varchar(65533)` | 2/2 PASS |
| S2 | **A/B 对照**（同一份源工单 SQL）：<br>· 改前（把放大函数摘掉）→ 镜像 SQL `VARCHAR(64)` → **真执行到 Doris** → 列类型 `varchar(64)`<br>· 改后 → 镜像 SQL `VARCHAR(65533)` → **真执行到 Doris** → 列类型 `varchar(65533)`<br>· char 列 → 镜像 SQL `VARCHAR(65533)` → **真执行** → 列类型 `varchar(65533)`<br>· INT 列 → 镜像 SQL 原样，不被放大 | 7/7 PASS |
| S3 | **MySQL→MySQL 路线零影响**：镜像 SQL 保持 `VARCHAR(64)`，且表名**没做** Doris 映射 | 2/2 PASS |
| S4 | 清理：演练工单 10 条 / 2 个演练库对 / 演练组 / Doris 演练表 `ods_p4drill_t1_df`（只删本次自建的这张）；临时禁用的既有库对**原样恢复**；工单·镜像·history·库对·清单行 **5 项计数全部回基线** | 6/6 PASS |
| | **合计** | **17/17 PASS** |

> **A/B 对照是这次最硬的证据**：不是「生成的 SQL 看起来对」，
> 而是「两条 SQL 分别在 Doris 里真执行了一遍，`DESC` 读回的列类型确实一个是 64、一个是 65533」
> —— 因果可证，不是推测。
>
> 134 dev 的 Doris 版本号报 `5.7.99`（Doris 对 MySQL 协议的伪装），生产同款。

## 7. 已知缺口（本次不修）

MySQL 列定义里的 `CHARACTER SET utf8mb4` / `COLLATE utf8mb4_bin`（**空格分隔**写法）
Doris 不支持，现有的 `_MYSQL_ONLY_PART_PATTERNS` 只匹配 `CHARSET=x` / `COLLATE=x`
（**带等号**）这两种写法 ⇒ 带空格的写法目前不会被剥离，Doris 侧会语法错。

这是**既有缺口**（不是本需求引入的），且与 varchar/char 类型改写无关，
本次不扩大范围去修。单独记录待后续处理。

## 8. 110 prod 上线记录

**上线时间**：2026-11-27 16:24:22 · **授权**：产品负责人当轮明确同意
**性质**：只改 1 个 Python 文件 —— 不改数据库结构、不动任何业务库表、不改 MySQL 历史库路线

### 8.1 五步执行记录

| 步 | 动作 | 结果 |
|---|---|---|
| ① | scp `sync_trigger.py` 到 110 prod 应用目录 | md5 双向校验一致：`86ebc23a51db67ade9a53faba901732f`；属主 `archery:archery`、664 |
| ② | 备份原文件 | `_bak_doris_sync_p4_20261127/sync_trigger.py.bak`，md5 `dad44b10fb88f2f1e65fc71cd516582b`（= 上线前线上文件的 md5） |
| ③ | 同时重启 `archery-v114-gunicorn` + `archery-v114-qcluster` | 16:24:22 重启 → 16:24:50 两个服务均 `active` |
| ④ | 复验（见 §8.2） | **17/17 PASS** |
| ⑤ | 清理 | 110 prod `/tmp` 无本次残留（全程 echo 管道，未传任何文件）；回滚锚点 `_bak_doris_sync_p4_20261127/` **保留** |

### 8.2 生产复验（17/17 PASS）

| 段 | 判据 | 结果 |
|---|---|---|
| 1 | **生产上实际加载的代码**的 Doris 分支改写：`VARCHAR(64)`→`VARCHAR(65533)`；`char(10)`→`VARCHAR(65533)`；`varchar ( 64 )`→`VARCHAR(65533)`；`COMMENT 'varchar(10)'` **不被误改**；`DECIMAL(10,2)` / `TEXT` / `INT` 原样 | 8/8 PASS |
| 2 | **MySQL 历史库路线零影响**：生产上 `_apply_transform_rule()` 处理 `VARCHAR(64)` / `char(10)` 都**原样保留**，不含 65533 | 2/2 PASS |
| 3 | **部署零副作用**：工单最新一条 `16:05:27`、同步 history 最新 `11:43:09`、操作日志最新 `11:43:03` —— **全部早于部署时刻 16:24:22** ⇒ 部署后没产生任何新数据；库对 32 / 清单行 1827 未动 | 5/5 PASS |
| 4 | **gunicorn 真实 HTTP**：库对列表页 302、查询页 302（跳登录页 = 路由与 gunicorn 都活着，非 5xx） | 2/2 PASS |

> **第 3 段是本次最关键的部署证据**：计数不能证明「没动过」——
> 上线前 4 天（11/23 → 11/27）生产自然产生了 29 条工单 / 21 条同步记录 / 3 条操作日志，
> 拿 11/23 的旧基线比会误判成「数据被改了」。
> 用**时间戳**比才准：最新一条数据都早于部署时刻 ⇒ 部署没写任何业务数据。

### 8.3 回滚方式

```bash
# 110 prod 回滚 (文件回退 + 重启两个服务)
cp /dbdata/archery_v114_c9236a0/_bak_doris_sync_p4_20261127/sync_trigger.py.bak \
   /dbdata/archery_v114_c9236a0/sql/extensions/ddl_sync/services/sync_trigger.py
chown archery:archery /dbdata/archery_v114_c9236a0/sql/extensions/ddl_sync/services/sync_trigger.py
chmod 664 /dbdata/archery_v114_c9236a0/sql/extensions/ddl_sync/services/sync_trigger.py
systemctl restart archery-v114-gunicorn && systemctl restart archery-v114-qcluster
```

回滚后行为回到 11/23 的状态（varchar/char 原样同步到 Doris）。
**注意**：已经按新口径生成的镜像工单**不会**被回滚改回去（工单 SQL 是快照），
但它们也还没被执行 —— DBA 在页面上看到不对可以直接终止。

## 9. 本轮踩坑（都是脚本/断言问题，**产品代码零改动**）

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | 勘查脚本卡 5 分钟无输出 | `HOST="root@172.20.2.110"` 又拼一次 `root@%s` → `root@root@...`，ssh 一直重试 DNS | `HOST` 只写 IP（本项目第 2 次踩同一个坑） |
| 2 | 生产勘查跑了 15 分钟没回 | Doris 的 `information_schema.TABLES/COLUMNS` 在 334 张表上极慢 | 改用 `SHOW TABLES` + 抽样 `DESC`；**Doris 上排查元数据别扫 information_schema** |
| 3 | 演练建表报「表已存在」 | `SHOW CREATE TABLE` 返回的表名**不带库名前缀**，按固定字符串替换没匹配上 | 用正则替换 `CREATE TABLE` 后的表名整段 |
| 4 | S3 取到的镜像工单 SQL 是 Doris 那条 | 两个演练库对**同源**（源实例+源库相同），一份源工单同时命中两条路线 ⇒ 产出两个**同名**镜像工单 | MySQL 路线改用另一个 MySQL 实例 + 真实表名，并把 dev 上既有的同源库对临时禁用（收尾恢复） |
| 5 | S4 报「not enough arguments for format string」 | `"残留 %s" % rows`，`rows` 是**元组** ⇒ Python 把整个元组当参数 | 改成 `"残留 %s" % (rows,)` |
| 6 | 远端脚本 `AssertionError: CODE 里不能出现单引号` | 远端代码被包在单引号里 `echo` 过去，测试用例里写了 `COMMENT 'varchar(10)'` | 用 `Q = chr(39)` 拼出来（项目老坑，第 N 次） |
| 7 | 复验报 `FieldError: Cannot resolve keyword 'created_at'` | `SqlWorkflow` 的时间字段叫 **`create_time`**，不叫 `created_at`（`DdlSyncHistory`/`DdlSyncAuditLog` 才是 `created_at`） | 按模型分别传字段名 |
| 8 | 复验报 `localtime() cannot be applied to a naive datetime` | 生产 `USE_TZ=False`，存的是 naive datetime | `timezone.is_aware(dt)` 判断后再 `localtime()` |
| 9 | 复验拿 11/23 的旧基线比，误判「工单数变了」 | 生产 4 天里自然产生了 29 条工单 / 21 条 history / 3 条操作日志，**跟本次改动无关** | 改用**部署时刻前后对比**（最新数据时间戳 vs 部署时刻），计数只当参考 |

## 10. 关联文件

- `sql/extensions/ddl_sync/services/sync_trigger.py` —— `_widen_varchar_to_doris_max()`（新增）、
  `_to_doris_add_column()`（改写接入点）
- `tests/test_ddl_sync_doris_varchar_widen.py` —— 本次新增单测（25 项）
- `scripts/_phase4_drill_134dev.py` —— 134 dev 端到端真跑演练（17 项断言，含 A/B 对照）
- `scripts/_phase4_prod_verify.py` —— 110 prod 只读复验（17 项断言，含部署前后时间戳对比）
- `scripts/_phase4_probe_doris_varchar.py` —— 110 prod 只读勘查（Doris 版本 / varchar 分布 / 影响面）
- `docs/changelogs/2026-11-27_ddl-sync-doris-varchar-65533.md` —— 本文件
