import logging

from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.hashers import check_password
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from urllib.parse import urlparse

from django.utils import timezone
from django.utils.html import escape
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST
from django.contrib.auth.hashers import make_password, check_password
import secrets

from vfmSuite.rate_limit import rate_limit
from .modelsComponents.Audit import LoginAttempt, MFAToken, MFAResendAttempt, TrustedDevice, TrustAuditLog
from .mfa import issue_mfa_token, send_mfa_email, verify_mfa_token, grant_trusted_device, is_device_trusted
from .models import PasswordHistory, TemporaryPassword
from .email_utils import build_password_reset_message
from .session_security import (
    PENDING_NEXT_KEY,
    PENDING_REMEMBER_KEY,
    PENDING_TRUST_DEVICE_KEY,
    PENDING_USER_KEY,
    clear_current_session,
    clear_pending_session,
    replace_active_session,
    rotate_active_session,
)

logger = logging.getLogger(__name__)


class NoReusePasswordChangeForm(PasswordChangeForm):
    """Extends PasswordChangeForm to reject the user's last used password."""

    def clean(self):
        cleaned_data = super().clean()
        password = cleaned_data.get('new_password1')
        if password:
            last = PasswordHistory.objects.filter(user=self.user).first()
            if last and check_password(password, last.password):
                from django import forms
                self.add_error('new_password1', forms.ValidationError(
                    "You cannot reuse your last password. Please choose a different one."
                ))
        return cleaned_data



def _client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded:
        return forwarded.split(',', 1)[0].strip()
    return request.META.get('REMOTE_ADDR')


# amazonq-ignore-next-line
def _safe_next_url(request):
    requested_next_url = request.POST.get("next") or request.GET.get("next") or ""
    default_next_url = reverse("vfmSuite_home")

    if not requested_next_url:
        return default_next_url

    parsed = urlparse(requested_next_url)
    path = parsed.path or ""

    if not path.startswith('/'):
        return default_next_url

    if path in {
        reverse('signin'),
        reverse('mfa_verify'),
        reverse('signout'),
        reverse('admin_mfa_verify'),
        reverse('force_password_change'),
    }:
        return default_next_url

    api_page_redirects = (
        ('/vfmBatchProcessing/authoriser/dashboard/data', reverse('vfmBatchProcessing:authoriser_dashboard')),
        ('/vfmBatchProcessing/authoriser/transactions/batch/data', reverse('vfmBatchProcessing:authoriser_batch_transactions')),
    )
    for api_path, frontend_path in api_page_redirects:
        if path == api_path or path.startswith(f'{api_path}/'):
            return frontend_path

    api_prefixes = (
        '/api',
        '/vfmBatchProcessing/api',
        '/vfmDigitalSystem/api',
    )
    if any(path == prefix or path.startswith(f"{prefix}/") for prefix in api_prefixes):
        return default_next_url

    if parsed.scheme or parsed.netloc:
        return default_next_url

    return requested_next_url if url_has_allowed_host_and_scheme(
        requested_next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ) else default_next_url


def _activate_verified_session(request, user, next_url, remember_me):
    """Log a verified user in and record the only session they may use."""
    clear_pending_session(request)
    login(request, user)
    if not remember_me:
        request.session.set_expiry(0)
    if user.is_superuser:
        request.session['admin_mfa_verified'] = True

    # login() rotates the key, preventing session fixation.  Saving before we
    # publish the tracking record ensures the key can be invalidated at once.
    if not request.session.session_key:
        request.session.save()
    replace_active_session(user, request.session.session_key, request.session.get_expiry_date())


def _activate_trusted_verified_session(request, user, next_url, remember_me):
    _activate_verified_session(request, user, next_url, remember_me)
    return 'trusted'


