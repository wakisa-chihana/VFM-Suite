from django.db import models
from django.utils import timezone


class LoginAttempt(models.Model):
    username = models.CharField(max_length=150, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True, db_index=True)
    user_agent = models.CharField(max_length=500, blank=True)
    path = models.CharField(max_length=255, blank=True)
    success = models.BooleanField(default=False, db_index=True)
    failure_reason = models.CharField(max_length=120, blank=True)
    attempted_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = 'login_attempts'
        ordering = ['-attempted_at']
        indexes = [
            models.Index(fields=['username', '-attempted_at']),
            models.Index(fields=['ip_address', '-attempted_at']),
            models.Index(fields=['success', '-attempted_at']),
        ]

    def __str__(self):
        result = 'success' if self.success else 'failed'
        return f'{self.username or "unknown"} {result} at {self.attempted_at:%Y-%m-%d %H:%M:%S}'
