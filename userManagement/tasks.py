import logging

from celery import shared_task
from django.utils import timezone

from .modelsComponents.Audit import LoginAttempt, TrustedDevice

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
    """Delete TrustedDevice records that have expired or been revoked for over 7 days."""
    cutoff = timezone.now() - timezone.timedelta(days=7)
    deleted, _ = TrustedDevice.objects.filter(
        is_revoked=True,
        expires_at__lt=cutoff,
    ).delete()
    # Also hard-delete naturally expired (non-revoked) records older than 7 days
    expired, _ = TrustedDevice.objects.filter(
        is_revoked=False,
        expires_at__lt=cutoff,
    ).delete()
    total = deleted + expired
    logger.info('Purged %s expired/revoked trusted device record(s).', total)
    return {'deleted': total}
