# Manual migration to add missing fields to PreCOBSubmission
# These fields were added in migration 0024 but that migration was faked due to COBProcessDraft deletion issue

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("vfmDigitalSystem", "0024_remove_precobsubmission_checklist_data_and_more"),
    ]

    operations = []
