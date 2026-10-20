import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class COBRun(models.Model):
    class Status(models.TextChoices):
        STARTING = "starting", "Starting"
        RUNNING = "running", "Running"
        PAUSED = "paused", "Paused"
        WAITING = "waiting", "Waiting for operator"
        DONE = "done", "Completed"
        FAILED = "failed", "Failed"
        ABORTED = "aborted", "Aborted"
        INTERRUPTED = "interrupted", "Interrupted"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    environment = models.CharField(max_length=16)
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="cob_runs",
    )
    operator_name = models.CharField(max_length=150)
    host = models.CharField(max_length=255)
    remote_directory = models.CharField(max_length=255)
    status = models.CharField(
        max_length=16,
        choices=Status.choices,
        default=Status.STARTING,
        db_index=True,
    )
    steps = models.JSONField(default=list)
    current_step = models.PositiveIntegerField(null=True, blank=True)
    last_output_offset = models.PositiveBigIntegerField(default=0)
    last_event_offset = models.PositiveBigIntegerField(default=0)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-started_at"]
        indexes = [
            models.Index(fields=["environment", "-started_at"]),
            models.Index(fields=["status", "started_at"]),
        ]

    def __str__(self):
        return f"{self.environment} COB run {self.pk} ({self.status})"


class COBRunLog(models.Model):
    run = models.ForeignKey(COBRun, on_delete=models.CASCADE, related_name="logs")
    sequence = models.BigAutoField(primary_key=True)
    captured_at = models.DateTimeField(default=timezone.now, db_index=True)
    stream = models.CharField(max_length=16, default="stdout")
    content = models.TextField()

    class Meta:
        ordering = ["sequence"]
        indexes = [models.Index(fields=["run", "sequence"])]
