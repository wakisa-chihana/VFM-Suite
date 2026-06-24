from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("vfmBatchProcessing", "0020_batcht24submission_results_file_data"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="batcht24submission",
            name="results_file",
        ),
    ]
