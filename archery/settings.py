# -*- coding: UTF-8 -*-


# Build paths inside the project like this: os.path.join(BASE_DIR, ...)
import os
from typing import List
from datetime import timedelta
import environ
import requests
import logging

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

environ.Env.read_env(os.path.join(BASE_DIR, ".env"))
env = environ.Env(
    DEBUG=(bool, False),
    ALLOWED_HOSTS=(list, ["*"]),
    SECRET_KEY=(
        str,
        "",
    ),  # 参考 https://docs.djangoproject.com/zh-hans/4.0/ref/settings/#secret-key
    DATABASE_URL=(str, "mysql://root:@127.0.0.1:3306/archery"),
    CACHE_URL=(str, "redis://127.0.0.1:6379/0"),
    # 系统外部认证目前支持LDAP、OIDC、DINGDING三种，认证方式只能启用其中一种，如果启用多个，实际生效的只有一个，优先级LDAP > DINGDING > OIDC
    ENABLE_LDAP=(bool, False),
    ENABLE_OIDC=(bool, False),
    ENABLE_DINGDING=(
        bool,
        False,
    ),  # 钉钉认证方式参考文档：https://open.dingtalk.com/document/orgapp/tutorial-obtaining-user-personal-information
    AUTH_LDAP_ALWAYS_UPDATE_USER=(bool, True),
    AUTH_LDAP_USER_ATTR_MAP=(
        dict,
        {"username": "cn", "display": "displayname", "email": "mail"},
    ),
    OIDC_USER_ATTR_MAP=(
        dict,
        {"username": "preferred_username", "display": "name", "email": "email"},
    ),
    Q_CLUISTER_SYNC=(bool, False),  # qcluster 同步模式, debug 时可以调整为 True
    # CSRF_TRUSTED_ORIGINS=subdomain.example.com,subdomain.example2.com subdomain.example.com
    CSRF_TRUSTED_ORIGINS=(list, []),
    ENABLED_ENGINES=(
        list,
        [
            "mysql",
            "clickhouse",
            "goinception",
            "mssql",
            "redis",
            "pgsql",
            "oracle",
            "mongo",
            "phoenix",
            "odps",
            "cassandra",
            "doris",
            "elasticsearch",
            "opensearch",
            "memcached",
            "tdengine",
        ],
    ),
    ENABLED_NOTIFIERS=(
        list,
        [
            "sql.notify:DingdingWebhookNotifier",
            "sql.notify:DingdingPersonNotifier",
            "sql.notify:FeishuWebhookNotifier",
            "sql.notify:FeishuPersonNotifier",
            "sql.notify:QywxWebhookNotifier",
            "sql.notify:QywxToUserNotifier",
            "sql.notify:MailNotifier",
            "sql.notify:GenericWebhookNotifier",
        ],
    ),
    CURRENT_AUDITOR=(str, "sql.utils.workflow_audit:AuditV2"),
    PASSWORD_MIXIN_PATH=(str, "sql.plugins.password:DummyMixin"),
)

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = env("SECRET_KEY")

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = env("DEBUG")

ALLOWED_HOSTS = env("ALLOWED_HOSTS")

# https://docs.djangoproject.com/en/4.0/ref/settings/#csrf-trusted-origins
CSRF_TRUSTED_ORIGINS = env("CSRF_TRUSTED_ORIGINS")
# CSRF 失败时的处理: 只接管 Django admin 的登录表单(重复提交导致的 403),
# 其余路径沿用 Django 默认行为。详见 docs/changelogs/2026-12-17_admin-login-csrf-duplicate-submit.md
CSRF_FAILURE_VIEW = "common.views.csrf_failure"

# 解决nginx部署跳转404
USE_X_FORWARDED_HOST = True

# 请求限制
DATA_UPLOAD_MAX_MEMORY_SIZE = 15728640

AVAILABLE_ENGINES = {
    "mysql": {"path": "sql.engines.mysql:MysqlEngine"},
    "cassandra": {"path": "sql.engines.cassandra:CassandraEngine"},
    "clickhouse": {"path": "sql.engines.clickhouse:ClickHouseEngine"},
    "goinception": {"path": "sql.engines.goinception:GoInceptionEngine"},
    "mssql": {"path": "sql.engines.mssql:MssqlEngine"},
    "redis": {"path": "sql.engines.redis:RedisEngine"},
    "pgsql": {"path": "sql.engines.pgsql:PgSQLEngine"},
    "oracle": {"path": "sql.engines.oracle:OracleEngine"},
    "mongo": {"path": "sql.engines.mongo:MongoEngine"},
    "phoenix": {"path": "sql.engines.phoenix:PhoenixEngine"},
    "odps": {"path": "sql.engines.odps:ODPSEngine"},
    "doris": {"path": "sql.engines.doris:DorisEngine"},
    "elasticsearch": {"path": "sql.engines.elasticsearch:ElasticsearchEngine"},
    "opensearch": {"path": "sql.engines.elasticsearch:OpenSearchEngine"},
    "memcached": {"path": "sql.engines.memcached:MemcachedEngine"},
    "tdengine": {"path": "sql.engines.tdengine:TDengineEngine"},
}

ENABLED_NOTIFIERS = env("ENABLED_NOTIFIERS")

ENABLED_ENGINES = env("ENABLED_ENGINES")

CURRENT_AUDITOR = env("CURRENT_AUDITOR")

PASSWORD_MIXIN_PATH = env("PASSWORD_MIXIN_PATH")

