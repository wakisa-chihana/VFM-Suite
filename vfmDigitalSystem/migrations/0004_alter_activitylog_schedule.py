from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("vfmDigitalSystem", "0003_schedule_end_date"),
    ]

    operations = [
        migrations.AlterField(
            model_name="activitylog",
            name="schedule",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="activities",
                to="vfmDigitalSystem.schedule",
            ),
        ),
    ]
