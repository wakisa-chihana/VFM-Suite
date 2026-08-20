from email.mime.image import MIMEImage
from email.utils import formataddr, make_msgid
from pathlib import Path

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.html import strip_tags


def _get_account_creation_from_email():
    sender_email = (
        getattr(settings, 'DEFAULT_FROM_EMAIL', '')
        or getattr(settings, 'SERVER_EMAIL', '')
        or 'noreply@visionfund.org'
    )

    sender_name = (
        getattr(settings, 'EMAIL_SENDER_NAME', '')
        or 'VFM Suite'
    )

    return (
        formataddr((sender_name, sender_email))
        if sender_name and sender_email
        else sender_email
    )


def _get_account_creation_reply_to():
    reply_to = (
        getattr(settings, 'EMAIL_REPLY_TO', '')
        or ''
    ).strip()

    return [reply_to] if reply_to else None


def build_account_creation_message(user, password, request=None):
    template = 'emails/userManagement/account_created.html'

    # Automatically determine the VFM Suite application URL
    # from the current Django request.
    #
    # Example:
    # https://vfm-suite.example.com/
    #
    # If no request is available, leave the URL empty rather than
    # generating an incorrect internal Docker/localhost URL.
    app_url = ''

    if request is not None:
        app_url = request.build_absolute_uri('/')

    context = {
        'user_name': user.get_full_name() or user.username,
        'username': user.username,
        'temporary_password': password,
        'app_url': app_url,
    }

    html_body = render_to_string(template, context)
    text_body = strip_tags(html_body)

    message = EmailMultiAlternatives(
        subject='Your VFM Suite account has been created',
        body=text_body,
        from_email=_get_account_creation_from_email(),
        to=[user.email],
        reply_to=_get_account_creation_reply_to(),
        headers={
            'Message-ID': make_msgid(
                domain=(
                    getattr(
                        settings,
                        'EMAIL_MESSAGE_ID_DOMAIN',
                        'localhost'
                    )
                    or 'localhost'
                )
            ),
            'X-VFM-Notification': 'user-creation',
            'Auto-Submitted': 'auto-generated',
        },
    )

    message.attach_alternative(
        html_body,
        'text/html'
    )

    # Attach email images inline using Content-ID.
    email_images = [
        (
            'vfm_logo',
            Path(settings.BASE_DIR)
            / 'staticfiles'
            / 'vfmBatchProcessing'
            / 'assets'
            / 'email'
            / 'logo.png',
        ),
        (
            'vfm_wordvision',
            Path(settings.BASE_DIR)
            / 'staticfiles'
            / 'vfmBatchProcessing'
            / 'assets'
            / 'email'
            / 'visionfund_wordvision.png',
        ),
    ]

    for cid_name, relative_path in email_images:
        if not relative_path.exists():
            continue

        with relative_path.open('rb') as image_file:
            mime_image = MIMEImage(
                image_file.read()
            )

        mime_image.add_header(
            'Content-ID',
            f'<{cid_name}>'
        )

        mime_image.add_header(
            'Content-Disposition',
            'inline',
            filename=relative_path.name,
        )

        message.attach(mime_image)

    return message