# Application definition
INSTALLED_APPS = (
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_q",
    "sql",
    "sql_api",
    "common",
    "rest_framework",
    "django_filters",
    "drf_spectacular",
)

MIDDLEWARE = (
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django.middleware.gzip.GZipMiddleware",
    "common.middleware.check_login_middleware.CheckLoginMiddleware",
    "common.middleware.exception_logging_middleware.ExceptionLoggingMiddleware",
)

ROOT_URLCONF = "archery.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [os.path.join(BASE_DIR, "common/templates")],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "common.utils.global_info.global_info",
            ],
        },
    },
]

WSGI_APPLICATION = "archery.wsgi.application"

# Internationalization
LANGUAGE_CODE = "zh-hans"

TIME_ZONE = "Asia/Shanghai"

USE_I18N = True

USE_TZ = False

# 时间格式化
USE_L10N = False
DATETIME_FORMAT = "Y-m-d H:i:s"
DATE_FORMAT = "Y-m-d"

# Static files (CSS, JavaScript, Images)
STATIC_URL = "/static/"
STATIC_ROOT = os.path.join(BASE_DIR, "static")
STATICFILES_DIRS = [
    os.path.join(BASE_DIR, "common/static"),
]
# 上游用的是 ForgivingManifestStaticFilesStorage，但里面 sql-formatter 等文件有重复
# 路径冲突，collectstatic 时 manifest 静默失败，whitenoise 找不到文件 → 302 跳登录。
# 改用 whitenoise 推荐的 CompressedStaticFilesStorage（带 gzip 压缩，不需手动维护 manifest）。
STATICFILES_STORAGE = "whitenoise.storage.CompressedStaticFilesStorage"

# 扩展django admin里users字段用到，指定了sql/models.py里的class users
AUTH_USER_MODEL = "sql.Users"

# 密码校验
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {
            "min_length": 9,
        },
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

############### 以下部分需要用户根据自己环境自行修改 ###################

# SESSION 设置
SESSION_COOKIE_AGE = 60 * 300  # 300分钟
SESSION_SAVE_EVERY_REQUEST = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = True  # 关闭浏览器，则COOKIE失效

# 该项目本身的mysql数据库地址
DATABASES = {
    "default": {
        **env.db(),
        **{
            "DEFAULT_CHARSET": "utf8mb4",
            "CONN_MAX_AGE": 50,
            "OPTIONS": {
                "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
                "charset": "utf8mb4",
            },
            "TEST": {
                "NAME": "test_archery",
                "CHARSET": "utf8mb4",
            },
        },
    }
}

# Django-Q
Q_CLUSTER = {
    ## CUSTOM-MODIFIED: v0.9.2 (DBA-bug 35) Q_CLUSTER.name 改成 env 变量 @ 2026-10-12 @ mavis
    ## 关联: docs/changelogs/2026-10-12_v0.9.2-qcluster-cluster-name-split.md
    ## 业务: 10/12 17:23 阿达叔叔反馈 XLSX 导出 PermissionError, 错误信息路径是 134 dev 路径
    ##       134 dev 跟 110 prod 共用 MySQL, Q_CLUSTER.name 都写死 "archery", qcluster 抢 task
    ##       134 dev qcluster (跑了 3 天 1h) 抢到 110 prod 提的 task, 写 134 dev BASE_DIR 路径
    ##       /opt/archery/prod/ 父目录是 root 拥有, archery 没写权限 → PermissionError
    ## 修法: name 走 env 变量, 110 prod .env 设 Q_CLUSTER_NAME=110prod, 134 dev .env 设 Q_CLUSTER_NAME=134dev
    ##       + service ExecStart 加 --cluster <name> 强制覆盖 settings
    ##       实战 134 dev 跟 110 prod 不再抢 task, 各自跑自己的 cluster
    "name": env("Q_CLUSTER_NAME", default="archery"),
    "workers": env("Q_CLUISTER_WORKERS", default=4),
    "recycle": 500,
    "timeout": env("Q_CLUISTER_TIMEOUT", default=60),
    "compress": True,
    "cpu_affinity": 1,
    "save_limit": 0,
    "queue_limit": 50,
    "label": "Django Q",
    "django_redis": "default",
    "sync": env("Q_CLUISTER_SYNC"),  # 本地调试可以修改为True，使用同步模式
}

# 缓存配置
CACHES = {
    "default": env.cache(),
}

# https://docs.djangoproject.com/en/3.2/ref/settings/#std-setting-DEFAULT_AUTO_FIELD
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"

# API Framework
REST_FRAMEWORK = {
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_RENDERER_CLASSES": ("rest_framework.renderers.JSONRenderer",),
    # 鉴权
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ),
    # 权限
    "DEFAULT_PERMISSION_CLASSES": ("sql_api.permissions.IsApiSystemAdmin",),
    # 限速（anon：未认证用户  user：认证用户）
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ),
    "DEFAULT_THROTTLE_RATES": {"anon": "120/min", "user": "600/min"},
    # 过滤
    "DEFAULT_FILTER_BACKENDS": ("django_filters.rest_framework.DjangoFilterBackend",),
    # 分页
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 5,
}

# Swagger UI
SPECTACULAR_SETTINGS = {
    "TITLE": "Archery API",
    "DESCRIPTION": "OpenAPI 3.0",
    "VERSION": "1.0.0",
}

# API Authentication
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(hours=4),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=3),
    "ALGORITHM": "HS256",
    "SIGNING_KEY": SECRET_KEY,
    "AUTH_HEADER_TYPES": ("Bearer",),
}

