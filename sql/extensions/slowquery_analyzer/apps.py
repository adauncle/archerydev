from django.apps import AppConfig


class SlowQueryAnalyzerConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "sql.extensions.slowquery_analyzer"
    verbose_name = "慢查日志分析（内部定制）"
