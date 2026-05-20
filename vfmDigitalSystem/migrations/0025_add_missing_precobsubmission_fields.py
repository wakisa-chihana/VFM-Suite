# Manual migration to add missing fields to PreCOBSubmission
# These fields were added in migration 0024 but that migration was faked due to COBProcessDraft deletion issue

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("vfmDigitalSystem", "0024_remove_precobsubmission_checklist_data_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name='precobsubmission',
            name='completed_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='precobsubmission',
            name='for_date',
            field=models.DateField(
                blank=True,
                help_text='Business date this Pre-COB submission (or draft) belongs to',
                null=True,
            ),
        ),
        migrations.AddField(
            model_name='precobsubmission',
            name='is_completed',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='precobsubmission',
            name='max_unlocked_step',
            field=models.PositiveSmallIntegerField(default=1),
        ),
    ]
