from django.db import migrations, models


class Migration(migrations.Migration):
    """Doris 目标库支持 —— 库对加 2 个映射字段, 表清单加 1 个覆盖字段。

    ## CUSTOM-MODIFIED: @ 2026-11-20 @ mavis
    ## 关联: docs/designs/2026-11-20_doris-sync-design.md §5.2
    ## 只对 Doris 目标库生效; MySQL 目标留空, 行为不变。
    """

    dependencies = [
        ("ddl_sync", "0004_ddlsyncauditlog_client_ip_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="ddlsyncpair",
            name="target_table_prefix",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Doris 目标库时必填: 源库在 Doris 的简称, 如 accard 对应 hly_accesscard。非机械推导, 需显式配置",
                max_length=32,
                verbose_name="Doris 库简称",
            ),
        ),
        migrations.AddField(
            model_name="ddlsyncpair",
            name="target_table_suffixes",
            field=models.CharField(
                blank=True,
                default="df,di",
                help_text="Doris 目标库时用: 候选后缀集合, 逗号分隔。算法是**挑真实存在的那一个** (ods 库实测源表与 Doris 表严格 1:1), 不是每个都同步",
                max_length=64,
                verbose_name="Doris 表名后缀候选",
            ),
        ),
        migrations.AddField(
            model_name="ddlsynctable",
            name="target_table_name",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Doris 目标库时可选: 直接指定这张表对应的 Doris 表名, 不走 ods_<简称>_<表名>_<后缀> 规则。留空 = 走规则",
                max_length=128,
                verbose_name="目标库表名(覆盖)",
            ),
        ),
    ]
