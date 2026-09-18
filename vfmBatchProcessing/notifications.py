import logging
import socket
from email.mime.image import MIMEImage
from email.utils import formataddr, make_msgid
from pathlib import Path
from typing import Iterable, Optional

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import EmailMultiAlternatives, get_connection
from django.core.mail.backends.smtp import EmailBackend
from django.db import DatabaseError
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.html import strip_tags

logger = logging.getLogger(__name__)

BATCH_APPROVAL_REQUEST_TEMPLATE = 'emails/vfmBatchProcessing/batch_approval_request.html'
SUSPICIOUS_DUPLICATE_BATCH_TEMPLATE = 'emails/vfmBatchProcessing/suspicious_duplicate_batch.html'
BATCH_APPROVAL_DECISION_TEMPLATE = 'emails/vfmBatchProcessing/batch_approval_decision.html'
BATCH_COMPLETED_TEMPLATE = 'emails/vfmBatchProcessing/batch_completed.html'
APPROVAL_REMINDER_TEMPLATE = 'emails/vfmBatchProcessing/approval_reminder.html'
APPROVAL_OTP_TEMPLATE = 'emails/vfmBatchProcessing/approval_otp.html'
GROUP_EMAIL_CREATED_TEMPLATE   = 'emails/vfmBatchProcessing/groupEmails/batch_created.html'
GROUP_EMAIL_COMPLETED_TEMPLATE = 'emails/vfmBatchProcessing/groupEmails/batch_completed.html'
DEFAULT_APPROVAL_OTP_EXPIRY_MINUTES = 5
EMAIL_IMAGE_ATTACHMENTS = {
    'vfm_logo': 'staticfiles/vfmBatchProcessing/assets/email/logo.png',
    'vfm_wordvision': 'staticfiles/vfmBatchProcessing/assets/email/visionfund_wordvision.png',
}


def batch_header_notifications(request):
    
    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return {
            'batch_header_notifications': [],
            'batch_header_unread_notifications': 0,
        }

    try:
        from .models import BatchNotification

        notifications = list(
            BatchNotification.objects.filter(user=user)
            .select_related('batch')
            .order_by('-created_at')[:8]
        )
        unread_count = BatchNotification.objects.filter(user=user, is_read=False).count()
    except Exception:
        logger.exception('Could not load batch header notifications for user=%s', getattr(user, 'id', None))
        notifications = []
        unread_count = 0

    return {
        'batch_header_notifications': notifications,
        'batch_header_unread_notifications': unread_count,
    }


def normal_batch_url(batch) -> str:
    return reverse('vfmBatchProcessing:batch_transaction_details', args=[batch.id])


def authoriser_batch_url(batch) -> str:
    return reverse('vfmBatchProcessing:authoriser_batch_transaction_details', args=[batch.id])


def _user_can_authorise_batch(user, batch) -> bool:
    try:
        return bool(user and batch and batch.approval_groups.filter(members__user=user).exists())
    except Exception:
        logger.exception(
            'Could not resolve authoriser notification URL for user=%s batch=%s',
            getattr(user, 'id', None),
            getattr(batch, 'id', None),
        )
        return False


def notification_url_for(user, batch, *, force_authoriser: Optional[bool] = None) -> str:
    if not batch:
        return reverse('vfmBatchProcessing:dashboard')
    if force_authoriser is None:
        force_authoriser = _user_can_authorise_batch(user, batch)
    return authoriser_batch_url(batch) if force_authoriser else normal_batch_url(batch)


def create_batch_notification(
    user,
    batch,
    *,
    notification_type='info',
    title='',
    message='',
    url=None,
    force_authoriser: Optional[bool] = None,
):
    """Create one in-app notification without breaking the caller on failure."""
    if not user:
        return None
    try:
        from .models import BatchNotification

        return BatchNotification.objects.create(
            user=user,
            batch=batch,
            notification_type=notification_type,
            title=str(title)[:160],
            message=str(message),
            url=url or notification_url_for(user, batch, force_authoriser=force_authoriser),
        )
    except DatabaseError:
        logger.exception(
            'Could not create batch notification for user=%s batch=%s',
            getattr(user, 'id', None),
            getattr(batch, 'id', None),
        )
    except Exception:
        logger.exception(
            'Unexpected error creating batch notification for user=%s batch=%s',
            getattr(user, 'id', None),
            getattr(batch, 'id', None),
        )
    return None


