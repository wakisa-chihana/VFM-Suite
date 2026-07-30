import hmac
import logging

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .modelsComponents.Audit import (
    MFAToken,
    TrustedDevice,
    TrustAuditLog,
    _trusted_device_expiry_hours,
    TRUSTED_DEVICE_COOKIE_NAME,
)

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
        TrustedDevice.revoke_all_for_user(user, reason='MFA reset')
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


def grant_trusted_device(response, request, user, *, trust_device: bool) -> None:
    """Issue a trusted-device cookie and persist its HMAC hash to the DB.

    Only runs when the user explicitly opted in via the "Trust this device"
    checkbox (trust_device=True).  Passing trust_device=False is a no-op so
    callers can always call this function without an extra if-guard.

    Uses select_for_update inside a transaction to prevent two concurrent
    logins from the same browser creating duplicate valid tokens.

    The raw token is placed in an HttpOnly, SameSite=Strict cookie and is
    never stored in the database — only its HMAC-SHA256 hash is persisted.
    """
    if not trust_device:
        return

    ua = request.META.get('HTTP_USER_AGENT', '')[:500]
    ip = _client_ip(request)
    expiry_hours = _trusted_device_expiry_hours()
    expires_at = timezone.now() + timezone.timedelta(hours=expiry_hours)

    with transaction.atomic():
        # Lock existing active records for this user+UA to prevent the race
        # where two simultaneous logins both pass is_device_trusted and both
        # try to create a new token.
        (
            user.trusted_devices
            .select_for_update()
            .filter(is_revoked=False, user_agent=ua)
            .update(is_revoked=True)
        )

        raw_token = TrustedDevice.generate_token()
        token_hash = TrustedDevice.hash_token(raw_token)

        TrustedDevice.objects.create(
            user=user,
            token_hash=token_hash,
            user_agent=ua,
            ip_address=ip,
            expires_at=expires_at,
        )

    TrustAuditLog.objects.create(
        user=user,
        event=TrustAuditLog.GRANTED,
        ip_address=ip,
        user_agent=ua,
        detail=f'expires_at={expires_at.isoformat()}',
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
    """Return True if the request carries a valid, unexpired trusted-device cookie
    AND the user account is still in good standing.

    Account-status checks are re-run here because the cookie persists across
    sessions — a user locked or deactivated after their last login must not
    be allowed to bypass MFA via a stale trusted cookie.
    """
    # Re-validate account status — do not trust a cookie for a locked/inactive account
    if not user.is_active or getattr(user, 'is_locked', False):
        return False

    raw_token = request.COOKIES.get(TRUSTED_DEVICE_COOKIE_NAME, '')
    if not raw_token:
        return False

    token_hash = TrustedDevice.hash_token(raw_token)
    ip = _client_ip(request)
    ua = request.META.get('HTTP_USER_AGENT', '')[:500]

    device = (
        TrustedDevice.objects
        .filter(user=user, token_hash=token_hash, is_revoked=False)
        .first()
    )
    if device is None:
        return False

    if not device.is_valid():
        # Expired — mark revoked and write audit log
        device.is_revoked = True
        device.save(update_fields=['is_revoked'])
        TrustAuditLog.objects.create(
            user=user,
            event=TrustAuditLog.EXPIRED,
            ip_address=ip,
            user_agent=ua,
            detail=f'expired_at={device.expires_at.isoformat()}',
        )
        logger.info('Trusted device expired for user=%s', user.pk)
        return False

    # Record usage — update last_used_at in-place (no new row needed)
    device.last_used_at = timezone.now()
    device.save(update_fields=['last_used_at'])

    TrustAuditLog.objects.create(
        user=user,
        event=TrustAuditLog.USED,
        ip_address=ip,
        user_agent=ua,
    )
    logger.info('Trusted device used for user=%s (MFA skipped)', user.pk)
    return True


def revoke_current_trusted_device(request, user) -> None:
    """Revoke the specific trusted-device DB record matching the current cookie."""
    raw_token = request.COOKIES.get(TRUSTED_DEVICE_COOKIE_NAME, '')
    if not raw_token:
        return
    token_hash = TrustedDevice.hash_token(raw_token)
    updated = TrustedDevice.objects.filter(
        user=user, token_hash=token_hash, is_revoked=False,
    ).update(is_revoked=True)
    if updated:
        TrustAuditLog.objects.create(
            user=user,
            event=TrustAuditLog.REVOKED,
            ip_address=_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
            detail='single device revoked on signout',
        )


def delete_trusted_device_cookie(response) -> None:
    """Clear the trusted-device cookie on the given response."""
    response.delete_cookie(TRUSTED_DEVICE_COOKIE_NAME, path='/')


def _client_ip(request) -> str:
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded:
        return forwarded.split(',', 1)[0].strip()
    return request.META.get('REMOTE_ADDR', '') or ''