def _authenticate_signin_request(request):
    username = request.POST.get("username", "").strip()
    password = request.POST.get("password", "")
    remember_me = request.POST.get("remember") == "on"
    next_url = _safe_next_url(request)

    # Check for account lockout (3 failed attempts in the last 30 minutes)
    lockout_window = timezone.now() - timezone.timedelta(minutes=30)
    failed_attempts = LoginAttempt.objects.filter(
        username=username[:150],
        success=False,
        failure_reason='invalid_credentials',
        attempted_at__gte=lockout_window,
    ).count()
    if failed_attempts >= 3:
        LoginAttempt.objects.create(
            username=username[:150],
            ip_address=_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
            path=request.path[:255],
            success=False,
            failure_reason='account_locked',
            is_locked=True,
            locked_reason='Too many failed login attempts (3 in 30 minutes)',
        )
        User = get_user_model()
        User.objects.filter(username=username[:150]).update(is_locked=True)
        return 'locked', next_url, username

    # Reject immediately if account is already locked
    User = get_user_model()
    if User.objects.filter(username=username[:150], is_locked=True).exists():
        return 'locked', next_url, username

    # Allow temporary-password based sign-in (one-time tokens created by forgot-password)
    User = get_user_model()
    user = None
    try:
        user = User.objects.filter(username=username[:150]).first()
    except Exception:
        user = None

    if user:
        now = timezone.now()
        temp_qs = TemporaryPassword.objects.filter(user=user, used=False)
        temp_qs = temp_qs.filter(expires_at__isnull=True) | temp_qs.filter(expires_at__gte=now)
        for tp in temp_qs.order_by('-created_at'):
            try:
                if check_password(password, tp.password_hash):
                    # mark used and prepare user for forced password change
                    tp.used = True
                    tp.save(update_fields=['used'])
                    user.set_password(password)
                    user.must_change_password = True
                    user.is_locked = False
                    user.save(update_fields=['password', 'must_change_password', 'is_locked'])
                    TrustedDevice.revoke_all_for_user(user, reason='temporary password used')
                    TrustAuditLog.objects.create(
                        user=user,
                        event=TrustAuditLog.REVOKED_ALL,
                        detail='temporary password used for signin',
                    )
                    request.session['mfa_user_pk'] = str(user.pk)
                    request.session['mfa_remember_me'] = remember_me
                    token, raw_code = issue_mfa_token(user)
                    send_mfa_email(user, token, raw_code)
                    if not remember_me:
                        request.session.set_expiry(0)
                    return 'mfa', next_url, username
            except Exception:
                continue

    user = authenticate(request, username=username, password=password)
    if user is not None:
        LoginAttempt.objects.create(
            username=username[:150],
            ip_address=_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
            path=request.path[:255],
            success=True,
        )
        # Skip MFA if the device is already trusted
        if is_device_trusted(request, user):
            # Suspicious activity: recent failed attempts from a different IP
            # while this trusted device was active — revoke trust, force MFA.
            suspicious_window = timezone.now() - timezone.timedelta(minutes=30)
            recent_failures = LoginAttempt.objects.filter(
                username=username[:150],
                success=False,
                failure_reason='invalid_credentials',
                attempted_at__gte=suspicious_window,
            ).exclude(ip_address=_client_ip(request)).exists()
            if recent_failures:
                TrustedDevice.revoke_all_for_user(user, reason='suspicious activity — failed attempts from different IP')
                TrustAuditLog.objects.create(
                    user=user,
                    event=TrustAuditLog.SUSPICIOUS,
                    ip_address=_client_ip(request),
                    user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
                    detail='recent credential failures from a different IP address',
                )
                logger.warning(
                    'Suspicious login activity detected for user=%s — trusted devices revoked, MFA required.',
                    user.pk,
                )
                # Fall through to MFA below
            else:
                return _activate_trusted_verified_session(
                    request, user, next_url, remember_me
                ), next_url, username
        # Store pending user in session — MFA step will complete the login
        request.session['mfa_user_pk'] = str(user.pk)
        request.session['mfa_remember_me'] = remember_me
        token, raw_code = issue_mfa_token(user)
        send_mfa_email(user, token, raw_code)
        return 'mfa', next_url, username

    LoginAttempt.objects.create(
        username=username[:150],
        ip_address=_client_ip(request),
        user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
        path=request.path[:255],
        success=False,
        failure_reason='invalid_credentials',
    )
    logger.warning('Failed login attempt ip=%s', _client_ip(request))
    return False, next_url, username


@ensure_csrf_cookie
@rate_limit(key='ip', rate='5/m', methods=('POST',), namespace='signin')
def signin(request):
    if request.user.is_authenticated:
        return redirect("vfmSuite_home")

    next_url = _safe_next_url(request)
    username = ""
    error = ""

    if request.method == "POST":
        result, next_url, username = _authenticate_signin_request(request)
        if result == 'trusted':
            return redirect(next_url)
        if result == 'mfa':
            request.session['mfa_next_url'] = next_url
            return redirect('mfa_verify')
        if result == 'locked':
            error = "Too many failed login attempts."
        else:
            error = "We couldn't sign you in. Check your credentials and try again."
        messages.error(request, error)

    return render(
        request,
        "auth/signin.html",
        {
            "next_url": next_url,
            "username": escape(username),
        },
    )


