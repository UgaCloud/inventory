# Make (product, unit, price) unique for ProductUnitPrice, so the same unit can
# be listed more than once for a product as long as the prices differ.
#
# Some databases do not have the (product, unit) unique constraint the migration
# history describes: a migration from another branch
# (0081_alter_productunitprice_unique_together, not in this repo) replaced it
# with (product, unit, conversion_factor). A plain AlterUniqueTogether fails
# there, so the database side drops whichever unique constraint covers product
# and unit, then adds the new one.

from django.db import migrations


def _unique_constraints_on_product_unit(schema_editor, model):
    table = model._meta.db_table
    with schema_editor.connection.cursor() as cursor:
        constraints = schema_editor.connection.introspection.get_constraints(cursor, table)
    return [
        name for name, info in constraints.items()
        if info['unique'] and not info['primary_key']
        and {'product_id', 'unit_id'} <= set(info['columns'] or [])
    ]


def _replace_unique(apps, schema_editor, fields):
    model = apps.get_model('app', 'ProductUnitPrice')
    for name in _unique_constraints_on_product_unit(schema_editor, model):
        schema_editor.execute(schema_editor._delete_unique_sql(model, name))
    schema_editor.execute(schema_editor._create_unique_sql(
        model, [model._meta.get_field(f) for f in fields]
    ))


def forwards(apps, schema_editor):
    _replace_unique(apps, schema_editor, ('product', 'unit', 'price'))


def backwards(apps, schema_editor):
    _replace_unique(apps, schema_editor, ('product', 'unit'))


class Migration(migrations.Migration):

    dependencies = [
        ('app', '0087_backfill_line_base_quantity'),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.AlterUniqueTogether(
                    name='productunitprice',
                    unique_together={('product', 'unit', 'price')},
                ),
            ],
            database_operations=[
                migrations.RunPython(forwards, backwards),
            ],
        ),
    ]