# OIDC
ENABLE_OIDC = env("ENABLE_OIDC", False)
if ENABLE_OIDC:
    INSTALLED_APPS += ("mozilla_django_oidc",)
    OIDC_USER_ATTR_MAP = env("OIDC_USER_ATTR_MAP")
    AUTHENTICATION_BACKENDS = (
        "common.authenticate.oidc_auth.OIDCAuthenticationBackend",
        "django.contrib.auth.backends.ModelBackend",
    )

    OIDC_RP_WELLKNOWN_URL = env(
        "OIDC_RP_WELLKNOWN_URL"
    )  # 例如 https://keycloak.example.com/realms/<your realm>/.well-known/openid-configuration
    OIDC_RP_CLIENT_ID = env("OIDC_RP_CLIENT_ID")
    OIDC_RP_CLIENT_SECRET = env("OIDC_RP_CLIENT_SECRET")

    response = requests.get(OIDC_RP_WELLKNOWN_URL)
    response.raise_for_status()
    config = response.json()
    OIDC_OP_AUTHORIZATION_ENDPOINT = config["authorization_endpoint"]
    OIDC_OP_TOKEN_ENDPOINT = config["token_endpoint"]
    OIDC_OP_USER_ENDPOINT = config["userinfo_endpoint"]
    OIDC_OP_JWKS_ENDPOINT = config["jwks_uri"]
    OIDC_OP_LOGOUT_ENDPOINT = config["end_session_endpoint"]

    OIDC_RP_SCOPES = env("OIDC_RP_SCOPES", default="openid profile email")
    OIDC_RP_SIGN_ALGO = env("OIDC_RP_SIGN_ALGO", default="RS256")

    LOGIN_REDIRECT_URL = "/"

# Dingding
ENABLE_DINGDING = env("ENABLE_DINGDING", False)
if ENABLE_DINGDING:
    INSTALLED_APPS += ("django_auth_dingding",)
    AUTHENTICATION_BACKENDS = (
        "common.authenticate.dingding_auth.DingdingAuthenticationBackend",
        "django.contrib.auth.backends.ModelBackend",
    )
    AUTH_DINGDING_AUTHENTICATION_CALLBACK_URL = env(
        "AUTH_DINGDING_AUTHENTICATION_CALLBACK_URL"
    )
    AUTH_DINGDING_APP_KEY = env("AUTH_DINGDING_APP_KEY")
    AUTH_DINGDING_APP_SECRET = env("AUTH_DINGDING_APP_SECRET")

# ===== 钉钉 OA 二次开发（内部定制，CUSTOM-MODIFIED 段） =====
## CUSTOM-MODIFIED: 钉钉 OA 二次开发 —— env 注入 + 特性开关 + 注册 app + 切换 auditor @ 2026-07-20 @ coder-agent
## 关联 changelog: docs/changelogs/2026-07-20_coder-dingtalk-oa-driver-integration.md
## 默认 False；开启需配合 .env 配置 + admin 维护 ApprovalFlow/Policy + archery/urls.py include
CUSTOM_DINGTALK_OA_ENABLED = env("CUSTOM_DINGTALK_OA_ENABLED", default=False)
CUSTOM_DINGTALK_OA_AUDITOR = env(
    "CUSTOM_DINGTALK_OA_AUDITOR",
    default="sql.extensions.audit_drivers.configurable_auditor:ConfigurableAuditor",
)
CUSTOM_DINGTALK_OA_RETRY_TIMES = env("CUSTOM_DINGTALK_OA_RETRY_TIMES", default=3)
CUSTOM_DINGTALK_OA_TIMEOUT_SECONDS = env("CUSTOM_DINGTALK_OA_TIMEOUT_SECONDS", default=10)
CUSTOM_DINGTALK_OA_RECONCILE_INTERVAL_MIN = env(
    "CUSTOM_DINGTALK_OA_RECONCILE_INTERVAL_MIN", default=5,
)
CUSTOM_DINGTALK_OA_RECONCILE_TIMEOUT_MIN = env(
    "CUSTOM_DINGTALK_OA_RECONCILE_TIMEOUT_MIN", default=30,
)
CUSTOM_DINGTALK_OA_FALLBACK_ENABLED = env(
    "CUSTOM_DINGTALK_OA_FALLBACK_ENABLED", default=True,
)
## 钉钉 OA 应用凭据（与 AUTH_DINGDING 登录应用**不同**）
DINGTALK_OA_APP_KEY = env("DINGTALK_OA_APP_KEY", default="")
DINGTALK_OA_APP_SECRET = env("DINGTALK_OA_APP_SECRET", default="")
DINGTALK_OA_AGENT_ID = env("DINGTALK_OA_AGENT_ID", default="")
## 钉钉 OA 回调加密
DINGTALK_OA_CALLBACK_TOKEN = env("DINGTALK_OA_CALLBACK_TOKEN", default="")
DINGTALK_OA_CALLBACK_AES_KEY = env("DINGTALK_OA_CALLBACK_AES_KEY", default="")
DINGTALK_OA_CALLBACK_RECEIVEID = env("DINGTALK_OA_CALLBACK_RECEIVEID", default="")
## DBA 群 webhook（fallback / 安全告警用）
DINGTALK_NOTIFY_WEBHOOK = env("DINGTALK_NOTIFY_WEBHOOK", default="")

if CUSTOM_DINGTALK_OA_ENABLED:
    INSTALLED_APPS += ("sql.extensions.dingtalk_oa.apps.DingtalkOaConfig",)
    ## CUSTOM-MODIFIED: 钉钉 OA 启用时切换 auditor 为 ConfigurableAuditor @ 2026-07-20 @ coder-agent
    CURRENT_AUDITOR = CUSTOM_DINGTALK_OA_AUDITOR

