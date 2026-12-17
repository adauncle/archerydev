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

# CSRF 失败时的处理：只接管 Django admin 的登录表单（重复提交导致的 403），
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
                ## CUSTOM-MODIFIED: RaccoonX 数据库巡检 菜单守卫 @ 2026-10-29 @ mavis
                ## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md
                ## 功能关闭时 (app 不在 INSTALLED_APPS) 菜单干净地消失, 不会 NoReverseMatch 500
                "sql.extensions.sql_inspect.context_processors.sql_inspect_info",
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

## CUSTOM-MODIFIED: RaccoonX 数据库巡检 二次开发 —— 接入配置 @ 2026-10-29 @ mavis
## 关联设计: docs/designs/2026-10-28_raccoonx-integration-design-v2.md §3.2
##           + §「Phase 1 路线修订（路 2）」
## 关联 changelog: docs/changelogs/2026-10-29_raccoonx-phase1-implementation.md
##
## ⚠️ 默认 False: 本功能依赖外部 RaccoonX 服务, 没装就开会导致菜单可见但一点就报错。
## ⚠️ env() 第二个位置参数是 **cast 不是 default** —— 必须写 env("X", default=...)。
CUSTOM_SQL_INSPECT_ENABLED = env("CUSTOM_SQL_INSPECT_ENABLED", default=False)
if CUSTOM_SQL_INSPECT_ENABLED:
    INSTALLED_APPS += ("sql.extensions.sql_inspect.apps.SqlInspectConfig",)

## RaccoonX 服务地址 (只走本机回环, 不对外暴露)
## ⚠️ 部署红线: RaccoonX 的 /api/reports 端点**未鉴权**, 返回巡检历史
##    (含库地址、issue 详情、fix_sql) → 只监听回环, 不反代, 不绑公网。
RACCOONX_API_URL = env("RACCOONX_API_URL", default="http://127.0.0.1:5003")
## API Key: 优先读 SysConfig('raccoonx_api_key'), 为空时回退到这个 env
RACCOONX_API_KEY = env("RACCOONX_API_KEY", default="")
## 单次 HTTP 超时(秒)
CUSTOM_SQL_INSPECT_TIMEOUT = env("CUSTOM_SQL_INSPECT_TIMEOUT", default=30)
## 轮询间隔(秒)
CUSTOM_SQL_INSPECT_POLL_INTERVAL = env("CUSTOM_SQL_INSPECT_POLL_INTERVAL", default=5)
## 最大轮询次数 (5s * 120 = 10 分钟)
CUSTOM_SQL_INSPECT_MAX_POLL = env("CUSTOM_SQL_INSPECT_MAX_POLL", default=120)
## CUSTOM-MODIFIED: dev-only 目标库直连凭据 @ 2026-10-29 @ mavis
## 134 dev 上部分 instance 的 user/password 是历史 mirage 加密密文, 当前 SECRET_KEY
## 解不出来 → instance.get_username_password() 返回密文本身, MySQL 报 1045。
## 配了这 4 个变量就用这套直连, 跳过 instance 解密。
## **仅 dev/演练用**; prod 必须保持空, 让它走 instance 标准路径。
CUSTOM_SQL_INSPECT_TARGET_HOST = env("CUSTOM_SQL_INSPECT_TARGET_HOST", default="")
CUSTOM_SQL_INSPECT_TARGET_PORT = env("CUSTOM_SQL_INSPECT_TARGET_PORT", default=3306)
CUSTOM_SQL_INSPECT_TARGET_USER = env("CUSTOM_SQL_INSPECT_TARGET_USER", default="")
CUSTOM_SQL_INSPECT_TARGET_PASSWORD = env("CUSTOM_SQL_INSPECT_TARGET_PASSWORD", default="")

## CUSTOM-MODIFIED: Phase 1.5 巡检能力补齐 (B1/B2/B3/B5) @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase15-capability-gap-fill.md

## 同时最多几个巡检在跑 (B2 批量体检的并发闸门)
## ⚠️ RaccoonX 是单进程 Flask, 批量体检时 N 个实例同时打过去会打它。
##    抢不到槽位的任务会延后重试, 不会丢。
CUSTOM_SQL_INSPECT_MAX_CONCURRENT = env("CUSTOM_SQL_INSPECT_MAX_CONCURRENT", default=2)

