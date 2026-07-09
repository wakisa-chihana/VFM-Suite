import logging

from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_POST

from vfmSuite.rate_limit import rate_limit
from .modelsComponents.Audit import LoginAttempt

logger = logging.getLogger(__name__)


def _client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded:
        return forwarded.split(',', 1)[0].strip()
    return request.META.get('REMOTE_ADDR')


def _safe_next_url(request):
    requested_next_url = request.POST.get("next") or request.GET.get("next") or ""
    default_next_url = reverse("vfmSuite_home")
    return requested_next_url if url_has_allowed_host_and_scheme(
        requested_next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ) else default_next_url


def _authenticate_signin_request(request):
    username = request.POST.get("username", "").strip()
    password = request.POST.get("password", "")
    remember_me = request.POST.get("remember") == "on"
    next_url = _safe_next_url(request)

    user = authenticate(request, username=username, password=password)
    if user is not None:
        LoginAttempt.objects.create(
            username=username[:150],
            ip_address=_client_ip(request),
            user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
            path=request.path[:255],
            success=True,
        )
        login(request, user)
        if not remember_me:
            request.session.set_expiry(0)
        return True, next_url, username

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

    if request.method == "POST":
        success, next_url, username = _authenticate_signin_request(request)
        if success:
            return redirect(next_url)
        messages.error(request, "We couldn’t sign you in. Check your credentials and try again.")

    return render(
        request,
        "auth/signin.html",
        {
            "next_url": next_url,
            "username": username,
        },
    )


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
            'field_errors': {
                **({'username': 'Enter your username.'} if not username else {}),
                **({'password': 'Enter your password.'} if not password else {}),
            },
        }, status=400)

    success, next_url, _ = _authenticate_signin_request(request)
    if success:
        return JsonResponse({'success': True, 'redirect_url': next_url})

    return JsonResponse({
        'success': False,
        'error': 'We couldn’t sign you in. Check your credentials and try again.',
        'field_errors': {
            'username': '',
            'password': '',
        },
    }, status=401)


@require_POST
def signout(request):
    logout(request)
    return redirect("signin")