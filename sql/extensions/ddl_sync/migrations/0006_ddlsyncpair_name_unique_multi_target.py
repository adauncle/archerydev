from django.db import migrations, models


class Migration(migrations.Migration):
    """唯一键从 (source_instance, source_db) 改到 name —— 同一个业务库可挂多条路线。

    ## CUSTOM-MODIFIED: @ 2026-11-20 @ mavis
    ## 关联: docs/changelogs/2026-11-20_doris-sync-multi-target-pair.md
    ## 业务: Doris 路线要求「同一个业务库同时同步到 MySQL 历史库 **和** Doris ODS」,
    ##       两条路线是两条独立配置, 不能互相挤占。
    ## 根因: 老 unique_together=(source_instance, source_db) 表达的是
    ##       「一个业务库只能同步到一个目标库」—— 新建 Doris 库对时直接撞唯一约束,
    ##       报「含 业务库实例 和 业务库名 的 DDL 跨库同步库对 已经存在」。
    ## 修法: 删掉该联合唯一, 唯一性改由 name 字段的 unique=True 承担
    ##       (DBA 自己起的可读名字, 如 hly_accesscard / doris_ods_hly_accesscard)。
    ## 数据影响: **零行变更**。现有 19 个库对的 name 本来就互不相同
    ##       (生产实测), 加唯一约束不冲突; 删联合唯一也不删任何行。
    ## 完全重复的一对 (源+目标全同) 由模型 clean() 拦截, 不靠 schema
    ##       (用户要求: 唯一键只约束配对名, 不约束业务库实例+业务库名)。
    """

    dependencies = [
        ("ddl_sync", "0005_ddlsyncpair_target_table_prefix_and_more"),
    ]

    operations = [
        migrations.AlterUniqueTogether(
            name="ddlsyncpair",
            unique_together=set(),
        ),
        migrations.AlterField(
            model_name="ddlsyncpair",
            name="name",
            field=models.CharField(
                help_text=(
                    "DBA 自己起, 全局唯一, 如 'hly_accesscard' (MySQL 历史库路线) / "
                    "'doris_ods_hly_accesscard' (Doris ODS 路线)。"
                    "同一个业务库可以配多条路线, 用配对名区分"
                ),
                max_length=128,
                unique=True,
                verbose_name="配对名",
            ),
        ),
    ]
