import secrets
import string

from django.db import models
from django.utils import timezone

MFA_CODE_EXPIRY_MINUTES = 10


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


class MFAToken(models.Model):
    user = models.ForeignKey(
        'userManagement.User',
        on_delete=models.CASCADE,
        related_name='mfa_tokens',
    )
    code = models.CharField(max_length=6)  # 5 digits + 1 letter
    created_at = models.DateTimeField(default=timezone.now)
    used = models.BooleanField(default=False)

    class Meta:
        db_table = 'mfa_tokens'
        ordering = ['-created_at']

    @staticmethod
    def generate_code():
        digits = ''.join(secrets.choice(string.digits) for _ in range(5))
        letter = secrets.choice(string.ascii_uppercase)
        return digits + letter

    def is_valid(self):
        expiry = self.created_at + timezone.timedelta(minutes=MFA_CODE_EXPIRY_MINUTES)
        return not self.used and timezone.now() <= expiry

    def __str__(self):
        return f'MFAToken for {self.user_id} at {self.created_at:%Y-%m-%d %H:%M:%S}'
