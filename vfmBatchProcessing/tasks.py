import hashlib
import logging
import random
from datetime import timedelta

from celery import shared_task
from django.db import transaction
from django.db import models
from django.db.models import Prefetch
from django.contrib.auth import get_user_model
from django.utils import timezone

from vfmSuite import logging_utils as ev

from .models import Batch, BatchApprovalGroup, BatchApprovalMember, BatchT24ResultRecord, BatchT24Submission
from .notifications import (
    notify_assigned_approvers,
    notify_batch_approval_otp,
    notify_batch_completed_to_creator,
    notify_batch_status_to_creator,
    notify_partial_approval_to_creator,
    notify_suspicious_duplicate_batch,
    notify_t24_result_in_app,
)
from .realtime import broadcast_authoriser_batch_update
from .t24_integration import (
    _get_ssh_client,
    apply_results_to_transactions,
    fetch_result_file_sftp,
    insert_t24_result_records,
    parse_results_file,
)

logger = logging.getLogger(__name__)

T24_RETRY_INTERVAL_SECONDS = 120

# In-memory (per worker process) count of consecutive "result file not
# available yet" sweeps per batch. Only used to throttle log output via
# ev.result_pending(); it has no effect on processing.
_RESULT_PENDING_ATTEMPTS = {}


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=300,
    retry_jitter=True,
    max_retries=5,
)
def send_batch_approval_otp(self, batch_id, recipient_email, approver_name, otp_code, expiry_minutes=5):
    """Deliver an approval OTP outside the HTTP request."""
    try:
        batch = Batch.objects.get(pk=batch_id)
    except Batch.DoesNotExist:
        logger.warning('Skipping OTP delivery for missing batch %s.', batch_id)
        return 0

    return notify_batch_approval_otp(
        recipient_email,
        batch,
        approver_name,
        otp_code,
        expiry_minutes=expiry_minutes,
    )


@shared_task(
    bind=True,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_backoff_max=300,
    retry_jitter=True,
    max_retries=5,
)
def send_batch_approval_notifications(self, batch_id, approver_id, is_fully_approved):
    """Send creator approval notifications outside the approval request."""
    try:
        batch = Batch.objects.select_related('created_by').get(pk=batch_id)
        approver = get_user_model().objects.get(pk=approver_id)
    except (Batch.DoesNotExist, get_user_model().DoesNotExist):
        logger.warning('Skipping approval notification for missing batch or user: batch=%s user=%s', batch_id, approver_id)
        return 0

    if is_fully_approved:
        return notify_batch_status_to_creator(batch, 'approved')
    return notify_partial_approval_to_creator(batch, approver)


def calculate_t24_retry_delay(retry_count: int) -> int:
    """
    Schedule every T24 retry approximately 2 minutes after the
    previous failure, with 10% random jitter.

    Base delay: 120 seconds (2 minutes)
    Jitter: ±12 seconds
    """
    base_delay = T24_RETRY_INTERVAL_SECONDS
    jitter = max(1, int(base_delay * 0.1))

    return max(
        1,
        base_delay + random.randint(-jitter, jitter)
    )

def is_retryable_t24_error(exc: Exception) -> bool:
    message = str(exc).lower()
    retryable_markers = (
        'cannot connect to t24 server',
        'connection refused',
        'connection timed out',
        'timed out',
        'timeout',
        'network is unreachable',
        'no route to host',
        'temporary failure',
        'ssh exception',
        'ssh connection failed',
        'sftp',
        'socket error',
        'connection reset',
        'broken pipe',
    )
    return any(marker in message for marker in retryable_markers)


