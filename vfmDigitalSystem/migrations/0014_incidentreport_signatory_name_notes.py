from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("vfmDigitalSystem", "0013_incidentreport_signature_data"),
    ]

    operations = [
        migrations.AddField(
            model_name="incidentreport",
            name="signatory_name",
            field=models.CharField(
                blank=True,
                help_text="Name of the person signing the report",
                max_length=150,
            ),
        ),
        migrations.AddField(
            model_name="incidentreport",
            name="notes",
            field=models.TextField(
                blank=True,
                help_text="Additional notes or remarks for the incident report",
            ),
        ),
    ]
