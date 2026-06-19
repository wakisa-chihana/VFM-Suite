import logging
import socket
from email.mime.image import MIMEImage
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import EmailMultiAlternatives, get_connection
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.html import strip_tags

logger = logging.getLogger(__name__)

BATCH_APPROVAL_REQUEST_TEMPLATE = 'emails/vfmBatchProcessing/batch_approval_request.html'
SUSPICIOUS_DUPLICATE_BATCH_TEMPLATE = 'emails/vfmBatchProcessing/suspicious_duplicate_batch.html'
BATCH_STATUS_CREATOR_TEMPLATE = 'emails/vfmBatchProcessing/batch_status_creator.html'
APPROVAL_REMINDER_TEMPLATE = 'emails/vfmBatchProcessing/approval_reminder.html'
EMAIL_IMAGE_ATTACHMENTS = {
    'vfm_logo': 'static/vfmBatchProcessing/assets/email/logo.png',
    'vfm_wordvision': 'static/vfmBatchProcessing/assets/email/visionfund_wordvision.png',
}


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


def notify_assigned_approvers(batch, *, request=None):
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
        html_body = render_to_string(BATCH_APPROVAL_REQUEST_TEMPLATE, context)
        text_body = strip_tags(html_body)
        message = EmailMultiAlternatives(
            subject=subject,
            body=text_body,
            from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', None),
            to=_resolve_recipients([recipient]),
        )
        message.attach_alternative(html_body, 'text/html')
        _attach_inline_images(message)
        messages.append((message, recipient))

    if not messages:
        return 0

    try:
        connection = get_connection(fail_silently=False)
        return connection.send_messages([message for message, _recipient in messages]) or 0
    except socket.gaierror:
        logger.exception(
            'Failed to resolve EMAIL_HOST=%r while sending batch approval emails for batch %s. '
            'Check .env EMAIL_HOST, DNS/network access, or set BATCH_APPROVAL_EMAILS_ENABLED=False to disable notifications.',
            getattr(settings, 'EMAIL_HOST', ''),
            batch.id,
        )
    except Exception:
        logger.exception(
            'Failed to send batch approval emails for batch %s using EMAIL_HOST=%r',
            batch.id,
            getattr(settings, 'EMAIL_HOST', ''),
        )
    return 0


def _resolve_recipients(recipients):
    test_recipients = list(getattr(settings, 'EMAIL_TEST_RECIPIENTS', []) or [])
    if test_recipients:
        logger.info('EMAIL_TEST_RECIPIENTS is set; routing notification email to test recipient(s) instead of real recipient(s).')
        return test_recipients
    return recipients


def _send_html_email(subject, template, context, recipients):
    recipients = _resolve_recipients(recipients)
    sent_count = 0
    html_body = render_to_string(template, context)
    text_body = strip_tags(html_body)
    for recipient in recipients:
        try:
            message = EmailMultiAlternatives(
                subject=subject,
                body=text_body,
                from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', None),
                to=[recipient],
            )
            message.attach_alternative(html_body, 'text/html')
            _attach_inline_images(message)
            message.send(fail_silently=False)
            sent_count += 1
        except socket.gaierror:
            logger.exception('Failed to resolve EMAIL_HOST=%r while sending email %r.', getattr(settings, 'EMAIL_HOST', ''), subject)
        except Exception:
            logger.exception('Failed to send email %r to %s using EMAIL_HOST=%r', subject, recipient, getattr(settings, 'EMAIL_HOST', ''))
    return sent_count


def notify_batch_status_to_creator(batch, status, *, request=None):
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

    context = {
        'batch': batch,
        'creator_name': batch.created_by.get_full_name() or batch.created_by.username,
        'status': status,
        'batch_url': _absolute_batch_url(request, batch),
    }
    subject = f'Batch {status}: {batch.reference_number}'
    return _send_html_email(subject, BATCH_STATUS_CREATOR_TEMPLATE, context, [recipient])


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

    return _send_html_email(
        subject,
        SUSPICIOUS_DUPLICATE_BATCH_TEMPLATE,
        context,
        [recipient for recipient, _user in recipients_by_email.values()],
    )


# Backward-compatible name used by older batch_services imports.
send_batch_approval_notifications = notify_assigned_approvers