def mark_batch_pending_retry(batch_id, error_message: str):
    """
    Put a T24 batch into an indefinite retry state.

    T24 connectivity failures are temporary. The batch will continue
    retrying until T24 becomes available and submission succeeds.

    t24_retry_count is only an attempt counter. It is NOT a retry limit.
    """
    with transaction.atomic():
        batch = Batch.objects.select_for_update().get(pk=batch_id)

        retry_count = batch.t24_retry_count + 1
        now = timezone.now()

        batch.t24_last_error = error_message[:2000]
        batch.t24_last_error_at = now
        batch.t24_retry_count = retry_count
        batch.t24_submission_queued_at = (
            batch.t24_submission_queued_at or now
        )

        # Never permanently fail a batch because of retry count.
        batch.status = Batch.Status.PENDING_RETRY
        batch.processing_workflow_state = Batch.ProcessingWorkflowState.FAILED

        # Retry approximately every 2 minutes.
        batch.t24_next_retry_at = (
            now + timedelta(
                seconds=calculate_t24_retry_delay(retry_count)
            )
        )

        batch.save(update_fields=[
            'status',
            'processing_workflow_state',
            't24_last_error',
            't24_last_error_at',
            't24_retry_count',
            't24_next_retry_at',
            't24_submission_queued_at',
            'updated_at',
        ])

        transaction.on_commit(
            lambda batch_id=batch.id: broadcast_authoriser_batch_update(
                batch_id,
                'T24 unavailable; batch queued for automatic retry',
            )
        )

        return batch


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
    try:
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
    except Batch.DoesNotExist:
        logger.warning(
            'Skipping stale batch notification task for missing batch %s.',
            batch_id,
        )
        return {'approval_emails': 0, 'duplicate_emails': 0, 'stale': True}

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


@shared_task(bind=True)
def flush_email_outbox(self):
    """Retry all pending/failed outbox emails. Runs every 2 minutes via Celery beat."""
    from django.core.mail import get_connection
    from django.utils import timezone
    from .models import EmailOutbox
    from .notifications import _get_email_connection

    now = timezone.now()
    qs = EmailOutbox.objects.filter(
        status__in=(EmailOutbox.Status.PENDING, EmailOutbox.Status.FAILED),
        send_after__lte=now,
        retry_count__lt=models.F('max_retries'),
    ).order_by('created_at')[:50]

    rows = list(qs)
    if not rows:
        return {'flushed': 0, 'failed': 0}

    flushed = failed = 0
    try:
        connection = _get_email_connection()
        connection.open()
    except Exception as exc:
        logger.exception('flush_email_outbox: cannot open SMTP connection: %s', exc)
        EmailOutbox.objects.filter(pk__in=[r.pk for r in rows]).update(
            retry_count=models.F('retry_count') + 1,
            last_error=str(exc)[:500],
            send_after=now + timedelta(minutes=5),
        )
        return {'flushed': 0, 'failed': len(rows)}

    try:
        for row in rows:
            try:
                from django.core.mail import EmailMultiAlternatives
                msg = EmailMultiAlternatives(
                    subject=row.subject,
                    body=row.text_body,
                    from_email=row.from_email,
                    to=[row.recipient],
                    reply_to=[row.reply_to] if row.reply_to else None,
                    headers=row.headers or {},
                    connection=connection,
                )
                if row.html_body:
                    msg.attach_alternative(row.html_body, 'text/html')
                msg.send()
                row.status = EmailOutbox.Status.SENT
                row.sent_at = timezone.now()
                row.last_error = ''
                flushed += 1
            except Exception as exc:
                row.retry_count += 1
                row.last_error = str(exc)[:500]
                row.status = EmailOutbox.Status.FAILED if row.retry_count >= row.max_retries else EmailOutbox.Status.PENDING
                row.send_after = timezone.now() + timedelta(minutes=5 * row.retry_count)
                failed += 1
                logger.warning('flush_email_outbox: failed to send to %s (attempt %s): %s', row.recipient, row.retry_count, exc)
            finally:
                row.save(update_fields=['status', 'sent_at', 'retry_count', 'last_error', 'send_after'])
    finally:
        try:
            connection.close()
        except Exception:
            pass

    # Only surface this line when something was actually sent or failed.
    (logger.info if (flushed or failed) else logger.debug)(
        'flush_email_outbox: flushed=%s failed=%s', flushed, failed
    )
    return {'flushed': flushed, 'failed': failed}