## CUSTOM-MODIFIED: gh-ost 无锁 DDL 二次开发 —— v0.3.0-alpha 灰度开关 @ 2026-08-05 @ mavis
## 关联设计: docs/designs/2026-08-05_gh-ost-product-design.html
## alpha 阶段默认 False；DBA 在 admin 灰度名单内后才允许启用 gh-ost
CUSTOM_GH_OST_ENABLED = env("CUSTOM_GH_OST_ENABLED", default=False)
## gh-ost 二进制绝对路径（systemd-run scope 内执行）
CUSTOM_GH_OST_BIN = env("CUSTOM_GH_OST_BIN", default="/usr/local/bin/gh-ost")
## 默认切表策略（immediate / low_traffic_window / manual）
CUSTOM_GH_OST_CUT_OVER_STRATEGY = env(
    "CUSTOM_GH_OST_CUT_OVER_STRATEGY", default="immediate",
)
## gh-ost 进度 stdout 日志保留路径（systemd-run journal 可读，但单独留一份方便排错）
CUSTOM_GH_OST_LOG_DIR = env(
    "CUSTOM_GH_OST_LOG_DIR", default="/var/log/archery/gh_ost",
)
## CUSTOM-MODIFIED: v0.3.0-beta 大表 DDL 防呆阈值 @ 2026-08-11 @ mavis
## 行数 ≥ 阈值 或 大小 ≥ 阈值 → detail 页面红色 alert + 立即执行 confirm
## 默认 10w 行 / 100MB, 生产可调高
CUSTOM_BIG_TABLE_ROW_THRESHOLD = env("CUSTOM_BIG_TABLE_ROW_THRESHOLD", default=100000)
CUSTOM_BIG_TABLE_SIZE_THRESHOLD_MB = env("CUSTOM_BIG_TABLE_SIZE_THRESHOLD_MB", default=100)

## CUSTOM-MODIFIED: DBA-bug-48 DDL 风险分档阈值 @ 2026-10-21 @ mavis
## 关联: docs/changelogs/2026-10-21_dba-bug-48-risk-tiered-threshold.md
##
## 业务: 老逻辑对**所有** ALTER 用同一组阈值 (上面那两个), 但不同操作的原生风险差
##      3 个数量级 —— MODIFY/CONVERT 是 COPY 锁写, ADD INDEX 是 INPLACE rebuild,
##      ADD COLUMN 在 8.0.12+ 是 INSTANT 秒级 (DBA-bug-47 已短路)。
##      现按「操作类型 × 表字节数」分档决定走原生还是 gh-ost。
##
## 拍板 (2026-10-21 19:14 阿达叔叔):
##   1. COPY 类 (MODIFY/CHANGE COLUMN, CONVERT CHARSET, ENGINE=, ROW_FORMAT=)
##      字节 >= 30MB → gh-ost   [CUSTOM_DDL_RISK_COPY_THRESHOLD_MB]
##   2. INPLACE 类 (ADD/DROP INDEX, ADD COLUMN..AFTER, DROP COLUMN, ADD CONSTRAINT)
##      字节 >= 50MB → gh-ost   [CUSTOM_DDL_RISK_INPLACE_THRESHOLD_MB]
##   3. 查不到表信息 / 版本 → **一律 gh-ost** (保守, 修正老代码"当小表"的方向错误)
##
## 生产实测依据 (2026-10-21 110 prod 只读):
##   - 15 个业务实例全部 8.0.22+, 零个 5.7 → 不为 5.7 单独设阈值
##   - 每行字节数 122B~1612B 跨度 13 倍 → 阈值主判据改**字节数**, 行数仅作展示
##   - 字节阈值命中: >=30MB 命中 14/333 表, >=50MB 命中 10/333 表
##
## 一键退回旧行为: CUSTOM_DDL_RISK_BYTE_BASED=False
CUSTOM_DDL_RISK_BYTE_BASED = env("CUSTOM_DDL_RISK_BYTE_BASED", default=True)
CUSTOM_DDL_RISK_COPY_THRESHOLD_MB = env(
    "CUSTOM_DDL_RISK_COPY_THRESHOLD_MB", default=30,
)
CUSTOM_DDL_RISK_INPLACE_THRESHOLD_MB = env(
    "CUSTOM_DDL_RISK_INPLACE_THRESHOLD_MB", default=50,
)

if CUSTOM_GH_OST_ENABLED:
    INSTALLED_APPS += ("sql.extensions.ddl_gh_ost.apps.DdlGhOstConfig",)

## CUSTOM-MODIFIED: v0.5.0-alpha DDL 跨库同步 启用开关 @ 2026-09-01 @ mavis
## 跟 v0.3.0 gh-ost 套路一致, 默认 True, 需要时通过 env 关
## 设计参考: docs/designs/2026-09-01_ddl-sync-data-model.md
## CUSTOM-MODIFIED: 修 D11 实战发现 namespace bug @ 2026-09-02 @ mavis
## 关联: docs/changelogs/2026-09-02_ddl-sync-w2-d11-namespace-fix.md
## 修法: 必把 env() 值写到 settings.CUSTOM_DDL_SYNC_ENABLED 属性, archery/urls.py:53 用 getattr 读
##       不写的话 getattr 返 False, 路由不 include, namespace 不注册
##       base.html {% url 'ddl_sync:pair_list' %} 找不到 namespace 报 NoReverseMatch 500
CUSTOM_DDL_SYNC_ENABLED = env("CUSTOM_DDL_SYNC_ENABLED", default=True)
if CUSTOM_DDL_SYNC_ENABLED:
    INSTALLED_APPS += ("sql.extensions.ddl_sync.apps.DdlSyncConfig",)

