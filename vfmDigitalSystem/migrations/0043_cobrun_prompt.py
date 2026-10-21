from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("vfmDigitalSystem", "0042_cobrunarchive_and_logs"),
    ]

    operations = [
        migrations.AddField(
            model_name="cobrun",
            name="prompt",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="cobrunarchive",
            name="prompt",
            field=models.TextField(blank=True, default=""),
        ),
    ]
