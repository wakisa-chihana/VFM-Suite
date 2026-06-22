from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('vfmBatchProcessing', '0014_batchnotification'),
    ]

    operations = [
        migrations.RenameField(
            model_name='batcht24submission',
            old_name='ofs_filename',
            new_name='csv_filename',
        ),
        migrations.RenameField(
            model_name='batcht24submission',
            old_name='ofs_sha256',
            new_name='csv_sha256',
        ),
        migrations.RenameField(
            model_name='batcht24submission',
            old_name='ofs_message',
            new_name='csv_message',
        ),
        migrations.AlterField(
            model_name='batcht24submission',
            name='csv_message',
            field=models.TextField(help_text='Exact CSV payload submitted to T24.'),
        ),
        migrations.RemoveIndex(
            model_name='batcht24submission',
            name='batch_t24_s_ofs_fil_626614_idx',
        ),
        migrations.AlterField(
            model_name='batch',
            name='t24_submitted_at',
            field=models.DateTimeField(
                blank=True,
                help_text='Timestamp when the CSV file was submitted to T24.',
                null=True,
            ),
        ),
        migrations.AddIndex(
            model_name='batcht24submission',
            index=models.Index(fields=['csv_filename'], name='batch_t24_s_csv_fil_f89f83_idx'),
        ),
    ]