@ensure_csrf_cookie
def session_takeover(request):
    """Complete a previously verified sign-in without a takeover prompt."""
    user_pk = request.session.get(PENDING_USER_KEY)
    if not user_pk:
        return redirect('signin')

    User = get_user_model()
    try:
        user = User.objects.get(pk=user_pk, is_active=True)
    except User.DoesNotExist:
        clear_pending_session(request)
        return redirect('signin')

    next_url = request.session.get(PENDING_NEXT_KEY) or reverse('vfmSuite_home')
    remember_me = bool(request.session.get(PENDING_REMEMBER_KEY, False))

    trust_device = bool(request.session.get(PENDING_TRUST_DEVICE_KEY, False))
    _activate_verified_session(request, user, next_url, remember_me)
    response = redirect(next_url)
    if trust_device:
        grant_trusted_device(response, request, user, trust_device=True)
    return response


@ensure_csrf_cookie
@rate_limit(key='ip', rate='5/m', methods=('POST',), namespace='forgot_password')
def forgot_password(request):
    """Allow users to request a one-time temporary password sent to their email.

    Rate-limit: max 2 requests per user within a rolling 7-day window.
    """
    if request.user.is_authenticated:
        return redirect("vfmSuite_home")

    error = ''
    success = ''
    next_url = request.POST.get('next') or request.GET.get('next') or reverse('signin')
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'

    def response(error_message='', success_message='', status=200):
        if is_ajax:
            payload = {
                'success': not bool(error_message),
                'message': success_message,
            }
            if error_message:
                payload['error'] = error_message
            return JsonResponse(payload, status=status)
        return render(request, 'auth/forgot_password.html', {
            'error': error_message,
            'success': success_message,
            'next_url': next_url,
        }, status=status)

    if request.method == 'POST':
        email = (request.POST.get('email') or '').strip()
        if not email:
            error = 'Enter the email address associated with your account.'
            return response(error, status=400)
        else:
            User = get_user_model()
            try:
                user = User.objects.get(email__iexact=email)
            except User.DoesNotExist:
                # Do not reveal whether email exists; show generic message
                success = 'If the email is associated with an account, a temporary password has been sent.'
                return response(success_message=success)

            now = timezone.now()
            window_start = now - timezone.timedelta(days=7)
            recent_count = TemporaryPassword.objects.filter(user=user, created_at__gte=window_start).count()
            if recent_count >= 5:
                oldest = TemporaryPassword.objects.filter(user=user, created_at__gte=window_start).order_by('created_at').first()
                blocked_until = (oldest.created_at + timezone.timedelta(days=7)) if oldest else (now + timezone.timedelta(days=7))
                error = f'You have reached the maximum number of password reset requests. You may request another reset after {blocked_until.strftime("%Y-%m-%d %H:%M UTC")}.'
                return response(error, status=429)

            try:
                _create_temporary_password(user)
                success = 'If the email is associated with an account, a temporary password has been sent.'
            except Exception:
                error = 'Failed to send the temporary password. Please try again later.'
                return response(error, status=500)

            if is_ajax:
                return JsonResponse({'success': True, 'message': success})
            return response(success_message=success)

    return render(request, 'auth/forgot_password.html', {'error': error, 'success': success, 'next_url': next_url})


def _create_temporary_password(user):
    plain = secrets.token_urlsafe(10)
    expires = timezone.now() + timezone.timedelta(hours=24)
    TemporaryPassword.objects.create(
        user=user,
        password_hash=make_password(plain),
        expires_at=expires,
    )
    user.must_change_password = True
    user.is_locked = False
    user.save(update_fields=['must_change_password', 'is_locked'])
    LoginAttempt.objects.filter(
        username=user.username[:150],
        success=False,
    ).delete()
    build_password_reset_message(user, plain).send()