@shared_task(bind=True)
def submit_approved_batch_to_t24(self, batch_id):
    """Submit an approved batch to T24 outside the user approval request."""
    from .t24_integration import send_batch_to_t24

    with transaction.atomic():
        batch = Batch.objects.select_for_update().get(pk=batch_id)
        existing_submission = batch.t24_submissions.order_by('-created_at').first()
        if batch.t24_csv_filename or existing_submission:
            logger.warning(
                'Skipping duplicate T24 upload for batch %s because a T24 submission already exists. filename=%s submission=%s status=%s',
                batch_id,
                batch.t24_csv_filename,
                getattr(existing_submission, 'id', None),
                getattr(existing_submission, 'status', None),
            )
            transaction.on_commit(
                lambda bid=batch.id: broadcast_authoriser_batch_update(
                    bid,
                    'Batch already submitted to T24; duplicate upload prevented',
                )
            )
            return {
                'submitted': False,
                'duplicate_prevented': True,
                'status': batch.status,
                't24_csv_filename': batch.t24_csv_filename or getattr(existing_submission, 'csv_filename', ''),
                't24_submission_id': str(existing_submission.id) if existing_submission else None,
            }
        if batch.status not in (Batch.Status.APPROVED, Batch.Status.PENDING_RETRY):
            logger.info('Skipping T24 submit for batch %s because status is %s.', batch_id, batch.status)
            return {'submitted': False, 'status': batch.status}
        batch.processing_workflow_state = Batch.ProcessingWorkflowState.PROCESSING
        batch.t24_submission_queued_at = batch.t24_submission_queued_at or timezone.now()
        batch.t24_last_error = ''
        batch.t24_last_error_at = None
        batch.t24_next_retry_at = None
        batch.save(update_fields=['processing_workflow_state', 't24_submission_queued_at', 't24_last_error', 't24_last_error_at', 't24_next_retry_at', 'updated_at'])
        transaction.on_commit(lambda bid=batch.id: broadcast_authoriser_batch_update(bid, 'Submitting batch to T24'))

    try:
        batch = Batch.objects.get(pk=batch_id)
        send_batch_to_t24(batch, wait_for_results=False)
        batch.refresh_from_db()
        if batch.status == Batch.Status.PROCESSING:
            batch.status = Batch.Status.APPROVED
            batch.processing_workflow_state = Batch.ProcessingWorkflowState.PROCESSING
            batch.save(update_fields=['status', 'processing_workflow_state', 'updated_at'])
            broadcast_authoriser_batch_update(batch.id, 'Batch submitted to T24; awaiting results')
        return {'submitted': True, 'status': batch.status}
    except Exception as exc:
        error_message = (
            str(exc)
            or 'T24 submission failed. See worker logs for details.'
        )

        # REASON:
        # T24 connectivity failures are handled by our own database-based
        # retry mechanism. The batch is placed into PENDING_RETRY and the
        # retry scheduler will try again approximately every 2 minutes.
        retry_batch = mark_batch_pending_retry(batch_id, error_message)

        # One red FAILED card + WARN retry line + ERROR line (with traceback
        # in the log file) replaces the old logger.exception(...) call.
        ev.failed(
            retry_batch.reference_number,
            error_message,
            rows=retry_batch.transactions.filter(is_valid=True).count(),
            attempt=retry_batch.t24_retry_count,
            max_attempts='unlimited',
            retry_in=max(0, int((retry_batch.t24_next_retry_at - timezone.now()).total_seconds())),
            exc_info=True,
        )

        # Do not raise the exception here. The retry has already been
        # scheduled through PENDING_RETRY, so the current Celery task
        # should finish normally and avoid being reported as failed.
        return {
            'submitted': False,
            'retry_scheduled': True,
            'status': Batch.Status.PENDING_RETRY,
            'error': error_message,
        }


def _get_due_t24_retry_batch_ids():
    return list(
        Batch.objects.filter(
            status=Batch.Status.PENDING_RETRY,
            t24_next_retry_at__lte=timezone.now(),
            t24_submissions__isnull=True,
            t24_csv_filename='',
        ).values_list('id', flat=True)
    )


def _result_file_is_complete_and_stable(
    submission,
    result_file_name: str,
    results_content: str,
    expected_count: int,
    received_count: int,
) -> bool:
    """Record a T24 result-file observation and accept only a stable full file.

    T24 can expose a results file before it has finished appending all rows.
    The automatic sweep therefore observes a complete file once, then accepts
    it only when the exact same bytes are returned by the following sweep.
    No transaction or result record is changed while a file is incomplete or
    still changing.
    """
    results_bytes = results_content.encode('utf-8')
    results_sha256 = hashlib.sha256(results_bytes).hexdigest()
    was_observed_unchanged = (
        submission.results_filename == result_file_name
        and submission.results_sha256 == results_sha256
    )
    is_complete = received_count == expected_count

    submission.results_content = results_content
    submission.results_file_data = results_bytes
    submission.results_filename = result_file_name
    submission.results_sha256 = results_sha256
    submission.last_checked_at = timezone.now()

    if not is_complete:
        submission.error_message = (
            f'Awaiting complete T24 results: expected {expected_count} row(s), '
            f'received {received_count}. The file will be checked again.'
        )
    elif not was_observed_unchanged:
        submission.error_message = (
            f'T24 returned all {expected_count} result row(s); waiting for a '
            'second unchanged file check before applying them.'
        )
    else:
        submission.error_message = ''

    # A non-final observation must remain eligible for the next result sweep.
    if submission.status != BatchT24Submission.Status.RESULTS_APPLIED:
        submission.status = BatchT24Submission.Status.UPLOADED

    submission.save(update_fields=[
        'results_content', 'results_file_data', 'results_filename',
        'results_sha256', 'last_checked_at', 'status', 'error_message',
        'updated_at',
    ])

    return is_complete and was_observed_unchanged