def create_batch_notifications(users: Iterable, batch, **kwargs) -> int:
    seen = set()
    count = 0
    for user in users:
        uid = getattr(user, 'id', None)
        if not uid or uid in seen:
            continue
        seen.add(uid)
        if create_batch_notification(user, batch, **kwargs):
            count += 1
    return count


def notify_approvers_batch_submitted(batch) -> int:
    from .models import BatchNotification

    users = [
        member.user
        for group in batch.approval_groups.prefetch_related('members__user')
        for member in group.members.all()
    ]
    return create_batch_notifications(
        users,
        batch,
        notification_type=BatchNotification.NotificationType.INFO,
        title=f'Approval required: {batch.reference_number}',
        message=f'{batch.created_by.get_full_name() or batch.created_by.username} submitted {batch.name} for your approval.',
        force_authoriser=True,
    )


def notify_creator_batch_status(batch, status) -> int:
    from .models import BatchNotification

    status = str(status).lower()
    notification_type = (
        BatchNotification.NotificationType.SUCCESS
        if status == 'approved'
        else BatchNotification.NotificationType.ERROR
    )
    return 1 if create_batch_notification(
        batch.created_by,
        batch,
        notification_type=notification_type,
        title=f'Batch {status}: {batch.reference_number}',
        message=f'Your batch {batch.name} has been {status}.',
        force_authoriser=False,
    ) else 0


def notify_pending_approvers_in_app(batch, *, sent_by=None, sent_count=0) -> int:
    from .models import BatchApprovalMember, BatchNotification

    sender = (sent_by.get_full_name() or sent_by.username) if sent_by else 'A batch user'
    users = [
        member.user
        for member in BatchApprovalMember.objects.select_related('user').filter(
            approval_group__batch=batch,
            has_approved=False,
        )
    ]
    return create_batch_notifications(
        users,
        batch,
        notification_type=BatchNotification.NotificationType.REMINDER,
        title=f'Approval reminder: {batch.reference_number}',
        message=f'{sender} sent a reminder for {batch.name}. Please review the pending batch.',
        force_authoriser=True,
    )


def notify_duplicate_warning_in_app(batch, similar_batches) -> int:
    from .models import BatchNotification

    User = get_user_model()
    users = [batch.created_by, *User.objects.filter(is_active=True, is_staff=True)]
    return create_batch_notifications(
        users,
        batch,
        notification_type=BatchNotification.NotificationType.WARNING,
        title=f'Possible duplicate batch: {batch.reference_number}',
        message=f'{batch.name} resembles {len(similar_batches)} existing batch(es). Please review before processing.',
        force_authoriser=False,
    )


def notify_t24_result_in_app(batch, *, success_count, failure_count) -> int:
    from .models import BatchNotification

    if failure_count:
        notification_type = BatchNotification.NotificationType.ERROR
        title = f'T24 completed with failures: {batch.reference_number}'
        message = f'T24 processed {success_count} transaction(s), with {failure_count} failure(s). Review the result logs.'
    else:
        notification_type = BatchNotification.NotificationType.SUCCESS
        title = f'T24 processing completed: {batch.reference_number}'
        message = f'T24 successfully processed {success_count} transaction(s) for {batch.name}.'

    users = [batch.created_by]
    try:
        users.extend(
            member.user
            for group in batch.approval_groups.prefetch_related('members__user')
            for member in group.members.all()
        )
    except Exception:
        logger.exception('Could not include approvers in T24 result notifications for batch %s', batch.id)

    return create_batch_notifications(
        users,
        batch,
        notification_type=notification_type,
        title=title,
        message=message,
    )