## CUSTOM-MODIFIED: 慢查日志分析与导出 —— app 注册与开关 @ 2026-12-22 @ mavis
## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §4.1 / §10 Phase 1
## 关联变更: docs/changelogs/2026-12-22_slowquery-phase1-l1-l2-report.md
## 说明: 常驻 app（两张新表在本 app 内, sql/models.py 的 Permission 除外）;
##       路由 include 走 CUSTOM_SLOWQUERY_ANALYZER_ENABLED, 与 gh-ost / ddl_sync 同套路。
CUSTOM_SLOWQUERY_ANALYZER_ENABLED = env("CUSTOM_SLOWQUERY_ANALYZER_ENABLED", default=False)
if CUSTOM_SLOWQUERY_ANALYZER_ENABLED:
    INSTALLED_APPS += ("sql.extensions.slowquery_analyzer.apps.SlowQueryAnalyzerConfig",)
    ## soar 静态分析的长度闸门（字符）—— 超过就不送 soar, 改走 M12b 建议
    ## CUSTOM-MODIFIED: 2026-12-22 Phase 1 @ mavis
    ## 实测依据: soar 对超长 SQL 解析是病态级慢（10,339 字符 8.60s; 15MB 那条 90s 未结束）;
    ##           prod 上 139/6,670 条 (2.08%) 的指纹超过 30,000 字符。
    CUSTOM_SLOWQUERY_SOAR_LENGTH_GATE = env(
        "CUSTOM_SLOWQUERY_SOAR_LENGTH_GATE", default=30000,
    )
    ## soar 单条子进程超时（秒）
    CUSTOM_SLOWQUERY_SOAR_TIMEOUT = env("CUSTOM_SLOWQUERY_SOAR_TIMEOUT", default=30)
    ## CUSTOM-MODIFIED: 慢查分析 Phase 2 —— L3 在线 EXPLAIN 的超时与改写规则 @ 2026-12-22 @ mavis
    ## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §3.6.1 / §3.7.5
    ## 关联变更: docs/changelogs/2026-12-22_slowquery-phase2-l3-online-explain.md
    ##
    ## EXPLAIN 的 session 超时（毫秒）—— 走 engine.query(max_execution_time=...)
    ## ⇒ 服务端 set session max_execution_time=N，超时即中断，不会挂死分析。
    CUSTOM_SLOWQUERY_L3_TIMEOUT = env("CUSTOM_SLOWQUERY_L3_TIMEOUT", default=30000)
    ##
    ## 改写规则白名单（逗号分隔）—— 每条规则**单独**调一次 soar
    ## （实测: 一次传多条规则会返回 <nil>）。
    ## 全部选"不需要连库"的规则; star2columns 要列名, 本期不纳入。
    CUSTOM_SLOWQUERY_L3_REWRITE_RULES = env(
        "CUSTOM_SLOWQUERY_L3_REWRITE_RULES",
        default="or2in,having,orderbynull,distinctstar",
    )
    ## CUSTOM-MODIFIED: 慢查分析 Phase 3 —— 分片调度 / 配额 / 卡死判定 @ 2026-12-23 @ mavis
    ## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §5.3 / §5.5 / §5.6
    ## 关联变更: docs/changelogs/2026-12-23_slowquery-phase3-batch-topn-progress.md
    ##
    ## 分片大小（条/片）—— 每片一个 django-q 进程
    CUSTOM_SLOWQUERY_SHARD_SIZE = env("CUSTOM_SLOWQUERY_SHARD_SIZE", default=10)
    ## 单批次条数上限 —— **勾选与 TOP N 两条入口都受此限**
    CUSTOM_SLOWQUERY_MAX_BATCH_ITEMS = env("CUSTOM_SLOWQUERY_MAX_BATCH_ITEMS", default=100)
    ## TOP N 的默认 N
    CUSTOM_SLOWQUERY_TOPN_DEFAULT = env("CUSTOM_SLOWQUERY_TOPN_DEFAULT", default=20)
    ##
    ## ★ 分片超时（秒）—— django-q 任务级 timeout。
    ##   必须**显式**传：django-q2 的 worker 是 `timer_value = task.pop("timeout", timeout)`，
    ##   任务没带 timeout 就用 Q_CLUSTER["timeout"]（=60s）—— 那是**集群默认值**不是分片超时，
    ##   一条 10 条目的分片在 online 档很容易超过 60s ⇒ 被判超时 ⇒ **worker 被强杀、整片丢失**
    ##   （redis broker 是 fire-and-forget，不重投）。
    ##   约束: 必须 > 单条超时(30s) × 分片大小(10) = 300s。
    CUSTOM_SLOWQUERY_SHARD_TIMEOUT = env("CUSTOM_SLOWQUERY_SHARD_TIMEOUT", default=900)
    ##
    ## 卡死判定（秒）—— 条目 running 且心跳早于 now-该值 ⇒ 读时修成 failed
    CUSTOM_SLOWQUERY_STALE_AFTER = env("CUSTOM_SLOWQUERY_STALE_AFTER", default=600)
    ## CUSTOM-MODIFIED: 慢查分析 Phase 4 —— 导出是否脱敏 @ 2026-12-24 @ mavis
    ## 关联设计: docs/designs/2026-12-22_slowquery-analysis-export-design.md §7.3 / §8.2
    ## 关联变更: docs/changelogs/2026-12-24_slowquery-phase4-export.md
    ##
    ## ★ 已拍板：**默认不脱敏**（导出物要发给开发整改，SQL 字面量必须完整）。
    ##   代价由三条措施收住：导出物带醒目声明 + 文件名 `_unmasked` 后缀 + 导出留痕。
    ##   改成 True 即**全量**启用脱敏（邮箱/身份证/手机号/长十六进制/≥7 位连续数字 → ?），
    ##   不需要改代码、不需要重新生成历史文件。
    CUSTOM_SLOWQUERY_EXPORT_MASK_LITERAL = env(
        "CUSTOM_SLOWQUERY_EXPORT_MASK_LITERAL", default=False,
    )
    ## CUSTOM-MODIFIED: 慢日志采集手动触发 @ 2026-12-30 @ mavis
    ## 关联设计: docs/designs/2026-12-30_slowquery-collect-now-design.md §7
    ## 关联变更: docs/changelogs/2026-12-30_slowquery-collect-now.md
    ##
    ## ★ 这组配置决定「立即采集慢日志」按钮能不能用：总开关 + 目标主机 + 凭据，三者齐了才有入口。
    ##   要跑的**命令写死在代码里**（services/collect.py），前端影响不了。
    CUSTOM_SLOWQUERY_COLLECT_ENABLED = env(
        "CUSTOM_SLOWQUERY_COLLECT_ENABLED", default=False,
    )
    ## 慢日志主机（DB 主机，采集脚本在它上面）—— prod 是 172.20.2.205
    CUSTOM_SLOWQUERY_COLLECT_HOST = env("CUSTOM_SLOWQUERY_COLLECT_HOST", default="")
    CUSTOM_SLOWQUERY_COLLECT_PORT = env("CUSTOM_SLOWQUERY_COLLECT_PORT", default=22)
    CUSTOM_SLOWQUERY_COLLECT_USER = env("CUSTOM_SLOWQUERY_COLLECT_USER", default="root")
    ## 凭据二选一：私钥**路径**（推荐，私钥不入库）或口令
    CUSTOM_SLOWQUERY_COLLECT_KEY_PATH = env(
        "CUSTOM_SLOWQUERY_COLLECT_KEY_PATH", default="",
    )
    CUSTOM_SLOWQUERY_COLLECT_PASSWORD = env(
        "CUSTOM_SLOWQUERY_COLLECT_PASSWORD", default="",
    )
    ## 远端脚本目录
    CUSTOM_SLOWQUERY_COLLECT_SCRIPT_DIR = env(
        "CUSTOM_SLOWQUERY_COLLECT_SCRIPT_DIR", default="/dbdata/scripts",
    )
    ## 超时（秒）—— analyze 阶段久（单日 300 万事件），cut 阶段短
    CUSTOM_SLOWQUERY_COLLECT_TIMEOUT = env(
        "CUSTOM_SLOWQUERY_COLLECT_TIMEOUT", default=1800,
    )
    CUSTOM_SLOWQUERY_COLLECT_CUT_TIMEOUT = env(
        "CUSTOM_SLOWQUERY_COLLECT_CUT_TIMEOUT", default=120,
    )
    ## CUSTOM-MODIFIED: gh-ost dev-only 凭据 fallback @ 2026-08-06 @ mavis
    ## 134 dev 上 archery instance 的 user/password 字段是历史 mirage 加密密文，
    ## 当前 SECRET_KEY 解不出明文 → instance.get_username_password() 返回密文本身，
    ## MySQL 报 1045。配这 4 个变量后会用这套直连，跳过 instance 解密。
    ## **仅 dev/演练用**；prod 应保持空，让 precheck 走 instance 标准路径。
    CUSTOM_GH_OST_PRECHECK_HOST = env("CUSTOM_GH_OST_PRECHECK_HOST", default="")
    CUSTOM_GH_OST_PRECHECK_PORT = env("CUSTOM_GH_OST_PRECHECK_PORT", default=3306)
    CUSTOM_GH_OST_PRECHECK_USER = env("CUSTOM_GH_OST_PRECHECK_USER", default="")
    CUSTOM_GH_OST_PRECHECK_PASSWORD = env("CUSTOM_GH_OST_PRECHECK_PASSWORD", default="")
    ## CUSTOM-MODIFIED: gh-ost v0.4.5-alpha 碎片回收灰度开关 @ 2026-08-06 @ mavis
    ## 关联设计: docs/designs/2026-08-05_gh-ost-product-design.html v0.4.5 §2
    ## DBA 手动 + 一键批量触发 rebuild 的总开关。
    ## 走 admin "批量重建" action 时必读此开关；False 时禁用。
    CUSTOM_GH_OST_REBUILD_ENABLED = env("CUSTOM_GH_OST_REBUILD_ENABLED", default=True)
    ## 归档完成后自动触发碎片回收（v0.4.2 联动）。默认关 —— 安全优先，
    ## DBA 想开启需在每条 ArchiveConfig 上显式勾 auto_rebuild_after_archive 字段。
    CUSTOM_GH_OST_REBUILD_AUTO_LINK_ARCHIVE = env(
        "CUSTOM_GH_OST_REBUILD_AUTO_LINK_ARCHIVE", default=False,
    )
    ## cron 自动调度碎片回收（v0.4.4 接入）。默认关 —— 演练期不开。
    ## 开启后按每周日凌晨 3 点扫描大表碎片率 > 30% 触发 rebuild。
    CUSTOM_GH_OST_REBUILD_CRON_ENABLED = env(
        "CUSTOM_GH_OST_REBUILD_CRON_ENABLED", default=False,
    )
    ## CUSTOM-MODIFIED: v0.4.6 碎片回收成功后自动 ANALYZE 刷新统计 @ 2026-12-17 @ mavis
    ## 关联: docs/changelogs/2026-12-17_gh-ost-rebuild-list-stats-expiry-cache.md
    ## 业务: MySQL 8.0 的 INFORMATION_SCHEMA 统计走 persistent stats。gh-ost 换名后
    ##   新表继承的是影子表的空表统计, 而碎片回收**不改行数** =>
    ##   InnoDB auto-recalc (行数变化 > 10%) 永远不会触发 => 统计停在旧值,
    ##   碎片回收列表算出来的碎片率虚高 (12/17 dev 实测 99.8% vs 真实 83.2%)。
    ## 关掉这个开关 => 回收完列表里的碎片率会一直是回收前的旧值。
    CUSTOM_GH_OST_REBUILD_ANALYZE_AFTER = env(
        "CUSTOM_GH_OST_REBUILD_ANALYZE_AFTER", default=True,
    )