@shared_task(bind=True)
def retry_due_t24_submissions(self):
    """Requeue batches that are waiting for a T24 retry window."""
    due_batches = _get_due_t24_retry_batch_ids()

    queued = 0
    queued_batch_ids = []
    for batch_id in due_batches:
        submit_approved_batch_to_t24.delay(str(batch_id))
        queued += 1
        queued_batch_ids.append(str(batch_id))

    summary = {'due': len(due_batches), 'queued': queued, 'batch_ids': queued_batch_ids}
    # Runs every minute: stay quiet unless something was actually queued.
    (logger.info if queued else logger.debug)(
        'T24 retry sweep complete: due_batches=%s queued_submissions=%s batch_ids=%s',
        summary['due'],
        summary['queued'],
        summary['batch_ids'],
    )
    return summary


@shared_task(bind=True)
def check_t24_reachability_and_retry_pending_batches(self):
    """Quick health-check that triggers retries when T24 is reachable again."""
    due_before_check = _get_due_t24_retry_batch_ids()
    # Runs every minute: stay quiet unless retries are actually waiting.
    (logger.info if due_before_check else logger.debug)(
        'T24 health check starting: %s pending retry batch(es) due for submission. batch_ids=%s',
        len(due_before_check),
        [str(batch_id) for batch_id in due_before_check],
    )
    client = None
    try:
        client = _get_ssh_client()
        client.close()
        summary = retry_due_t24_submissions()
        (logger.info if summary.get('queued', 0) else logger.debug)(
            'T24 health check reachable; queued %s of %s due pending retry batch(es). batch_ids=%s',
            summary.get('queued', 0),
            summary.get('due', 0),
            summary.get('batch_ids', []),
        )
        return {'reachable': True, **summary}
    except Exception as exc:
        # Unreachable T24 is worth a WARN only when batches are waiting on it.
        (logger.warning if due_before_check else logger.debug)(
            'T24 health check failed; retries remain queued: %s', exc
        )
        return {'reachable': False, 'error': str(exc)}
    finally:
        try:
            if client:
                client.close()
        except Exception:
            pass