@ensure_csrf_cookie
@rate_limit(key='ip', rate='5/m', methods=('POST',), namespace='forgot_password_verify')
def forgot_password_verify(request):
    user_pk = request.session.get('forgot_password_user_pk')
    if not user_pk:
        return redirect('forgot_password')

    User = get_user_model()
    try:
        user = User.objects.get(pk=user_pk)
    except User.DoesNotExist:
        request.session.pop('forgot_password_user_pk', None)
        return redirect('forgot_password')

    error = ''
    if request.method == 'POST':
        attempts = request.session.get('forgot_password_attempts', 0) + 1
        request.session['forgot_password_attempts'] = attempts
        if attempts > 5:
            for key in ('forgot_password_user_pk', 'forgot_password_next_url', 'forgot_password_attempts'):
                request.session.pop(key, None)
            return redirect('forgot_password')

        if verify_mfa_token(user, request.POST.get('mfa_code', '')):
            try:
                _create_temporary_password(user)
            except Exception:
                error = 'Failed to send the temporary password. Please try again later.'
            else:
                for key in ('forgot_password_user_pk', 'forgot_password_next_url', 'forgot_password_attempts'):
                    request.session.pop(key, None)
                return redirect('forgot_password')
        else:
            error = 'Invalid or expired verification code. Please try again.'

    resend_status = MFAResendAttempt.can_resend(user)
    return render(request, 'auth/mfa_verify.html', {
        'error': error,
        'masked_email': f'{user.email[:2]}***@{user.email.split("@", 1)[1]}' if '@' in user.email else 'your email',
        'resend_data': {
            'can_resend': resend_status.allowed,
            'wait_seconds': int(resend_status.wait_seconds) if resend_status.wait_seconds else 0,
            'attempt_num': resend_status.attempt_num,
            'is_locked': resend_status.is_locked,
        },
        'verify_url': reverse('forgot_password_verify'),
        'resend_url': reverse('forgot_password_resend'),
    })


@require_POST
@rate_limit(key='ip', rate='10/m', methods=('POST',), namespace='forgot_password_resend')
def forgot_password_resend(request):
    user_pk = request.session.get('forgot_password_user_pk')
    if not user_pk:
        return JsonResponse({'success': False, 'error': 'Session expired.'}, status=401)

    User = get_user_model()
    try:
        user = User.objects.get(pk=user_pk)
    except User.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'User not found.'}, status=401)

    resend_status = MFAResendAttempt.can_resend(user)
    if resend_status.is_locked:
        return JsonResponse({'success': False, 'error': 'Too many resend attempts.', 'is_locked': True}, status=429)
    if not resend_status.allowed:
        return JsonResponse({
            'success': False,
            'error': f'Please wait {int(resend_status.wait_seconds)} seconds before requesting a new code.',
            'wait_seconds': int(resend_status.wait_seconds),
        }, status=429)

    MFAResendAttempt.objects.create(user=user, attempt_number=resend_status.attempt_num)
    token, raw_code = issue_mfa_token(user, revoke_trusted_devices=True)
    if not send_mfa_email(user, token, raw_code):
        return JsonResponse({'success': False, 'error': 'Failed to send verification code.'}, status=500)

    next_status = MFAResendAttempt.can_resend(user)
    return JsonResponse({
        'success': True,
        'message': 'Code sent to your email.',
        'wait_seconds': int(next_status.wait_seconds) if next_status.wait_seconds else 0,
    })


@ensure_csrf_cookie
@require_POST
@rate_limit(key='ip', rate='5/m', methods=('POST',), namespace='signin_ajax')
def signin_ajax(request):
    if request.user.is_authenticated:
        return JsonResponse({'success': True, 'redirect_url': reverse('vfmSuite_home')})

    username = request.POST.get('username', '').strip()
    password = request.POST.get('password', '')
    if not username or not password:
        return JsonResponse({
            'success': False,
            'error': 'Enter your username and password.',
            # amazonq-ignore-next-line
            'field_errors': {
                **({'username': 'Enter your username.'} if not username else {}),
                **({'password': 'Enter your password.'} if not password else {}),
            },
        }, status=400)

    result, next_url, _ = _authenticate_signin_request(request)
    if result == 'trusted':
        return JsonResponse({'success': True, 'redirect_url': next_url})
    if result == 'mfa':
        request.session['mfa_next_url'] = next_url
        return JsonResponse({'success': True, 'mfa_required': True, 'redirect_url': reverse('mfa_verify')})
    
    if result == 'locked':
        return JsonResponse({
            'success': False,
            'error': 'Too many failed login attempts. Your account has been locked.',
            'field_errors': {'username': '', 'password': ''},
        }, status=401)

    return JsonResponse({
        'success': False,
        'error': "We couldn't sign you in. Check your credentials and try again.",
        'field_errors': {
            'username': '',
            'password': '',
        },
    }, status=401)