def _absolute_batch_url(request, batch):
    path = reverse('vfmBatchProcessing:authoriser_batch_transaction_details', args=[batch.id])
    base_url = (getattr(settings, 'SITE_URL', '') or getattr(settings, 'APP_BASE_URL', '')).rstrip('/')
    if base_url:
        return f'{base_url}{path}'
    if request is not None:
        try:
            return request.build_absolute_uri(path)
        except Exception:
            logger.exception('Could not build absolute batch approval URL for batch %s; falling back to relative URL', batch.id)
    return path


def _attach_inline_images(message):
    """Attach email template images using Content-ID references."""
    for content_id, relative_path in EMAIL_IMAGE_ATTACHMENTS.items():
        image_path = Path(settings.BASE_DIR) / relative_path
        if not image_path.exists():
            logger.warning('Email inline image not found: %s', image_path)
            continue
        with image_path.open('rb') as image_file:
            image = MIMEImage(image_file.read())
        image.add_header('Content-ID', f'<{content_id}>')
        image.add_header('Content-Disposition', 'inline', filename=image_path.name)
        message.attach(image)


class EmailDeliveryError(RuntimeError):
    """Raised when notification email delivery fails and Celery should retry."""


class IPv4SMTPEmailBackend(EmailBackend):
    """SMTP backend that prefers IPv4 addresses for hosts with broken IPv6 paths."""

    def open(self):
        original_getaddrinfo = socket.getaddrinfo

        def ipv4_getaddrinfo(*args, **kwargs):
            results = original_getaddrinfo(*args, **kwargs)
            ipv4_results = [result for result in results if result[0] == socket.AF_INET]
            return ipv4_results or results

        socket.getaddrinfo = ipv4_getaddrinfo
        try:
            return super().open()
        finally:
            socket.getaddrinfo = original_getaddrinfo


def _get_email_connection():
    if getattr(settings, 'EMAIL_FORCE_IPV4', False):
        return IPv4SMTPEmailBackend(
            host=getattr(settings, 'EMAIL_HOST', None),
            port=getattr(settings, 'EMAIL_PORT', None),
            username=getattr(settings, 'EMAIL_HOST_USER', None),
            password=getattr(settings, 'EMAIL_HOST_PASSWORD', None),
            use_tls=getattr(settings, 'EMAIL_USE_TLS', None),
            use_ssl=getattr(settings, 'EMAIL_USE_SSL', None),
            timeout=getattr(settings, 'EMAIL_TIMEOUT', None),
            fail_silently=False,
        )
    return get_connection(fail_silently=False)


def _production_from_email():
    sender_email = getattr(settings, 'DEFAULT_FROM_EMAIL', '') or getattr(settings, 'SERVER_EMAIL', '')
    sender_name = getattr(settings, 'EMAIL_SENDER_NAME', '') or ''
    return formataddr((sender_name, sender_email)) if sender_name else sender_email


def _reply_to_list():
    reply_to = (getattr(settings, 'EMAIL_REPLY_TO', '') or '').strip()
    return [reply_to] if reply_to else None


def _message_headers(category):
    domain = getattr(settings, 'EMAIL_MESSAGE_ID_DOMAIN', 'localhost') or 'localhost'
    return {
        'Message-ID': make_msgid(domain=domain),
        'X-VFM-Notification': category,
        'Auto-Submitted': 'auto-generated',
    }


def _build_html_message(subject, template, context, recipients, *, category='batch'):
    html_body = render_to_string(template, context)
    text_body = strip_tags(html_body)
    message = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=_production_from_email(),
        to=recipients,
        reply_to=_reply_to_list(),
        headers=_message_headers(category),
    )
    message.attach_alternative(html_body, 'text/html')
    _attach_inline_images(message)
    return message


