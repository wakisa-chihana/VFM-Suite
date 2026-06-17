# Generated cleanup migration for removed document preview fields.

from django.db import migrations


def drop_preview_columns_if_present(apps, schema_editor):
    table_name = 'batch_supporting_documents'
    columns_to_drop = {'preview_error', 'preview_pdf_data'}

    with schema_editor.connection.cursor() as cursor:
        existing_columns = {
            column.name
            for column in schema_editor.connection.introspection.get_table_description(cursor, table_name)
        }

    for column_name in columns_to_drop.intersection(existing_columns):
        with schema_editor.connection.cursor() as cursor:
            schema_editor.execute(
                schema_editor.sql_delete_column
                % {
                    'table': schema_editor.quote_name(table_name),
                    'column': schema_editor.quote_name(column_name),
                }
            )


class Migration(migrations.Migration):

    dependencies = [
        ('vfmBatchProcessing', '0011_remove_batchtransaction_batch_trans_benefic_fbd078_idx_and_more'),
    ]

    operations = [
        migrations.RunPython(drop_preview_columns_if_present, reverse_code=migrations.RunPython.noop),
    ]