@shared_task(bind=True)
def process_approved_t24_batch_results(self):
    """
    Periodically check T24 result files for every submitted batch.

    This is intentionally one sweep task instead of one Celery task per batch:
    each run claims APPROVED batches as PROCESSING, re-checks existing
    PROCESSING batches, and only completes a batch when its own
    Results_for__<submitted_csv_filename> file is available.
    """
    # Deliberately only sweep APPROVED and PROCESSING batches. Keep this
    # allow-list explicit so future status additions are ignored by default.
    eligible_statuses = (Batch.Status.APPROVED, Batch.Status.PROCESSING)
    candidate_ids = list(
        Batch.objects
        .filter(status__in=eligible_statuses)
        .exclude(t24_csv_filename='')
        .values_list('id', flat=True)
    )

    summary = {'checked': 0, 'completed': 0, 'failed': 0, 'pending': 0, 'skipped': 0}
    if not candidate_ids:
        logger.debug('T24 result sweep: no APPROVED/PROCESSING batches found.')
        return summary

    try:
        ssh = _get_ssh_client()
    except Exception as exc:
        logger.exception('T24 result sweep: cannot connect to T24 server: %s', exc)
        raise

    try:
        for batch_id in candidate_ids:
            try:
                with transaction.atomic():
                    batch = Batch.objects.select_for_update().get(pk=batch_id)
                    if batch.status == Batch.Status.APPROVED:
                        batch.status = Batch.Status.PROCESSING
                        batch.save(update_fields=['status', 'updated_at'])
                        transaction.on_commit(lambda batch_id=batch.id: broadcast_authoriser_batch_update(batch_id, 'Batch status changed to processing'))
                    elif batch.status == Batch.Status.PROCESSING:
                        pass
                    else:
                        summary['skipped'] += 1
                        logger.debug(
                            'Batch %s skipped by T24 result sweep because status %s is not eligible.',
                            batch.reference_number,
                            batch.status,
                        )
                        continue

                    filename = batch.t24_csv_filename
                    if not filename:
                        batch.status = Batch.Status.FAILED
                        batch.save(update_fields=['status', 'updated_at'])
                        transaction.on_commit(lambda batch_id=batch.id: broadcast_authoriser_batch_update(batch_id, 'Batch status changed to failed'))
                        summary['failed'] += 1
                        logger.error('Batch %s has no stored T24 CSV filename.', batch.reference_number)
                        continue

                summary['checked'] += 1
                result_file = fetch_result_file_sftp(batch, filename, ssh)
                if result_file is None:
                    summary['pending'] += 1
                    # WARN on the 1st and every 10th miss, DEBUG in between.
                    attempt = _RESULT_PENDING_ATTEMPTS.get(batch_id, 0) + 1
                    _RESULT_PENDING_ATTEMPTS[batch_id] = attempt
                    ev.result_pending(batch.reference_number, filename, attempt)
                    continue
                _RESULT_PENDING_ATTEMPTS.pop(batch_id, None)

                result_path, results_content = result_file
                results = parse_results_file(results_content)
                if not results:
                    raise ValueError(f'T24 result file {result_path} is empty or could not be parsed.')

                with transaction.atomic():
                    locked = Batch.objects.select_for_update().get(pk=batch_id)
                    if locked.status != Batch.Status.PROCESSING:
                        summary['skipped'] += 1
                        logger.warning(
                            'Batch %s changed status to %s before result insert; skipping.',
                            locked.reference_number,
                            locked.status,
                        )
                        continue

                    submission = (
                        locked.t24_submissions
                        .select_for_update()
                        .filter(csv_filename=filename)
                        .order_by('-created_at')
                        .first()
                    )
                    if not submission:
                        submission = BatchT24Submission.objects.create(
                            batch=locked,
                            csv_filename=filename,
                            remote_path='',
                            csv_sha256='',
                            csv_message='',
                            transaction_count=locked.transactions.filter(is_valid=True).count(),
                            status=BatchT24Submission.Status.UPLOADED,
                            uploaded_at=locked.t24_submitted_at,
                        )

                    result_file_name = result_path.rsplit('/', 1)[-1]
                    expected_result_count = locked.transactions.filter(is_valid=True).count()
                    if not _result_file_is_complete_and_stable(
                        submission,
                        result_file_name,
                        results_content,
                        expected_result_count,
                        len(results),
                    ):
                        summary['pending'] += 1
                        logger.info(
                            'Batch %s: deferring T24 result application; expected %s row(s), '
                            'received %s, and the complete file must be unchanged on the next check.',
                            locked.reference_number,
                            expected_result_count,
                            len(results),
                        )
                        continue

                    existing_records_qs = BatchT24ResultRecord.objects.filter(batch=locked)
                    existing_record_count = existing_records_qs.count()
                    if (
                        submission.status == BatchT24Submission.Status.RESULTS_APPLIED
                        and existing_record_count == expected_result_count
                    ):
                        existing_results = [
                            {
                                'success': record.success,
                                'ft_id': record.ft_id,
                                'error_message': record.error_message,
                                'status': record.status,
                            }
                            for record in existing_records_qs.order_by('row_number')
                        ]
                        success_count, failure_count = apply_results_to_transactions(locked, existing_results or results)
                        locked.status = Batch.Status.COMPLETED
                        locked.processing_workflow_state = Batch.ProcessingWorkflowState.COMPLETED if failure_count == 0 else Batch.ProcessingWorkflowState.FAILED
                        locked.processed_at = locked.processed_at or timezone.now()
                        locked.save(update_fields=['status', 'processing_workflow_state', 'processed_at', 'updated_at'])
                        transaction.on_commit(lambda batch_id=locked.id: broadcast_authoriser_batch_update(batch_id, 'Batch status changed to completed'))
                        summary['completed'] += 1
                        logger.debug('Batch %s already had T24 result records; re-applied transaction statuses and marked COMPLETED.', locked.reference_number)
                        continue

                    if existing_record_count:
                        # A prior interrupted/legacy automatic attempt may have
                        # retained only part of this file. The full, stable file
                        # has now been confirmed, so replace that partial set.
                        existing_records_qs.delete()
                        logger.warning(
                            'Batch %s: replaced %s pre-existing T24 result record(s) '
                            'with the confirmed complete result file.',
                            locked.reference_number,
                            existing_record_count,
                        )

                    inserted_count = insert_t24_result_records(locked, submission, results, result_file_name)
                    success_count, failure_count = apply_results_to_transactions(locked, results)
                    results_bytes = results_content.encode('utf-8')
                    submission.results_content = results_content
                    submission.results_file_data = results_bytes
                    submission.results_filename = result_file_name
                    submission.results_sha256 = hashlib.sha256(results_bytes).hexdigest()
                    submission.results_received_at = timezone.now()
                    submission.last_checked_at = timezone.now()
                    submission.completed_at = timezone.now()
                    submission.status = BatchT24Submission.Status.RESULTS_APPLIED
                    submission.error_message = '' if failure_count == 0 else f'{failure_count} T24 transaction(s) failed.'
                    submission.save(update_fields=[
                        'results_content', 'results_file_data', 'results_filename', 'results_sha256',
                        'results_received_at', 'last_checked_at', 'completed_at',
                        'status', 'error_message', 'updated_at',
                    ])

                    locked.status = Batch.Status.COMPLETED
                    locked.processing_workflow_state = Batch.ProcessingWorkflowState.COMPLETED if failure_count == 0 else Batch.ProcessingWorkflowState.FAILED
                    locked.processed_at = timezone.now()
                    locked.save(update_fields=['status', 'processing_workflow_state', 'processed_at', 'updated_at'])
                    transaction.on_commit(lambda batch_id=locked.id: broadcast_authoriser_batch_update(batch_id, 'Batch status changed to completed'))
                    transaction.on_commit(lambda batch_id=locked.id, success_count=success_count, failure_count=failure_count: notify_batch_completed_to_creator(Batch.objects.get(id=batch_id), success_count=success_count, failure_count=failure_count))
                    notify_t24_result_in_app(locked, success_count=success_count, failure_count=failure_count)

                summary['completed'] += 1
                # The COMPLETED card was already printed by apply_results_to_transactions.
                logger.debug(
                    'Batch %s: T24 results processed from %s (%s records inserted, %s succeeded, %s failed).',
                    batch.reference_number,
                    result_path,
                    inserted_count,
                    success_count,
                    failure_count,
                )

            except Exception as exc:
                summary['failed'] += 1
                logger.exception('T24 result processing failed for batch %s: %s', batch_id, exc)
                try:
                    with transaction.atomic():
                        failed_batch = Batch.objects.select_for_update().get(pk=batch_id)
                        if failed_batch.status in [Batch.Status.APPROVED, Batch.Status.PROCESSING]:
                            failed_batch.processing_workflow_state = Batch.ProcessingWorkflowState.FAILED
                            failed_batch.t24_last_error = str(exc)[:2000]
                            failed_batch.t24_last_error_at = timezone.now()
                            failed_batch.save(update_fields=['processing_workflow_state', 't24_last_error', 't24_last_error_at', 'updated_at'])
                            transaction.on_commit(lambda batch_id=failed_batch.id: broadcast_authoriser_batch_update(batch_id, 'T24 result retrieval failed; will retry'))
                        submission = failed_batch.t24_submissions.order_by('-created_at').first()
                        if submission and submission.status != BatchT24Submission.Status.RESULTS_APPLIED:
                            submission.status = BatchT24Submission.Status.FAILED
                            submission.error_message = str(exc)[:1000]
                            submission.completed_at = timezone.now()
                            submission.save(update_fields=['status', 'error_message', 'completed_at', 'updated_at'])
                except Exception:
                    logger.exception('Could not mark batch %s as FAILED after result processing error.', batch_id)
    finally:
        try:
            ssh.close()
        except Exception:
            pass

    # Sweep runs every minute: only report when something happened.
    (logger.info if (summary['completed'] or summary['failed']) else logger.debug)(
        'T24 result sweep complete: %s', summary
    )
    return summary