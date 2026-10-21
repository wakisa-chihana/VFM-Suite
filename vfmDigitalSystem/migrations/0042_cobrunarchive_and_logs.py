import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("vfmDigitalSystem", "0041_rename_vfmdigitals_cobrun_env_started_idx_vfmdigitals_environ_495d60_idx_and_more"),
    ]

    operations = [
        migrations.CreateModel(
            name="COBRunArchive",
            fields=[
                ("id", models.UUIDField(editable=False, primary_key=True, serialize=False)),
                ("environment", models.CharField(max_length=16)),
                ("operator_name", models.CharField(max_length=150)),
                ("host", models.CharField(max_length=255)),
                ("remote_directory", models.CharField(max_length=255)),
                ("status", models.CharField(max_length=16)),
                ("steps", models.JSONField(default=list)),
                ("current_step", models.PositiveIntegerField(blank=True, null=True)),
                ("started_at", models.DateTimeField()),
                ("finished_at", models.DateTimeField(blank=True, null=True)),
                ("archived_at", models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
            ],
            options={
                "verbose_name": "Archived COB run",
                "verbose_name_plural": "Archived COB runs",
                "ordering": ["-started_at"],
            },
        ),
        migrations.CreateModel(
            name="COBRunLogArchive",
            fields=[
                ("sequence", models.BigIntegerField(primary_key=True, serialize=False)),
                ("captured_at", models.DateTimeField(db_index=True)),
                ("stream", models.CharField(max_length=16)),
                ("content", models.TextField()),
                ("run", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="logs", to="vfmDigitalSystem.cobrunarchive")),
            ],
            options={
                "verbose_name": "Archived COB run log",
                "verbose_name_plural": "Archived COB run logs",
                "ordering": ["sequence"],
            },
        ),
    ]
