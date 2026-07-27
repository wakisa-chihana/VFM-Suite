import hmac
import logging

from django.conf import settings
from django.utils import timezone

from .modelsComponents.Audit import MFAToken, TrustedDevice, _trusted_device_expiry_hours, TRUSTED_DEVICE_COOKIE_NAME

logger = logging.getLogger(__name__)

MFA_EMAIL_TEMPLATE = 'emails/vfmBatchProcessing/multiFactorAuthentication.html'
_MFA_SUBJECT = 'Your VFM Suite verification code'


def issue_mfa_token(user, revoke_trusted_devices: bool = False) -> tuple:
    """Invalidate any existing unused tokens and issue a fresh one.

    Returns (MFAToken, raw_code) — the raw code is needed to send the email
    and is never stored. Only its HMAC hash is persisted in the DB.

    Pass revoke_trusted_devices=True when this is an explicit MFA reset
    (e.g. admin-initiated) so all trusted devices are invalidated.
    """
    MFAToken.objects.filter(user=user, used=False).update(used=True)
    if revoke_trusted_devices:
        TrustedDevice.revoke_all_for_user(user)
        logger.info('Trusted devices revoked due to MFA reset for user=%s', user.pk)
    raw_code = MFAToken.generate_code()
    token = MFAToken.objects.create(user=user, code=MFAToken.hash_code(raw_code))
    return token, raw_code


def send_mfa_email(user, token: MFAToken, raw_code: str) -> bool:
    """Send the MFA code to the user's email. Returns True on success."""
    from vfmBatchProcessing.notifications import _build_html_message, _send_messages

    recipient = (user.email or '').strip()
    if not recipient:
        logger.warning('MFA email skipped for user %s: no email address', user.pk)
        return False

    context = {
        'user_name': user.get_full_name() or user.username,
        'mfa_code': raw_code,
    }
    message = _build_html_message(
        _MFA_SUBJECT,
        MFA_EMAIL_TEMPLATE,
        context,
        [recipient],
        category='mfa',
    )
    sent = _send_messages([message], context_label=f'MFA code user={user.pk}')
    return sent > 0


def verify_mfa_token(user, code: str) -> bool:
    """Return True and mark the token used if the code is valid and unexpired.

    Hashes the submitted code before comparing against the stored hash,
    using hmac.compare_digest for timing-safe comparison.
    """
    token = (
        MFAToken.objects
        .filter(user=user, used=False)
        .order_by('-created_at')
        .first()
    )
    if not token or not token.is_valid():
        return False

    submitted_hash = MFAToken.hash_code(code)
    if not hmac.compare_digest(token.code, submitted_hash):
        return False

    token.used = True
    token.save(update_fields=['used'])
    return True


def grant_trusted_device(response, request, user) -> None:
    """Issue a trusted-device cookie and persist its HMAC hash to the DB.

    Revokes any existing active trusted-device record for the same
    user+user_agent before creating a new one, so the same browser never
    accumulates multiple valid tokens. The raw token is placed in an
    HttpOnly, SameSite=Strict cookie and is never stored in the database —
    only its HMAC-SHA256 hash is persisted.
    """
    ua = request.META.get('HTTP_USER_AGENT', '')[:500]
    TrustedDevice.revoke_for_user_agent(user, ua)

    raw_token = TrustedDevice.generate_token()
    token_hash = TrustedDevice.hash_token(raw_token)
    expiry_hours = _trusted_device_expiry_hours()
    expires_at = timezone.now() + timezone.timedelta(hours=expiry_hours)

    TrustedDevice.objects.create(
        user=user,
        token_hash=token_hash,
        user_agent=ua,
        ip_address=_client_ip(request),
        expires_at=expires_at,
    )

    secure = not settings.DEBUG
    response.set_cookie(
        TRUSTED_DEVICE_COOKIE_NAME,
        raw_token,
        max_age=expiry_hours * 3600,
        httponly=True,
        secure=secure,
        samesite='Strict',
        path='/',
    )
    logger.info('Trusted device granted for user=%s expires=%s', user.pk, expires_at)


def is_device_trusted(request, user) -> bool:
    """Return True if the request carries a valid, unexpired trusted-device cookie."""
    raw_token = request.COOKIES.get(TRUSTED_DEVICE_COOKIE_NAME, '')
    if not raw_token:
        return False

    token_hash = TrustedDevice.hash_token(raw_token)
    device = (
        TrustedDevice.objects
        .filter(user=user, token_hash=token_hash, is_revoked=False)
        .first()
    )
    if device is None:
        return False

    if not device.is_valid():
        # Expired — mark revoked so it won’t be checked again
        device.is_revoked = True
        device.save(update_fields=['is_revoked'])
        return False

    return True


def revoke_current_trusted_device(request, user) -> None:
    """Revoke the specific trusted-device DB record matching the current cookie."""
    raw_token = request.COOKIES.get(TRUSTED_DEVICE_COOKIE_NAME, '')
    if not raw_token:
        return
    token_hash = TrustedDevice.hash_token(raw_token)
    TrustedDevice.objects.filter(user=user, token_hash=token_hash, is_revoked=False).update(is_revoked=True)


def delete_trusted_device_cookie(response) -> None:
    """Clear the trusted-device cookie on the given response."""
    response.delete_cookie(TRUSTED_DEVICE_COOKIE_NAME, path='/')


def _client_ip(request) -> str:
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded:
        return forwarded.split(',', 1)[0].strip()
    return request.META.get('REMOTE_ADDR', '') or ''