def _enqueue_messages(messages, *, context_label='', category='batch'):
    """Persist emails to the outbox so the beat task can deliver and retry them."""
    from .models import EmailOutbox
    if not messages:
        return 0
    rows = []
    for msg in messages:
        rows.append(EmailOutbox(
            category=category,
            recipient=msg.to[0] if msg.to else '',
            subject=msg.subject,
            html_body=next((c for c, mime in msg.alternatives if mime == 'text/html'), ''),
            text_body=msg.body,
            from_email=msg.from_email or '',
            reply_to=msg.reply_to[0] if msg.reply_to else '',
            headers=msg.extra_headers or {},
        ))
    EmailOutbox.objects.bulk_create(rows)
    logger.info('Queued %s email(s) to outbox%s', len(rows), f' for {context_label}' if context_label else '')
    return len(rows)


def _send_messages(messages, *, context_label='', raise_on_failure=False):
    """Enqueue to outbox (durable) then attempt immediate delivery."""
    if not messages:
        return 0
    _enqueue_messages(messages, context_label=context_label)
    try:
        connection = _get_email_connection()
        sent_count = connection.send_messages(messages) or 0
        if sent_count:
            from .models import EmailOutbox
            subjects = [m.subject for m in messages]
            recipients = [m.to[0] for m in messages if m.to]
            EmailOutbox.objects.filter(
                status=EmailOutbox.Status.PENDING,
                subject__in=subjects,
                recipient__in=recipients,
            ).update(status=EmailOutbox.Status.SENT, sent_at=timezone.now())
        logger.info('Sent %s email(s)%s via EMAIL_HOST=%r', sent_count, f' for {context_label}' if context_label else '', getattr(settings, 'EMAIL_HOST', ''))
        return sent_count
    except socket.gaierror as exc:
        logger.exception('Failed to resolve EMAIL_HOST=%r while sending %s email(s).', getattr(settings, 'EMAIL_HOST', ''), context_label or 'notification')
        if raise_on_failure:
            raise EmailDeliveryError(f'Could not resolve email host {getattr(settings, "EMAIL_HOST", "")}') from exc
    except Exception as exc:
        logger.exception('Failed to send %s email(s) using EMAIL_HOST=%r', context_label or 'notification', getattr(settings, 'EMAIL_HOST', ''))
        if raise_on_failure:
            raise EmailDeliveryError(f'Could not send {context_label or "notification"} email(s)') from exc
    return 0


def notify_group_emails(batch, event_type, *, request=None, success_count=0, failure_count=0):
    """Send notification to all group email addresses subscribed to event_type."""
    if not getattr(settings, 'EMAIL_NOTIFICATIONS', True):
        return 0
    try:
        from .models import GroupNotificationEmail
        entries = GroupNotificationEmail.objects.filter(types__contains=event_type)
        recipients = [e.address for e in entries if e.address]
    except Exception:
        logger.exception('Could not load group notification emails for event=%s batch=%s', event_type, getattr(batch, 'id', None))
        return 0
    if not recipients:
        return 0
    if event_type == 'created':
        subject = f'New batch created: {batch.reference_number}'
        context = {
            'batch': batch,
            'creator_name': batch.created_by.get_full_name() or batch.created_by.username,
            'status': 'created',
            'batch_url': _absolute_batch_url(request, batch),
        }
        template = GROUP_EMAIL_CREATED_TEMPLATE
    else:
        subject = f'Batch completed: {batch.reference_number}'
        context = {
            'batch': batch,
            'creator_name': batch.created_by.get_full_name() or batch.created_by.username,
            'success_count': success_count,
            'failure_count': failure_count,
            'batch_url': _absolute_batch_url(request, batch),
        }
        template = GROUP_EMAIL_COMPLETED_TEMPLATE
    return _send_html_email(subject, template, context, recipients)


