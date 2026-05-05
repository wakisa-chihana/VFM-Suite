import uuid
from django.conf import settings
from django.db import models
from django.utils import timezone
from .roles import Role


class UserRole(models.Model):
    """

    """

    id          = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user        = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="user_roles")
    role        = models.ForeignKey(Role,                        on_delete=models.CASCADE, related_name="user_roles")
    assigned_at = models.DateTimeField(auto_now_add=True)
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="roles_granted",
    )
    expires_at  = models.DateTimeField(
        null=True, blank=True,
        db_index=True,
        help_text="NULL = permanent. Set a date for temporary role grants.",
    )

    class Meta:
        app_label           = "userManagement"
        unique_together     = [("user", "role")]
        verbose_name        = "User role"
        verbose_name_plural = "User roles"

    def __str__(self) -> str:
        return f"{self.user} → {self.role}"

    @property
    def is_active(self) -> bool:
        """False if the role grant has passed its expiry date."""
        if self.expires_at is None:
            return True
        return timezone.now() < self.expires_at
