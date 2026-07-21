import uuid
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('vfmBatchProcessing', '0028_unique_t24_submission_per_batch'),
    ]

    operations = [
        migrations.CreateModel(
            name='GroupNotificationEmail',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('address', models.EmailField(max_length=254)),
                ('types', models.JSONField(default=list, help_text='List of event types: created, completed')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'db_table': 'batch_group_notification_emails',
                'ordering': ['created_at'],
            },
        ),
    ]
