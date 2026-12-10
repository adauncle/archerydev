from django.db import migrations, models


class Migration(migrations.Migration):
    """DdlSyncHistory 新增 sync_note —— 联动说明与失败原因分开放。

    ## CUSTOM-MODIFIED: @ 2026-12-10 @ mavis
    ## 关联: docs/changelogs/2026-12-10_ddl-sync-error-message-real-reason.md
    ## 业务: error_message 装的是「联动动作说明」, 不是真正的失败原因 ——
    ##       生产 wf#5233 详情页红字写的是 "镜像工单 #5233 status=workflow_exception
    ##       → DdlSyncHistory 联动切 failed", 真正的 Doris 报错藏在执行记录里。
    ## 修法: error_message 改装真实失败原因, 联动说明挪到新字段 sync_note。
    ## 数据影响: **零行变更** —— 新增列带 default="" 且可空, 历史行不受影响。
    ## 回滚: 反向迁移即可 (会丢掉 sync_note 的值, error_message 不受影响)。
    """

    dependencies = [
        ("ddl_sync", "0006_ddlsyncpair_name_unique_multi_target"),
    ]

    operations = [
        migrations.AddField(
            model_name="ddlsynchistory",
            name="sync_note",
            field=models.TextField(
                blank=True,
                default="",
                help_text="同步状态联动的动作说明 (与失败原因分开放)",
                verbose_name="联动说明",
            ),
        ),
    ]
