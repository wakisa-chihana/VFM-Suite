import logging

from celery import shared_task
from django.utils import timezone

from .modelsComponents.Audit import LoginAttempt

logger = logging.getLogger(__name__)


@shared_task(bind=True)
def purge_old_login_attempts(self):
    """Delete LoginAttempt records older than 30 days."""
    cutoff = timezone.now() - timezone.timedelta(days=30)
    deleted, _ = LoginAttempt.objects.filter(attempted_at__lt=cutoff).delete()
    logger.info('Purged %s login attempt record(s) older than 30 days.', deleted)
    return {'deleted': deleted}
