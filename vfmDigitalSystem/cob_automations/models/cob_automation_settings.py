from django.db import models


class COBAutomationSettings(models.Model):
    """Persisted COB automation configuration for one server environment."""

    class Environment(models.TextChoices):
        LIVE = "live", "Live"
        TRAINING = "training", "Training"

    environment = models.CharField(
        max_length=16,
        choices=Environment.choices,
        unique=True,
    )
    configuration = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["environment"]
        verbose_name = "COB automation settings"
        verbose_name_plural = "COB automation settings"

    def __str__(self):
        return f"{self.get_environment_display()} COB automation settings"
