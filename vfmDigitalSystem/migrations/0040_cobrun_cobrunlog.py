import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("vfmDigitalSystem", "0039_cobautomationsettings_delete_serverconnection"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="COBRun",
            fields=[
                ("id", models.UUIDField(default=__import__("uuid").uuid4, editable=False, primary_key=True, serialize=False)),
                ("environment", models.CharField(max_length=16)),
                ("operator_name", models.CharField(max_length=150)),
                ("host", models.CharField(max_length=255)),
                ("remote_directory", models.CharField(max_length=255)),
                ("status", models.CharField(choices=[("starting", "Starting"), ("running", "Running"), ("paused", "Paused"), ("waiting", "Waiting for operator"), ("done", "Completed"), ("failed", "Failed"), ("aborted", "Aborted"), ("interrupted", "Interrupted")], db_index=True, default="starting", max_length=16)),
                ("steps", models.JSONField(default=list)),
                ("current_step", models.PositiveIntegerField(blank=True, null=True)),
                ("last_output_offset", models.PositiveBigIntegerField(default=0)),
                ("last_event_offset", models.PositiveBigIntegerField(default=0)),
                ("started_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("operator", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="cob_runs", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-started_at"]},
        ),
        migrations.AddIndex(
            model_name="cobrun",
            index=models.Index(fields=["environment", "-started_at"], name="vfmdigitals_cobrun_env_started_idx"),
        ),
        migrations.AddIndex(
            model_name="cobrun",
            index=models.Index(fields=["status", "started_at"], name="vfmdigitals_cobrun_status_started_idx"),
        ),
        migrations.CreateModel(
            name="COBRunLog",
            fields=[
                ("sequence", models.BigAutoField(primary_key=True, serialize=False)),
                ("captured_at", models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ("stream", models.CharField(default="stdout", max_length=16)),
                ("content", models.TextField()),
                ("run", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="logs", to="vfmDigitalSystem.cobrun")),
            ],
            options={"ordering": ["sequence"]},
        ),
        migrations.AddIndex(
            model_name="cobrunlog",
            index=models.Index(fields=["run", "sequence"], name="vfmdigitals_cobrunlog_run_seq_idx"),
        ),
    ]