def notify_assigned_approvers(batch, *, request=None, raise_on_failure=False):
    """Email every assigned approver when a batch is submitted for approval."""
    if not getattr(settings, 'EMAIL_NOTIFICATIONS', True):
        logger.info('Email notifications are disabled by EMAIL_NOTIFICATIONS=False')
        return 0
    if not getattr(settings, 'BATCH_APPROVAL_EMAILS_ENABLED', True):
        logger.info('Batch approval emails are disabled by BATCH_APPROVAL_EMAILS_ENABLED=False')
        return 0

    from .models import BatchApprovalMember

    members = BatchApprovalMember.objects.select_related(
        'user',
        'approval_group',
    ).filter(approval_group__batch=batch)

    messages = []
    batch_url = _absolute_batch_url(request, batch)
    creator_name = batch.created_by.get_full_name() or batch.created_by.username

    test_recipients = list(getattr(settings, 'EMAIL_TEST_RECIPIENTS', []) or [])
    for member in members:
        recipient = (member.user.email or '').strip()
        if not recipient and not test_recipients:
            logger.warning('Skipping batch approval email for user %s: missing email address', member.user_id)
            continue

        approver_name = member.user.get_full_name() or member.user.username
        context = {
            'batch': batch,
            'approval_group': member.approval_group,
            'approver_name': approver_name,
            'creator_name': creator_name,
            'batch_url': batch_url,
            'total_amount': f'MWK {batch.total_amount:,.2f}',
        }
        subject = f'Approval required: {batch.reference_number}'
        message = _build_html_message(
            subject,
            BATCH_APPROVAL_REQUEST_TEMPLATE,
            context,
            _resolve_recipients([recipient]),
            category='batch-approval-request',
        )
        messages.append((message, recipient))

    if not messages:
        return 0

    sent_count = _send_messages(
        [message for message, _recipient in messages],
        context_label=f'batch approval request batch={batch.id}',
        raise_on_failure=raise_on_failure,
    )

    try:
        notify_approvers_batch_submitted(batch)
    except Exception:
        logger.exception('Failed to create in-app approval notifications for batch %s', batch.id)

    if sent_count == 0 and raise_on_failure:
        raise EmailDeliveryError(f'No batch approval emails were sent for batch {batch.id}')

    try:
        notify_group_emails(batch, 'created', request=request)
    except Exception:
        logger.exception('Failed to send group notification emails for batch created event batch=%s', batch.id)

    return sent_count


def _resolve_recipients(recipients):
    test_recipients = list(getattr(settings, 'EMAIL_TEST_RECIPIENTS', []) or [])
    if test_recipients:
        logger.info('EMAIL_TEST_RECIPIENTS is set; routing notification email to test recipient(s) instead of real recipient(s).')
        return test_recipients
    return recipients


def _send_html_email(subject, template, context, recipients):
    recipients = _resolve_recipients(recipients)
    sent_count = 0
    messages = [
        _build_html_message(
            subject,
            template,
            context,
            [recipient],
            category='batch-notification',
        )
        for recipient in recipients
    ]
    return _send_messages(messages, context_label=subject)


def notify_batch_approval_otp(recipient_email, batch, approver_name, otp_code, *, expiry_minutes=None):
    """Send a batch approval OTP email through the shared batch email pipeline."""
    if not getattr(settings, 'EMAIL_NOTIFICATIONS', True):
        logger.info('Approval OTP email skipped: EMAIL_NOTIFICATIONS=False for batch=%s', getattr(batch, 'id', None))
        return 0

    if not getattr(settings, 'BATCH_APPROVAL_EMAILS_ENABLED', True):
        logger.info('Approval OTP email skipped: BATCH_APPROVAL_EMAILS_ENABLED=False for batch=%s', getattr(batch, 'id', None))
        return 0

    recipient = (recipient_email or '').strip()
    if not recipient:
        logger.warning('Approval OTP email skipped: recipient missing for batch=%s', getattr(batch, 'id', None))
        return 0

    expiry_minutes = expiry_minutes if expiry_minutes is not None else DEFAULT_APPROVAL_OTP_EXPIRY_MINUTES
    context = {
        'batch': batch,
        'approver_name': approver_name,
        'otp_code': otp_code,
        'otp_expiry_minutes': expiry_minutes,
    }
    subject = f'Approval OTP: {batch.reference_number}'
    recipients = _resolve_recipients([recipient])
    logger.info(
        'Preparing approval OTP email for batch=%s recipient=%s subject=%s expiry_minutes=%s',
        getattr(batch, 'id', None),
        recipients,
        subject,
        expiry_minutes,
    )
    messages = [
        _build_html_message(
            subject,
            APPROVAL_OTP_TEMPLATE,
            context,
            [resolved_recipient],
            category='batch-approval-otp',
        )
        for resolved_recipient in recipients
    ]
    sent_count = _send_messages(messages, context_label=f'batch approval OTP batch={getattr(batch, "id", None)}')
    if sent_count <= 0:
        logger.warning('Approval OTP email delivery reported 0 sent for batch=%s recipient=%s', getattr(batch, 'id', None), recipients)
    else:
        logger.info('Approval OTP email delivered for batch=%s recipient=%s sent_count=%s', getattr(batch, 'id', None), recipients, sent_count)
    return sent_count


