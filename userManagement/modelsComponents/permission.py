import uuid
from django.db import models as dj_models


class Permission(dj_models.Model):
    """
    """
    id       = dj_models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name     = dj_models.CharField(max_length=120, help_text="Human-readable label")
    code     = dj_models.CharField(
        max_length=100,
        unique=True,
        db_index=True,
        help_text="Machine key used in code checks",
    )
    category = dj_models.CharField(
        max_length=60,
        db_index=True,
        help_text="Groups permissions in the admin UI",
    )
    description = dj_models.TextField(blank=True)
    created_at  = dj_models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label           = "userManagement"
        ordering            = ["category", "code"]
        verbose_name        = "Permission"
        verbose_name_plural = "Permissions"

    def __str__(self) -> str:
        return f"{self.code} ({self.name})"