## CUSTOM-MODIFIED: 上线批次（ReleaseBatch）—— app 注册与卡点全局开关 @ 2026-12-25 @ mavis
## 关联设计: docs/designs/2026-12-18_workflow-exec-order-design.md §3.1 / §4.4
## 关联规划: docs/designs/2026-12-18_workflow-exec-order-dev-plan.md §2
## 关联变更: docs/changelogs/2026-12-25_workflow-exec-order-phase0.md
##
## app **常驻**（无条件进 INSTALLED_APPS）—— 设计稿 §3.1：
##   表结构随 app 走，分期上线时不必反复改 INSTALLED_APPS；
##   真正对外暴露的是路由与卡点，都在 Phase 1 之后，由下面的开关控制。
INSTALLED_APPS += ("sql.extensions.release_batch.apps.ReleaseBatchConfig",)
##
## ★ 卡点全局开关（生产救火通道）—— 默认 on。
##   置 off 时 Phase 1 的 check_gate 一律返回 PASS ⇒ 整套卡点旁路，其它功能不受影响。
##   用法：卡点上线后若误拦了正常工单（前置失败、批次被搞乱等），
##        改 .env 这一项 + 重启 gunicorn 与 qcluster 即可放开 —— 不改代码、不发版。
##   切换动作写 Audit 日志；Phase 4 发布记录里写明该取值，救火路径进 runbook。
CUSTOM_RELEASE_BATCH_GATE_ENABLED = env("CUSTOM_RELEASE_BATCH_GATE_ENABLED", default=True)
##
## ★ 功能总开关 —— 默认 **off**。
##   off ⇒ 整套功能都不生效：看板路由不注册、菜单不出现、**顺序卡点也不拦**。
##   110 prod 在 Phase 4 之前保持 off ⇒ 行为与现在完全一致；Phase 4 发布时显式置 True。
##   卡点的实际生效条件 = 本开关 **且** CUSTOM_RELEASE_BATCH_GATE_ENABLED。
##   （只开卡点不开看板会让人无路可走：被拦了却没地方调顺序。）
CUSTOM_RELEASE_BATCH_ENABLED = env("CUSTOM_RELEASE_BATCH_ENABLED", default=False)

