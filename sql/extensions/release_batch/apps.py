from django.apps import AppConfig


class ReleaseBatchConfig(AppConfig):
    """上线批次（内部定制）—— 常驻 app，设计稿 §3.1。

    表结构随 app 走，**无条件**进 ``INSTALLED_APPS``；
    卡点本身由 ``CUSTOM_RELEASE_BATCH_GATE_ENABLED`` 控制（默认 on）。
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "sql.extensions.release_batch"
    verbose_name = "上线批次（内部定制）"
