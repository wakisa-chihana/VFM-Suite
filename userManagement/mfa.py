import hmac
import logging

from .modelsComponents.Audit import MFAToken

logger = logging.getLogger(__name__)

MFA_EMAIL_TEMPLATE = 'emails/vfmBatchProcessing/multiFactorAuthentication.html'
_MFA_SUBJECT = 'Your VFM Suite verification code'


def issue_mfa_token(user) -> MFAToken:
    """Invalidate any existing unused tokens and issue a fresh one."""
    MFAToken.objects.filter(user=user, used=False).update(used=True)
    code = MFAToken.generate_code()
    return MFAToken.objects.create(user=user, code=code)


def send_mfa_email(user, token: MFAToken) -> bool:
    """Send the MFA code to the user's email. Returns True on success."""
    from vfmBatchProcessing.notifications import _build_html_message, _send_messages

    recipient = (user.email or '').strip()
    if not recipient:
        logger.warning('MFA email skipped for user %s: no email address', user.pk)
        return False

    context = {
        'user_name': user.get_full_name() or user.username,
        'mfa_code': token.code,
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

    Uses hmac.compare_digest for timing-safe comparison to prevent
    timing-based enumeration of valid codes.
    """
    token = (
        MFAToken.objects
        .filter(user=user, used=False)
        .order_by('-created_at')
        .first()
    )
    if not token or not token.is_valid():
        return False

    if not hmac.compare_digest(token.code, code.strip().upper()):
        return False

    token.used = True
    token.save(update_fields=['used'])
    return True
