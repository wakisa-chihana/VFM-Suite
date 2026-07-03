# Generated manually to prevent duplicate T24 file submissions per batch.

from django.db import migrations, models


def deduplicate_t24_submissions(apps, schema_editor):
    BatchT24Submission = apps.get_model('vfmBatchProcessing', 'BatchT24Submission')
    BatchT24ResultRecord = apps.get_model('vfmBatchProcessing', 'BatchT24ResultRecord')

    for batch_id in (
        BatchT24Submission.objects.values_list('batch_id', flat=True).distinct()
    ):
        submissions = list(BatchT24Submission.objects.filter(batch_id=batch_id).order_by('-created_at', '-id'))
        if len(submissions) <= 1:
            continue
        keep = submissions[0]
        remove_ids = [submission.id for submission in submissions[1:]]
        BatchT24ResultRecord.objects.filter(submission_id__in=remove_ids).update(submission=keep)
        BatchT24Submission.objects.filter(id__in=remove_ids).delete()


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('vfmBatchProcessing', '0027_unique_batch_name_ci'),
    ]

    operations = [
        migrations.RunPython(deduplicate_t24_submissions, noop_reverse),
        migrations.AddConstraint(
            model_name='batcht24submission',
            constraint=models.UniqueConstraint(fields=['batch'], name='unique_t24_submission_per_batch'),
        ),
    ]
