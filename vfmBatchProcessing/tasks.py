import logging

from celery import shared_task
from django.db.models import Prefetch

from .models import Batch, BatchApprovalGroup, BatchApprovalMember
from .notifications import notify_assigned_approvers, notify_suspicious_duplicate_batch

logger = logging.getLogger(__name__)


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=300,
    retry_jitter=True,
    max_retries=5,
)
def send_batch_submission_notifications(self, batch_id, similar_batch_ids=None):
    """Send approval and duplicate-warning emails outside the submit request."""
    similar_batch_ids = similar_batch_ids or []
    batch = (
        Batch.objects
        .select_related('created_by')
        .prefetch_related(
            Prefetch(
                'approval_groups',
                queryset=BatchApprovalGroup.objects.prefetch_related(
                    Prefetch(
                        'members',
                        queryset=BatchApprovalMember.objects.select_related('user'),
                    )
                ),
            )
        )
        .get(pk=batch_id)
    )
    similar_batches = []
    if similar_batch_ids:
        existing_by_id = Batch.objects.in_bulk(similar_batch_ids)
        similar_batches = [
            {'batch': existing_by_id[batch_pk], 'reason': 'possible duplicate batch'}
            for batch_pk in similar_batch_ids
            if batch_pk in existing_by_id
        ]

    approval_count = notify_assigned_approvers(batch, raise_on_failure=True)
    duplicate_count = 0
    if similar_batches:
        duplicate_count = notify_suspicious_duplicate_batch(batch, similar_batches)

    logger.info(
        'Sent batch submission notifications for batch %s: approver_emails=%s duplicate_emails=%s',
        batch_id,
        approval_count,
        duplicate_count,
    )
    return {'approval_emails': approval_count, 'duplicate_emails': duplicate_count}
