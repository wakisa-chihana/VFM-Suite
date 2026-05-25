from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('vfmDigitalSystem', '0031_rename_precobsubmission_to_cobreports'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='cobreports',
            options={
                'ordering': ['-created_at'],
                'verbose_name': 'COB report',
                'verbose_name_plural': 'COB reports',
            },
        ),
    ]