## 巡检完成后是否推钉钉通知 (B5)
## 默认 True; 但资源组没配 ding_webhook 时会**安静跳过** (不报错、不打扰)。
CUSTOM_SQL_INSPECT_NOTIFY_ENABLED = env("CUSTOM_SQL_INSPECT_NOTIFY_ENABLED", default=True)

## 站点对外地址 —— 通知里要带详情页链接, 不配就不带链接 (不硬拼)
CUSTOM_SQL_INSPECT_BASE_URL = env("CUSTOM_SQL_INSPECT_BASE_URL", default="")

## CUSTOM-MODIFIED: Phase 2 RaccoonX 管理员凭据 @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md
##
## 用途: 只有「巡检项启停」的写操作需要它 —— RaccoonX 的
##      `PUT /api/inspection/queries/<id>` 要求管理员会话 (实测: 无 session → 403)。
##      基线的写操作**不需要**管理员, 所以基线配置页不依赖这三项。
##
## 取值优先级 (见 services/rx_admin.py::get_admin_creds):
##   1. USER + PASSWORD 环境变量
##   2. PWD_FILE 环境变量 (文件内容 = 口令, 用户名默认 admin)
##      → 134 dev 上指向 /opt/archery/prod/.raccoonx_admin_pwd
##   3. 都没有 → 巡检项配置页降级为**只读**, 页面给提示, 不报错
##
## ⚠️ 凭据不落 git、不进日志、不回显到前端。
## ⚠️ env() 第二个位置参数是 **cast 不是 default** —— 必须写 env("X", default=...)。
CUSTOM_SQL_INSPECT_RX_ADMIN_USER = env("CUSTOM_SQL_INSPECT_RX_ADMIN_USER", default="")
CUSTOM_SQL_INSPECT_RX_ADMIN_PASSWORD = env("CUSTOM_SQL_INSPECT_RX_ADMIN_PASSWORD", default="")
CUSTOM_SQL_INSPECT_RX_ADMIN_PWD_FILE = env("CUSTOM_SQL_INSPECT_RX_ADMIN_PWD_FILE", default="")

## CUSTOM-MODIFIED: Phase 2 定时指标采集频率 @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md
##
## CUSTOM-MODIFIED: Phase 3 频率提到 1 分钟 @ 2026-10-30 @ mavis
## 关联 changelog: docs/changelogs/2026-10-30_sql-inspect-highfreq-delta-view.md
##
## 采样越密, 越不容易漏掉负载尖峰 (巡检是抽样, 10 分钟一档会漏掉短促尖峰)。
## 成本实测 ~26ms/次 → 1 分钟一档 = 0.04% 开销。
## ⚠️ env() 第二个位置参数是 **cast 不是 default** —— 必须写 env("X", default=...)。
CUSTOM_SQL_INSPECT_METRICS_CRON = env("CUSTOM_SQL_INSPECT_METRICS_CRON", default="*/1 * * * *")

## CUSTOM-MODIFIED: Phase 3 水位快照保留天数 @ 2026-10-30 @ mavis
## 关联 changelog: docs/changelogs/2026-10-30_sql-inspect-highfreq-delta-view.md
##
## 1 分钟一档 × 19 个实例 = 27,360 行/天。不清理的话一年上千万行。
## 清理由 tasks.py::collect_all_metrics 顺带做 (删过期数据走 idx_inspect_metric_time 索引)。
## ⚠️ 超过保留期的历史**看不了** —— 将来要长期趋势得另做聚合归档。
CUSTOM_SQL_INSPECT_METRIC_RETENTION_DAYS = env(
    "CUSTOM_SQL_INSPECT_METRIC_RETENTION_DAYS", default=30
)

## CUSTOM-MODIFIED: Phase 2 pyecharts 走本地 static @ 2026-10-29 @ mavis
## 关联 changelog: docs/changelogs/2026-10-29_sql-inspect-phase2-metric-trend-baseline.md
##
## pyecharts 默认从公网 CDN 拉 echarts.js —— 内网环境图表会白屏。
## common/static/echarts/echarts.min.js (780KB) 已在仓库里, 指向它即可离线渲染。
## 在这里设一次 (全局), 避免依赖模块加载顺序。
try:
    from pyecharts.globals import CurrentConfig

    CurrentConfig.ONLINE_HOST = "/static/echarts/"
except Exception:  # noqa: BLE001
    pass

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
