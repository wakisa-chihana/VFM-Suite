# Generated manually for durable T24 submission audit trail

import uuid
from django.db import migrations, models
import django.db.models.deletion
from django.conf import settings


class Migration(migrations.Migration):

    dependencies = [
        ("vfmBatchProcessing", "0008_batch_t24_ofs_filename_batch_t24_submitted_at_and_more"),
    ]

    operations = [
        migrations.CreateModel(
            name="BatchT24Submission",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("ofs_filename", models.CharField(db_index=True, max_length=255)),
                ("remote_path", models.CharField(blank=True, max_length=500)),
                ("ofs_sha256", models.CharField(db_index=True, max_length=64)),
                ("ofs_message", models.TextField(help_text="Exact OFS payload submitted to T24.")),
                ("transaction_count", models.PositiveIntegerField(default=0)),
                ("status", models.CharField(choices=[("created", "Created"), ("uploaded", "Uploaded"), ("results_applied", "Results Applied"), ("failed", "Failed"), ("manual_review", "Manual Review Required")], default="created", max_length=30)),
                ("uploaded_at", models.DateTimeField(blank=True, null=True)),
                ("results_received_at", models.DateTimeField(blank=True, null=True)),
                ("completed_at", models.DateTimeField(blank=True, null=True)),
                ("last_checked_at", models.DateTimeField(blank=True, null=True)),
                ("error_message", models.TextField(blank=True)),
                ("results_content", models.TextField(blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("batch", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="t24_submissions", to="vfmBatchProcessing.batch")),
            ],
            options={
                "db_table": "batch_t24_submissions",
                "ordering": ["-created_at"],
            },
        ),
        migrations.AddIndex(
            model_name="batcht24submission",
            index=models.Index(fields=["batch", "-created_at"], name="batch_t24_s_batch_i_6900d8_idx"),
        ),
        migrations.AddIndex(
            model_name="batcht24submission",
            index=models.Index(fields=["status", "uploaded_at"], name="batch_t24_s_status_65200e_idx"),
        ),
        migrations.AddIndex(
            model_name="batcht24submission",
            index=models.Index(fields=["ofs_filename"], name="batch_t24_s_ofs_fil_626614_idx"),
        ),
    ]
