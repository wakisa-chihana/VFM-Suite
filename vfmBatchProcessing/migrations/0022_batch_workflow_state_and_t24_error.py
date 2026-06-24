from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('vfmBatchProcessing', '0021_remove_batcht24submission_results_file'),
    ]

    operations = [
        migrations.AddField(
            model_name='batch',
            name='approval_workflow_state',
            field=models.CharField(choices=[('draft', 'Draft'), ('pending', 'Pending Approval'), ('fully_approved', 'Fully Approved'), ('rejected', 'Rejected'), ('cancelled', 'Cancelled')], db_index=True, default='draft', max_length=30),
        ),
        migrations.AddField(
            model_name='batch',
            name='processing_workflow_state',
            field=models.CharField(choices=[('processing', 'Processing'), ('completed', 'Completed'), ('failed', 'Failed')], db_index=True, default='processing', max_length=30),
        ),
        migrations.AddField(
            model_name='batch',
            name='t24_last_error',
            field=models.TextField(blank=True, default=''),
        ),
        migrations.AddField(
            model_name='batch',
            name='t24_last_error_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='batch',
            name='t24_submission_queued_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
