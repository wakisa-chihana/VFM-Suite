import logging
import socket
from email.mime.image import MIMEImage
from pathlib import Path

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.html import strip_tags

logger = logging.getLogger(__name__)

BATCH_APPROVAL_REQUEST_TEMPLATE = 'emails/vfmBatchProcessing/batch_approval_request.html'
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

    sent_count = 0
    batch_url = _absolute_batch_url(request, batch)
    creator_name = batch.created_by.get_full_name() or batch.created_by.username

    for member in members:
        recipient = (member.user.email or '').strip()
        if not recipient:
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
            logger.exception(
                'Failed to resolve EMAIL_HOST=%r while sending batch approval email for batch %s. '
                'Check .env EMAIL_HOST, DNS/network access, or set BATCH_APPROVAL_EMAILS_ENABLED=False to disable notifications.',
                getattr(settings, 'EMAIL_HOST', ''),
                batch.id,
            )
        except Exception:
            logger.exception(
                'Failed to send batch approval email to %s for batch %s using EMAIL_HOST=%r',
                recipient,
                batch.id,
                getattr(settings, 'EMAIL_HOST', ''),
            )

    return sent_count


# Backward-compatible name used by older batch_services imports.
send_batch_approval_notifications = notify_assigned_approvers