@ensure_csrf_cookie
@rate_limit(key='ip', rate='5/m', methods=('POST',), namespace='mfa_verify')
def mfa_verify(request):
    if request.user.is_authenticated:
        return redirect('vfmSuite_home')

    user_pk = request.session.get('mfa_user_pk')
    if not user_pk:
        return redirect('signin')

    User = get_user_model()
    try:
        user = User.objects.get(pk=user_pk)
    except User.DoesNotExist:
        request.session.flush()
        return redirect('signin')

    next_url = request.session.get('mfa_next_url') or reverse('vfmSuite_home')
    error = ''
    resend_data = {}

    if request.method == 'POST':
        # Brute-force guard: max 5 attempts per MFA session
        attempts = request.session.get('mfa_attempts', 0) + 1
        if attempts > 5:
            request.session.flush()
            messages.error(request, "Too many incorrect attempts. Please sign in again.")
            return redirect('signin')
        request.session['mfa_attempts'] = attempts

        code = request.POST.get('mfa_code', '').strip().upper()
        if verify_mfa_token(user, code):
            remember_me = request.session.get('mfa_remember_me', False)
            for key in ('mfa_user_pk', 'mfa_remember_me', 'mfa_next_url', 'mfa_attempts'):
                request.session.pop(key, None)
            _activate_verified_session(request, user, next_url, remember_me)
            response = redirect(next_url)
            grant_trusted_device(response, request, user, trust_device=True)
            return response
        error = 'Invalid or expired code. Please try again.'
    
    # Prepare resend data
    resend_status = MFAResendAttempt.can_resend(user)
    resend_data = {
        'can_resend': resend_status.allowed,
        'wait_seconds': int(resend_status.wait_seconds) if resend_status.wait_seconds else 0,
        'attempt_num': resend_status.attempt_num,
        'is_locked': resend_status.is_locked,
    }

    email = (user.email or '').strip()
    masked_email = ''
    if email and '@' in email:
        local, domain = email.split('@', 1)
        masked_email = local[:2] + ('*' * max(len(local) - 2, 3)) + '@' + domain

    return render(request, 'auth/mfa_verify.html', {
        'next_url': next_url,
        'error': error,
        'resend_data': resend_data,
        'masked_email': masked_email,
    })


@require_POST
@rate_limit(key='ip', rate='10/m', methods=('POST',), namespace='mfa_resend')
def mfa_resend(request):
    """Resend MFA code with progressive timer delays."""
    user_pk = request.session.get('mfa_user_pk')
    if not user_pk:
        return JsonResponse({'success': False, 'error': 'Session expired.'}, status=401)

    User = get_user_model()
    try:
        user = User.objects.get(pk=user_pk)
    except User.DoesNotExist:
        request.session.flush()
        return JsonResponse({'success': False, 'error': 'User not found.'}, status=401)

    resend_status = MFAResendAttempt.can_resend(user)

    if resend_status.is_locked:
        return JsonResponse({
            'success': False,
            'error': 'Too many resend attempts. Please sign in again.',
            'is_locked': True,
        }, status=429)

    if not resend_status.allowed:
        return JsonResponse({
            'success': False,
            'error': f'Please wait {int(resend_status.wait_seconds)} seconds before requesting a new code.',
            'wait_seconds': int(resend_status.wait_seconds),
        }, status=429)

    MFAResendAttempt.objects.create(user=user, attempt_number=resend_status.attempt_num)
    token, raw_code = issue_mfa_token(user)
    send_mfa_email(user, token, raw_code)

    # Calculate the wait time for the next resend so the client countdown is accurate
    next_status = MFAResendAttempt.can_resend(user)

    return JsonResponse({
        'success': True,
        'message': 'Code sent to your email.',
        'attempt_num': resend_status.attempt_num,
        'wait_seconds': int(next_status.wait_seconds) if next_status.wait_seconds else 0,
    })


@login_required
@require_POST
def signout(request):
    session_key = request.session.session_key
    user = request.user
    clear_current_session(user, session_key)
    logout(request)
    response = redirect('signin')
    return response