# LDAP
ENABLE_LDAP = env("ENABLE_LDAP", False)
if ENABLE_LDAP:
    import ldap
    from django_auth_ldap.config import LDAPSearch

    AUTHENTICATION_BACKENDS = (
        "django_auth_ldap.backend.LDAPBackend",  # 配置为先使用LDAP认证，如通过认证则不再使用后面的认证方式
        "django.contrib.auth.backends.ModelBackend",  # django系统中手动创建的用户也可使用，优先级靠后。注意这2行的顺序
    )

    AUTH_LDAP_SERVER_URI = env("AUTH_LDAP_SERVER_URI", default="ldap://xxx")
    AUTH_LDAP_USER_DN_TEMPLATE = env("AUTH_LDAP_USER_DN_TEMPLATE", default=None)
    if not AUTH_LDAP_USER_DN_TEMPLATE:
        del AUTH_LDAP_USER_DN_TEMPLATE
        AUTH_LDAP_BIND_DN = env(
            "AUTH_LDAP_BIND_DN", default="cn=xxx,ou=xxx,dc=xxx,dc=xxx"
        )
        AUTH_LDAP_BIND_PASSWORD = env("AUTH_LDAP_BIND_PASSWORD", default="***********")
        AUTH_LDAP_USER_SEARCH_BASE = env(
            "AUTH_LDAP_USER_SEARCH_BASE", default="ou=xxx,dc=xxx,dc=xxx"
        )
        AUTH_LDAP_USER_SEARCH_FILTER = env(
            "AUTH_LDAP_USER_SEARCH_FILTER", default="(cn=%(user)s)"
        )
        AUTH_LDAP_USER_SEARCH = LDAPSearch(
            AUTH_LDAP_USER_SEARCH_BASE, ldap.SCOPE_SUBTREE, AUTH_LDAP_USER_SEARCH_FILTER
        )
    AUTH_LDAP_ALWAYS_UPDATE_USER = env(
        "AUTH_LDAP_ALWAYS_UPDATE_USER", default=True
    )  # 每次登录从ldap同步用户信息
    AUTH_LDAP_USER_ATTR_MAP = env("AUTH_LDAP_USER_ATTR_MAP")

