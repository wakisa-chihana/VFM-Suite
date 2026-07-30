import logging

from celery import shared_task
from django.utils import timezone

from .modelsComponents.Audit import LoginAttempt, MFAResendAttempt, TrustedDevice

logger = logging.getLogger(__name__)


@shared_task(bind=True)
def purge_old_login_attempts(self):
    """Delete LoginAttempt records older than 30 days."""
    cutoff = timezone.now() - timezone.timedelta(days=30)
    deleted, _ = LoginAttempt.objects.filter(attempted_at__lt=cutoff).delete()
    logger.info('Purged %s login attempt record(s) older than 30 days.', deleted)
    return {'deleted': deleted}


@shared_task(bind=True)
def purge_expired_trusted_devices(self):
    """Revoke naturally-expired records first, then hard-delete old revoked ones.

    The two-step approach prevents a race condition where is_device_trusted()
    finds a record between the DELETE and the is_revoked=True update:
      1. Mark all non-revoked expired records as revoked (fast UPDATE).
      2. Hard-delete records that have been revoked for more than 7 days.
    """
    now = timezone.now()
    cutoff = now - timezone.timedelta(days=7)

    # Step 1: revoke expired-but-not-yet-revoked records
    revoked, _ = TrustedDevice.objects.filter(
        is_revoked=False,
        expires_at__lt=now,
    ).update(is_revoked=True), None
    revoked_count = revoked if isinstance(revoked, int) else 0

    # Step 2: hard-delete records revoked more than 7 days ago
    deleted, _ = TrustedDevice.objects.filter(
        is_revoked=True,
        expires_at__lt=cutoff,
    ).delete()

    total = revoked_count + deleted
    logger.info(
        'Trusted devices: revoked %s expired record(s), purged %s old record(s).',
        revoked_count,
        deleted,
    )
    return {'revoked': revoked_count, 'deleted': deleted}


@shared_task(bind=True)
def purge_old_mfa_resend_attempts(self):
    """Delete MFAResendAttempt records older than 1 hour.

    Stale records from a previous login session would otherwise cause
    can_resend() to incorrectly block resend attempts on a new session.
    The session-window filter in can_resend() (30 minutes) is the primary
    guard; this task is a secondary cleanup to keep the table small.
    """
    cutoff = timezone.now() - timezone.timedelta(hours=1)
    deleted, _ = MFAResendAttempt.objects.filter(created_at__lt=cutoff).delete()
    logger.info('Purged %s MFA resend attempt record(s) older than 1 hour.', deleted)
    return {'deleted': deleted}