def notify_batch_status_to_creator(
    batch,
    status,
    *,
    request=None,
    rejection_reason='',
    rejection_type='',
):
    """Email the batch creator when their batch is approved or rejected."""
    if not getattr(settings, 'EMAIL_NOTIFICATIONS', True):
        logger.info('Email notifications are disabled by EMAIL_NOTIFICATIONS=False')
        return 0

    recipient = (batch.created_by.email or '').strip()
    if not recipient:
        logger.warning('Skipping batch %s %s creator email: creator has no email address', batch.id, status)
        return 0

    status = str(status).lower()
    if status not in {'approved', 'rejected'}:
        raise ValueError('status must be "approved" or "rejected"')

    # Rejections can return a batch for correction or permanently close it.
    # Use the explicit arguments from the API when available, with the stored
    # values as a safe fallback for other callers.
    rejection_reason = (rejection_reason or getattr(batch, 'rejection_reason', '') or '').strip()
    rejection_type = (rejection_type or getattr(batch, 'rejection_type', '') or '').strip()
    rejection_type_label = (
        batch.get_rejection_type_display()
        if status == 'rejected' and rejection_type and hasattr(batch, 'get_rejection_type_display')
        else ''
    )

    context = {
        'batch': batch,
        'creator_name': batch.created_by.get_full_name() or batch.created_by.username,
        'status': status,
        'batch_url': _absolute_batch_url(request, batch),
        'rejection_reason': rejection_reason,
        'rejection_type': rejection_type,
        'rejection_type_label': rejection_type_label,
    }
    try:
        notify_creator_batch_status(batch, status)
    except Exception:
        logger.exception('Failed to create in-app creator status notification for batch %s', batch.id)

    subject = f'Batch {status}: {batch.reference_number}'
    return _send_html_email(subject, BATCH_APPROVAL_DECISION_TEMPLATE, context, [recipient])


def notify_partial_approval_to_creator(batch, approver_user, *, request=None):
    """Email the batch creator when one approver approves but more approvals are still needed."""
    if not getattr(settings, 'EMAIL_NOTIFICATIONS', True):
        return 0

    recipient = (batch.created_by.email or '').strip()
    if not recipient:
        logger.warning('Skipping partial approval email for batch %s: creator has no email address', batch.id)
        return 0

    approver_name = approver_user.get_full_name() or approver_user.username
    context = {
        'batch': batch,
        'creator_name': batch.created_by.get_full_name() or batch.created_by.username,
        'approver_name': approver_name,
        'status': 'partially approved',
        'batch_url': _absolute_batch_url(request, batch),
    }
    subject = f'Approval recorded: {batch.reference_number}'
    return _send_html_email(subject, BATCH_APPROVAL_DECISION_TEMPLATE, context, [recipient])


