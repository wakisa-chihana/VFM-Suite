from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("vfmBatchProcessing", "0019_batcht24submission_results_file_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="batcht24submission",
            name="results_file_data",
            field=models.BinaryField(blank=True, null=True),
        ),
    ]
