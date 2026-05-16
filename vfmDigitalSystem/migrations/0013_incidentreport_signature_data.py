from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("vfmDigitalSystem", "0012_merge_0010_incidentreport_0011_cobprocessdraft"),
    ]

    operations = [
        migrations.AddField(
            model_name="incidentreport",
            name="signature_data",
            field=models.TextField(
                blank=True,
                help_text="Base64 encoded signature image captured during submission",
            ),
        ),
    ]
