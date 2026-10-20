from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models


class ServerConnection(models.Model):
    """Non-secret SSH connection settings for a COB server environment."""

    class Environment(models.TextChoices):
        LIVE = "live", "Live"
        TRAINING = "training", "Training"

    environment = models.CharField(
        max_length=16,
        choices=Environment.choices,
        unique=True,
    )
    host = models.CharField(max_length=255)
    port = models.PositiveIntegerField(
        default=22,
        validators=[MinValueValidator(1), MaxValueValidator(65535)],
    )
    linux_username = models.CharField(max_length=64)
    ssh_key_path = models.CharField(max_length=512, blank=True)
    sudo_user = models.CharField(max_length=64)
    jbase_shell = models.CharField(max_length=100, default="jsh")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["environment"]
        verbose_name = "server connection"
        verbose_name_plural = "server connections"

    def __str__(self):
        return f"{self.get_environment_display()} server connection"
