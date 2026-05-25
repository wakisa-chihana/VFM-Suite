from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('vfmDigitalSystem', '0032_alter_cobreports_options'),
    ]

    operations = [
        migrations.AddField(
            model_name='cobreports',
            name='screenshot_payload',
            field=models.JSONField(blank=True, default=list),
        ),
    ]
