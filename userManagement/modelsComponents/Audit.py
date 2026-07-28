import hashlib
import hmac
import os
import secrets
import string

from django.conf import settings
from django.db import models
from django.utils import timezone

MFA_CODE_EXPIRY_MINUTES = 10
TRUSTED_DEVICE_COOKIE_NAME = 'vfm_td'


def _trusted_device_expiry_hours() -> int:
    """Return the trusted-device expiry window in hours, honoring Django settings or env overrides."""
    raw_value = getattr(settings, 'TRUSTED_DEVICE_EXPIRY_HOURS', None)
    if raw_value in (None, ''):
        raw_value = os.environ.get('TRUSTED_DEVICE_EXPIRY_HOURS', '2')

    try:
        hours = int(str(raw_value).strip())
    except (TypeError, ValueError):
        return 2

    return hours if hours > 0 else 2


class LoginAttempt(models.Model):
    username = models.CharField(max_length=150, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True, db_index=True)
    user_agent = models.CharField(max_length=500, blank=True)
    path = models.CharField(max_length=255, blank=True)
    success = models.BooleanField(default=False, db_index=True)
    failure_reason = models.CharField(max_length=120, blank=True)
    is_locked = models.BooleanField(default=False, db_index=True)
    locked_reason = models.CharField(max_length=255, blank=True)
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
    # HMAC-SHA256 of the raw code — raw code is never stored
    code = models.CharField(max_length=64, db_index=True)
    created_at = models.DateTimeField(default=timezone.now)
    used = models.BooleanField(default=False)

    class Meta:
        db_table = 'mfa_tokens'
        ordering = ['-created_at']

    @staticmethod
    def generate_code() -> str:
        """Return a raw 6-character code (5 digits + 1 uppercase letter)."""
        digits = ''.join(secrets.choice(string.digits) for _ in range(5))
        letter = secrets.choice(string.ascii_uppercase)
        return digits + letter

    @staticmethod
    def hash_code(raw_code: str) -> str:
        """HMAC-SHA256 of the raw code keyed with SECRET_KEY."""
        key = settings.SECRET_KEY.encode()
        return hmac.new(key, raw_code.strip().upper().encode(), hashlib.sha256).hexdigest()

    def is_valid(self):
        expiry = self.created_at + timezone.timedelta(minutes=MFA_CODE_EXPIRY_MINUTES)
        return not self.used and timezone.now() <= expiry

    def __str__(self):
        return f'MFAToken for {self.user_id} at {self.created_at:%Y-%m-%d %H:%M:%S}'


class MFAResendAttempt(models.Model):
    user = models.ForeignKey(
        'userManagement.User',
        on_delete=models.CASCADE,
        related_name='mfa_resend_attempts',
    )
    attempt_number = models.IntegerField(default=1)  # 1st, 2nd, 3rd, 4th
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'mfa_resend_attempts'
        ordering = ['-created_at']

    @staticmethod
    def get_resend_timers():
        """Returns list of (attempt_num, seconds_to_wait) tuples."""
        return [(1, 30), (2, 240), (3, 600), (4, None)]  # 30s, 4m, 10m, lock

    @staticmethod
    def can_resend(user):
        """Returns (allowed, wait_seconds, attempt_num, is_locked)."""
        timers = MFAResendAttempt.get_resend_timers()
        latest = user.mfa_resend_attempts.first()
        
        if not latest:
            return True, 0, 1, False
        
        attempt_num = latest.attempt_number
        if attempt_num >= 4:
            return False, None, 4, True
        
        next_attempt_num = attempt_num + 1
        wait_seconds = dict(timers)[attempt_num]
        elapsed = (timezone.now() - latest.created_at).total_seconds()
        
        if elapsed >= wait_seconds:
            return True, 0, next_attempt_num, False
        
        return False, wait_seconds - elapsed, next_attempt_num, False


class TrustedDevice(models.Model):
    user = models.ForeignKey(
        'userManagement.User',
        on_delete=models.CASCADE,
        related_name='trusted_devices',
    )
    # HMAC-SHA256 of the raw cookie token — raw token is never stored
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    user_agent = models.CharField(max_length=500, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(db_index=True)
    is_revoked = models.BooleanField(default=False, db_index=True)

    class Meta:
        db_table = 'trusted_devices'
        ordering = ['-created_at']

    @staticmethod
    def generate_token() -> str:
        """Return a 32-byte (64 hex char) cryptographically random token."""
        return secrets.token_hex(32)

    @staticmethod
    def hash_token(raw_token: str) -> str:
        """HMAC-SHA256 of the raw token keyed with SECRET_KEY."""
        key = settings.SECRET_KEY.encode()
        return hmac.new(key, raw_token.encode(), hashlib.sha256).hexdigest()

    def is_valid(self) -> bool:
        return not self.is_revoked and timezone.now() <= self.expires_at

    @staticmethod
    def revoke_all_for_user(user) -> int:
        """Revoke every active trusted device for *user*. Returns count updated."""
        return user.trusted_devices.filter(is_revoked=False).update(is_revoked=True)

    @staticmethod
    def revoke_for_user_agent(user, user_agent: str) -> int:
        """Revoke any active trusted devices for *user* matching *user_agent*.

        Called before issuing a new token so the same browser never accumulates
        multiple valid trusted-device records.
        """
        return (
            user.trusted_devices
            .filter(is_revoked=False, user_agent=user_agent[:500])
            .update(is_revoked=True)
        )

    def __str__(self):
        return f'TrustedDevice for {self.user_id} expires {self.expires_at:%Y-%m-%d %H:%M:%S}'
