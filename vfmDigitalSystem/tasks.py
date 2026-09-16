import logging
from datetime import date

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from .models import Schedule, ActivityLog

logger = logging.getLogger(__name__)


@shared_task(bind=True)
def mark_completed_schedules(self):
    """Background sweep: mark schedules with end_date in the past as completed.

    This will set `is_active=False` for schedules whose `end_date` is before
    today and were left active. The backend's edit/delete protection relies on
    `end_date`/`is_edit_locked` so this helps keep the system consistent.
    """
    today = timezone.localdate()
    try:
        with transaction.atomic():
            qs = Schedule.objects.filter(is_active=True, end_date__isnull=False, end_date__lt=today)
            count = 0
            for sched in qs:
                sched.is_active = False
                sched.save(update_fields=['is_active', 'updated_at'])
                try:
                    ActivityLog.objects.create(
                        activity_type='schedule_paused',
                        title='Schedule Completed',
                        description=f'Auto-marked "{sched.name}" as completed (end_date {sched.end_date})',
                        schedule=sched,
                        user=None,
                        metadata={'auto_marked': True}
                    )
                except Exception:
                    logger.exception('Failed to log activity for schedule %s', sched.id)
                count += 1
    except Exception:
        logger.exception('Error while marking completed schedules')
        raise

    logger.info('mark_completed_schedules: marked %d schedules completed', count)
    return {'marked': count}
