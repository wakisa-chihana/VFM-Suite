from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("vfmDigitalSystem", "0015_backfill_incidentreport_signatory_name"),
    ]

    operations = [
        migrations.AddField(
            model_name="incidentreport",
            name="evidence_image_data",
            field=models.TextField(
                blank=True,
                help_text="Base64 encoded evidence screenshot pasted or uploaded during submission",
            ),
        ),
    ]