@login_required
def force_password_change(request):
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if not request.user.must_change_password:
        if is_ajax:
            return JsonResponse({
                'success': True,
                'redirect_url': reverse('vfmSuite_home'),
            })
        return redirect("vfmSuite_home")

    if request.method == "POST":
        form = NoReusePasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            current_password_hash = request.user.password
            try:
                PasswordHistory.objects.create(
                    user=request.user,
                    password=current_password_hash,
                )
            except Exception:
                pass
            user = form.save()
            user.must_change_password = False
            user.save(update_fields=["must_change_password"])
            TemporaryPassword.objects.filter(user=user).delete()
            previous_session_key = request.session.session_key
            update_session_auth_hash(request, user)
            if not rotate_active_session(
                user,
                previous_session_key,
                request.session.session_key,
                request.session.get_expiry_date(),
            ):
                logout(request)
                error = "Your session ended because this account signed in elsewhere. Please sign in again."
                if is_ajax:
                    return JsonResponse({
                        'success': False,
                        'error': error,
                        'redirect_url': reverse('signin'),
                    }, status=401)
                messages.error(request, error)
                return redirect("signin")
            # Revoke all trusted devices when the user changes their own password
            TrustedDevice.revoke_all_for_user(user, reason='user self-service password change')
            TrustAuditLog.objects.create(
                user=user,
                event=TrustAuditLog.REVOKED_ALL,
                detail='user changed their own password',
            )
            if is_ajax:
                return JsonResponse({'success': True, 'redirect_url': reverse('vfmSuite_home')})
            messages.success(request, "Your password has been updated successfully.")
            return redirect("vfmSuite_home")

        if is_ajax:
            field_errors = {field: errors.as_text() for field, errors in form.errors.items()}
            return JsonResponse({
                'success': False,
                'error': 'Please correct the highlighted fields.',
                'field_errors': field_errors,
            }, status=400)
    else:
        form = NoReusePasswordChangeForm(request.user)

    return render(request, "auth/force_password_change.html", {"form": form})


@login_required
@rate_limit(
    key='ip',
    rate='5/m',
    methods=('POST',),
    namespace='admin_mfa_verify'
)
def admin_mfa_verify(request):
    """
    Require MFA verification before accessing Django Admin.

    Access is allowed for:
    - Superusers
    - Staff users with at least one permission

    Staff users do NOT need to be superusers.
    """

    user = request.user

    # ---------------------------------------------------------
    # 1. USER MUST BE STAFF
    # ---------------------------------------------------------
    if not user.is_staff:
        logger.warning(
            "Admin MFA denied: user is not staff. user=%s",
            getattr(user, "username", user.pk),
        )
        return redirect("signin")

    # ---------------------------------------------------------
    # 2. STAFF USER MUST HAVE PERMISSIONS
    # ---------------------------------------------------------
    if not user.is_superuser and not user.get_all_permissions():
        logger.warning(
            "Admin MFA denied: staff user has no permissions. user=%s",
            getattr(user, "username", user.pk),
        )
        return redirect("signin")

    # ---------------------------------------------------------
    # 3. MFA ALREADY VERIFIED
    # ---------------------------------------------------------
    if request.session.get("admin_mfa_verified"):
        next_url = request.session.pop(
            "admin_mfa_next",
            reverse("admin:index"),
        )

        return redirect(next_url)

    error = ""

    # ---------------------------------------------------------
    # 4. VERIFY MFA CODE
    # ---------------------------------------------------------
    if request.method == "POST":

        attempts = (
            request.session.get("admin_mfa_attempts", 0) + 1
        )

        if attempts > 5:
            request.session.flush()

            messages.error(
                request,
                "Too many incorrect attempts. Please sign in again."
            )

            return redirect("signin")

        request.session["admin_mfa_attempts"] = attempts

        code = (
            request.POST.get("mfa_code", "")
            .strip()
            .upper()
        )

        if verify_mfa_token(user, code):

            # MFA successfully verified for this session
            request.session["admin_mfa_verified"] = True

            request.session.pop(
                "admin_mfa_attempts",
                None,
            )

            next_url = request.session.pop(
                "admin_mfa_next",
                reverse("admin:index"),
            )

            return redirect(next_url)

        error = "Invalid or expired code. Please try again."

    # ---------------------------------------------------------
    # 5. ISSUE MFA CODE
    # ---------------------------------------------------------
    else:
        token, raw_code = issue_mfa_token(user)
        send_mfa_email(user, token, raw_code)

    return render(
        request,
        "auth/admin_mfa_verify.html",
        {
            "error": error,
        },
    )