# CAS认证
ENABLE_CAS = env("ENABLE_CAS", default=False)
if ENABLE_CAS:
    INSTALLED_APPS += ("django_cas_ng",)
    MIDDLEWARE += ("django_cas_ng.middleware.CASMiddleware",)
    AUTHENTICATION_BACKENDS = (
        "django.contrib.auth.backends.ModelBackend",
        "django_cas_ng.backends.CASBackend",
    )

    # CAS 的地址
    CAS_SERVER_URL = env("CAS_SERVER_URL")
    # CAS 版本
    CAS_VERSION = env("CAS_VERSION")
    # 存入所有 CAS 服务端返回的 User 数据。
    CAS_APPLY_ATTRIBUTES_TO_USER = True
    # 关闭浏览器退出登录
    SESSION_EXPIRE_AT_BROWSER_CLOSE = True
    #  忽略  SSL  证书校验
    CAS_VERIFY_SSL_CERTIFICATE = env("CAS_VERIFY_SSL_CERTIFICATE", default=False)
    #  忽略来源验证
    CAS_IGNORE_REFERER = True
    # https请求问题
    CAS_FORCE_SSL_SERVICE_URL = env("CAS_FORCE_SSL_SERVICE_URL", default=False)
    CAS_RETRY_TIMEOUT = 1
    CAS_RETRY_LOGIN = True
    CAS_EXTRA_LOGIN_PARAMS = {"renew": True}
    CAS_LOGOUT_COMPLETELY = True

SUPPORTED_AUTHENTICATION = [
    ("LDAP", ENABLE_LDAP),
    ("DINGDING", ENABLE_DINGDING),
    ("OIDC", ENABLE_OIDC),
    ("CAS", ENABLE_CAS),
]
# 计算当前启用的外部认证方式数量
ENABLE_AUTHENTICATION_COUNT = len(
    [enabled for (name, enabled) in SUPPORTED_AUTHENTICATION if enabled]
)
if ENABLE_AUTHENTICATION_COUNT > 0:
    if ENABLE_AUTHENTICATION_COUNT > 1:
        logger.warning(
            "系统外部认证目前支持LDAP、DINGDING、OIDC、CAS四种，认证方式只能启用其中一种，如果启用多个，实际生效的只有一个，优先级LDAP > DINGDING > OIDC > CAS"
        )
    authentication = ""  # 默认为空
    for name, enabled in SUPPORTED_AUTHENTICATION:
        if enabled:
            authentication = name
            break
    logger.info("当前生效的外部认证方式：" + authentication)
    logger.info("认证后端：" + AUTHENTICATION_BACKENDS.__str__())

# LOG配置
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "[%(asctime)s][%(threadName)s:%(thread)d][task_id:%(name)s][%(filename)s:%(lineno)d][%(levelname)s]- %(message)s"
        },
    },
    "handlers": {
        "default": {
            "level": "DEBUG",
            "class": "logging.handlers.RotatingFileHandler",
            "filename": "logs/archery.log",
            "maxBytes": 1024 * 1024 * 100,  # 5 MB
            "backupCount": 5,
            "formatter": "verbose",
        },
        "django-q": {
            "level": "DEBUG",
            "class": "logging.handlers.RotatingFileHandler",
            "filename": "logs/qcluster.log",
            "maxBytes": 1024 * 1024 * 100,  # 5 MB
            "backupCount": 5,
            "formatter": "verbose",
        },
        "console": {
            "level": "DEBUG",
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "loggers": {
        "default": {  # default日志
            "handlers": ["console", "default"],
            ## CUSTOM-MODIFIED: logger level 支持 env 控制，qcluster 异步任务用 INFO 方便观测
            ##                  默认 WARNING 保持上游行为；ARCHERY_LOG_LEVEL=INFO 可打开
            ##                  关联 changelog: docs/changelogs/2026-07-27_v0.1.9-qcluster-and-oa-observability.md
            "level": env("ARCHERY_LOG_LEVEL", default="WARNING"),
        },
        "django-q": {  # django_q模块相关日志
            "handlers": ["console", "django-q"],
            "level": env("ARCHERY_LOG_LEVEL", default="WARNING"),
            "propagate": False,
        },
        "django_auth_ldap": {  # django_auth_ldap模块相关日志
            "handlers": ["console", "default"],
            "level": "WARNING",
            "propagate": False,
        },
        "mozilla_django_oidc": {
            "handlers": ["console", "default"],
            "level": "WARNING",
            "propagate": False,
        },
        # 'django.db': {  # 打印SQL语句，方便开发
        #     'handlers': ['console', 'default'],
        #     'level': 'DEBUG',
        #     'propagate': False
        # },
        # 'django.request': {  # 打印请求错误堆栈信息，方便开发
        #     'handlers': ['console', 'default'],
        #     'level': 'DEBUG',
        #     'propagate': False
        # },
    },
}

# 在网站标题及登录页面追加此内容, 可用于多archery实例的区分。Archery后台也有相同配置，如都做了配置，以后台配置为准
CUSTOM_TITLE_SUFFIX = env("CUSTOM_TITLE_SUFFIX", default="")

MEDIA_ROOT = os.path.join(BASE_DIR, "media")
if not os.path.exists(MEDIA_ROOT):
    os.mkdir(MEDIA_ROOT)

PKEY_ROOT = os.path.join(MEDIA_ROOT, "keys")
if not os.path.exists(PKEY_ROOT):
    os.mkdir(PKEY_ROOT)

try:
    from local_settings import *
except ImportError:
    print("import local settings failed, ignored")
