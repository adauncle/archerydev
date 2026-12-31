# -*- coding: utf-8 -*-
"""上线批次 —— 去掉 release_batch_item 上指向 sql_workflow 的**数据库级**外键约束。

## CUSTOM-MODIFIED: 2026-12-31 新增 @ mavis
## 关联变更: docs/changelogs/2026-12-31_workflow-exec-order-phase4-mysql57-fk.md

## 为什么需要这个迁移

``0001_initial`` 原本给 ``release_batch_item.workflow`` 建了指向 ``sql.sqlworkflow`` 的外键。
110 prod 是 **MySQL 5.7**（134 dev 是 8.0）⇒ 5.7 **不允许 bigint 外键指向 int 列**
（Django 给外键列建 bigint，而 prod 的 ``sql_workflow.id`` 是 ``int(11)``）
⇒ prod 建表时报 ``MySQLdb.IntegrityError: (1215, 'Cannot add foreign key constraint')``。

⇒ 处置：**只去掉数据库级约束**，ORM 关系（``item.workflow``、级联删除、唯一性）完全不变。

## 为什么用 RunPython 而不是 AlterField

``0001_initial`` 已在本仓库改过（``db_constraint=False``）⇒ **迁移状态**里该字段已经是
``db_constraint=False`` ⇒ 本迁移不需要（也不应该）再带一个 ``AlterField``。

而 134 dev 上 ``0001`` 是**改动前**应用的 ⇒ dev 的库里还留着那条外键约束
⇒ 用 RunPython **幂等地**把它删掉（存在才删），使 dev 与 prod 的表结构一致。

反向迁移不做重建：重建这条约束在 MySQL 5.7 上本来就会失败。
"""

from django.db import migrations

TABLE = "release_batch_item"
REFERENCED = "sql_workflow"


def _fk_names(cursor):
    """列出 release_batch_item 上指向 sql_workflow 的外键约束名。

    注意：``REFERENCED_TABLE_NAME`` 这列在 ``information_schema.KEY_COLUMN_USAGE`` 里，
    **不在** ``TABLE_CONSTRAINTS`` 里（用错表会报 1054 Unknown column）。
    """
    cursor.execute(
        "SELECT DISTINCT CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE "
        "WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=%s "
        "AND REFERENCED_TABLE_NAME=%s",
        [TABLE, REFERENCED],
    )
    return [row[0] for row in cursor.fetchall()]


def drop_workflow_fk_constraint(apps, schema_editor):
    """删掉 release_batch_item 上指向 sql_workflow 的外键约束（存在才删）。"""
    from django.db import connection

    with connection.cursor() as cursor:
        names = _fk_names(cursor)
        if not names:
            print("  [release_batch_workflow_fk] 没有指向 %s 的外键约束，跳过" % REFERENCED)
            return
        for name in names:
            cursor.execute(
                "ALTER TABLE `%s` DROP FOREIGN KEY `%s`" % (TABLE, name)
            )
            print("  [release_batch_workflow_fk] 已删除外键约束 %s" % name)


def restore_workflow_fk_constraint(apps, schema_editor):
    """反向：不做重建（重建在 MySQL 5.7 上必然失败）。"""
    print(
        "  [release_batch_workflow_fk] 反向迁移不重建外键约束"
        "（MySQL 5.7 不允许 bigint 外键指向 int 列）"
    )


class Migration(migrations.Migration):

    dependencies = [
        ("release_batch", "0004_releasebatch_delete_perm"),
    ]

    operations = [
        migrations.RunPython(
            drop_workflow_fk_constraint, restore_workflow_fk_constraint
        ),
    ]