def notify_batch_completed_to_creator(batch, *, success_count=0, failure_count=0, request=None):
    """Email exactly one completion notification to the batch creator."""
    if not getattr(settings, 'EMAIL_NOTIFICATIONS', True):
        logger.info('Email notifications are disabled by EMAIL_NOTIFICATIONS=False')
        return 0

    recipient = (batch.created_by.email or '').strip()
    if not recipient:
        logger.warning('Skipping completed batch %s creator email: creator has no email address', batch.id)
        return 0

    context = {
        'batch': batch,
        'creator_name': batch.created_by.get_full_name() or batch.created_by.username,
        'success_count': success_count,
        'failure_count': failure_count,
        'batch_url': _absolute_batch_url(request, batch),
    }
    subject = f'Batch completed: {batch.reference_number}'
    result = _send_html_email(subject, BATCH_COMPLETED_TEMPLATE, context, [recipient])

    try:
        notify_group_emails(batch, 'completed', request=request, success_count=success_count, failure_count=failure_count)
    except Exception:
        logger.exception('Failed to send group notification emails for batch completed event batch=%s', batch.id)

    return result


def notify_pending_approvers_reminder(batch, *, request=None):
    """Email approvers who still have a pending approval for this batch."""
    if not getattr(settings, 'EMAIL_NOTIFICATIONS', True):
        logger.info('Email notifications are disabled by EMAIL_NOTIFICATIONS=False')
        return 0

    from .models import BatchApprovalMember

    members = BatchApprovalMember.objects.select_related('user', 'approval_group').filter(
        approval_group__batch=batch,
        has_approved=False,
    )
    sent_count = 0
    batch_url = _absolute_batch_url(request, batch)
    creator_name = batch.created_by.get_full_name() or batch.created_by.username
    try:
        notify_pending_approvers_in_app(batch)
    except Exception:
        logger.exception('Failed to create in-app approval reminder notifications for batch %s', batch.id)

    for member in members:
        recipient = (member.user.email or '').strip()
        if not recipient:
            logger.warning('Skipping approval reminder for user %s: missing email address', member.user_id)
            continue
        context = {
            'batch': batch,
            'approval_group': member.approval_group,
            'approver_name': member.user.get_full_name() or member.user.username,
            'creator_name': creator_name,
            'batch_url': batch_url,
        }
        sent_count += _send_html_email(
            f'Approval reminder: {batch.reference_number}',
            APPROVAL_REMINDER_TEMPLATE,
            context,
            [recipient],
        )
    return sent_count


def notify_suspicious_duplicate_batch(batch, similar_batches, *, request=None):
    """Email the batch creator and active staff admins when a submitted batch resembles existing batches."""
    if not getattr(settings, 'EMAIL_NOTIFICATIONS', True):
        logger.info('Email notifications are disabled by EMAIL_NOTIFICATIONS=False')
        return 0

    User = get_user_model()
    recipients_by_email = {}
    candidate_users = [batch.created_by]
    candidate_users.extend(User.objects.filter(is_active=True, is_staff=True).exclude(email=''))

    for user in candidate_users:
        email = (getattr(user, 'email', '') or '').strip()
        if email:
            recipients_by_email[email.lower()] = (email, user)

    if not recipients_by_email:
        logger.warning('Skipping suspicious duplicate batch email for batch %s: no creator/admin recipients with email addresses', batch.id)
        return 0

    batch_url = _absolute_batch_url(request, batch)
    creator_name = batch.created_by.get_full_name() or batch.created_by.username
    context = {
        'batch': batch,
        'creator_name': creator_name,
        'batch_url': batch_url,
        'similar_batches': similar_batches,
    }
    html_body = render_to_string(SUSPICIOUS_DUPLICATE_BATCH_TEMPLATE, context)
    text_body = strip_tags(html_body)
    subject = f'Suspicious duplicate batch warning: {batch.reference_number}'

    try:
        notify_duplicate_warning_in_app(batch, similar_batches)
    except Exception:
        logger.exception('Failed to create in-app duplicate warning notifications for batch %s', batch.id)

    return _send_html_email(
        subject,
        SUSPICIOUS_DUPLICATE_BATCH_TEMPLATE,
        context,
        [recipient for recipient, _user in recipients_by_email.values()],
    )


# Backward-compatible name used by older batch_services imports.
send_batch_approval_notifications = notify_assigned_approvers
