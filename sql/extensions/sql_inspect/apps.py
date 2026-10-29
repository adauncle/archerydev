from django.apps import AppConfig


class SqlInspectConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "sql.extensions.sql_inspect"
    verbose_name = "数据库巡检 (RaccoonX 内部定制)"

    ## CUSTOM-MODIFIED: RaccoonX 接入 Archery Phase 1 (路 2) @ 2026-10-29 @ mavis
    ## ready() 里不注册 signal —— 本扩展不监听任何 model 变更。
    ## 保留 ready 钩子是为了后续 Phase 2 (定时巡检) 注册 django-q2 schedule 时有落点。
    def ready(self):
        pass
