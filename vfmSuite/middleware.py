import json
import logging
import re
import threading
from urllib.parse import quote, urlsplit

from django.conf import settings
from django.contrib.auth import logout
from django.contrib.sessions.exceptions import SessionInterrupted
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import IntegrityError
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from .client_ip import get_client_ip


_thread_locals = threading.local()

logger = logging.getLogger(__name__)
security_logger = logging.getLogger("security")
request_error_logger = logging.getLogger("django.request")

SENSITIVE_ERROR_RE = re.compile(
    r"(traceback|password|secret|token|key|database|sql|connection|stack)",
    re.I,
)

BLOCKED_PATH_PATTERNS = (
    re.compile(r"(^|/)(\.env|\.git|\.svn|\.hg|\.well-known)(/|$)", re.I),
    re.compile(r"(^|/)(ecp|owa|exchange|autodiscover|microsoft\.exchange|\.well-known/security\.txt)(/|$)", re.I),
    re.compile(r"(^|/)(phpmyadmin|wp-admin|admin\.php|console|actuator|sellers\.json|robots\.txt|sitemap\.xml)(/|$)", re.I),
    re.compile(r"(^|/).*\.(env|ini|log|bak|old|cfg|conf)(/|$)", re.I),
)


class RequestExceptionLoggingMiddleware:
    """Log uncaught view exceptions with the ASGI request correlation ID."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_exception(self, request, exception):
        from .logging_utils import current_request_id

        request_error_logger.exception(
            "unhandled_request_exception request_id=%s method=%s path=%s",
            current_request_id(),
            request.method,
            request.path,
            exc_info=(type(exception), exception, exception.__traceback__),
        )
        return None


class ReconnaissanceBlockMiddleware:
    """Reject common scanner and enumeration paths before they reach the app."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path or "/"
        if self._is_blocked_path(path):
            security_logger.warning(
                "blocked_probe path=%s method=%s ip=%s",
                path,
                request.method,
                get_client_ip(request),
            )
            return HttpResponseForbidden("Forbidden")
        return self.get_response(request)

    @staticmethod
    def _is_blocked_path(path):
        lowered = path.lower()
        return any(pattern.search(lowered) for pattern in BLOCKED_PATH_PATTERNS)


class SafeSessionMiddleware(SessionMiddleware):
    """
    Drop-in replacement for django.contrib.sessions.middleware.SessionMiddleware.

    Behaves identically, except when the session row was deleted by a
    concurrent request (e.g. the user signed out in another tab, or another
    login replaced this session) between the moment this request loaded the
    session and the moment the session is saved at the end of the response.

    Stock Django raises SessionInterrupted from process_response(); Django's
    per-middleware exception wrapper then converts that into a bare HTTP 400
    with a traceback in the logs. Nothing is actually broken -- the user was
    simply signed out -- so here we turn it into a clean redirect to the
    sign-in page (or a 401 JSON response for API/AJAX calls).

    NOTE: this must REPLACE SessionMiddleware in settings.MIDDLEWARE, not sit
    above it. Django wraps every middleware in convert_exception_to_response,
    so an outer middleware never sees the exception; it has to be caught
    inside process_response(), which is what this subclass does.
    """

    def process_response(self, request, response):
        try:
            return super().process_response(request, response)
        except SessionInterrupted:
            security_logger.info(
                "session_race_condition path=%s method=%s ip=%s",
                request.path,
                request.method,
                request.META.get(
                    "HTTP_X_FORWARDED_FOR",
                    request.META.get("REMOTE_ADDR", ""),
                ).split(",")[0],
            )

            if self._is_json_request(request):
                new_response = JsonResponse(
                    {
                        "success": False,
                        "error": "Session ended. Please sign in again.",
                        "redirect_url": reverse("signin"),
                    },
                    status=401,
                )
            else:
                new_response = redirect(reverse("signin"))

            # The session row no longer exists, so drop the dead cookie too.
            new_response.delete_cookie(
                settings.SESSION_COOKIE_NAME,
                path=settings.SESSION_COOKIE_PATH,
                domain=settings.SESSION_COOKIE_DOMAIN,
                samesite=settings.SESSION_COOKIE_SAMESITE,
            )
            return new_response

    @staticmethod
    def _is_json_request(request):
        return (
            'application/json' in (request.headers.get('Accept') or '').lower()
            or (request.headers.get('X-Requested-With') or '').lower() == 'xmlhttprequest'
            or request.path.startswith('/vfmBatchProcessing/api/')
            or request.path.startswith('/vfmDigitalSystem/api/')
        )


class CurrentUserMiddleware:
    """
    Stores the current request user in thread-local storage.

    Useful for model-level save() methods or signals that need access
    to the request user when saving objects outside admin.save_model()
    or views that explicitly set the audit fields.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        try:
            _thread_locals.user = getattr(request, "user", None)
        except Exception:
            _thread_locals.user = None

        response = self.get_response(request)

        try:
            _thread_locals.user = None
        except Exception:
            logger.debug(
                "Failed to clear thread-local user",
                exc_info=True,
            )

        return response


class SingleActiveSessionMiddleware:
    """Reject a session cookie once another session has replaced it."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if not getattr(user, 'is_authenticated', False):
            return self.get_response(request)

        # Delayed import keeps application models out of settings startup.
        from userManagement.models import ActiveUserSession

        session_key = request.session.session_key
        now = timezone.now()
        active = ActiveUserSession.objects.filter(
            user=user,
            session_key=session_key,
            expires_at__gt=now,
        ).first()
        if active:
            # Django's session expiry may be sliding, so keep this
            # authorization record current rather than relying on login time.
            ActiveUserSession.objects.filter(pk=active.pk).update(
                expires_at=request.session.get_expiry_date(),
                last_seen_at=now,
            )
            return self.get_response(request)

        # Sessions created by Django-admin or another legitimate auth entry
        # point are adopted on their first request. This keeps the policy
        # system-wide while the unique user row ensures only one can win.
        stale = ActiveUserSession.objects.filter(user=user, expires_at__lte=now)
        stale.delete()
        if not ActiveUserSession.objects.filter(user=user).exists():
            try:
                ActiveUserSession.objects.create(
                    user=user,
                    session_key=session_key,
                    expires_at=request.session.get_expiry_date(),
                    last_seen_at=now,
                )
                return self.get_response(request)
            except IntegrityError:
                # Another simultaneous request registered the user's session.
                # Fall through and reject this now-stale cookie.
                pass

        # This flushes only the stale browser's cookie. It never removes the
        # replacement session (or any other user's session) from the registry.
        logout(request)
        if self._is_json_request(request):
            return JsonResponse(
                {
                    'success': False,
                    'error': 'This session was ended because the account signed in elsewhere.',
                    'redirect_url': f"{reverse('signin')}?session_ended=1",
                },
                status=401,
            )
        return redirect(f"{reverse('signin')}?session_ended=1")

    @staticmethod
    def _is_json_request(request):
        return (
            'application/json' in (request.headers.get('Accept') or '').lower()
            or (request.headers.get('X-Requested-With') or '').lower() == 'xmlhttprequest'
            or request.path.startswith('/vfmBatchProcessing/api/')
            or request.path.startswith('/vfmDigitalSystem/api/')
        )


class SecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        response.setdefault(
            "X-Content-Type-Options",
            "nosniff",
        )

        response.setdefault(
            "Referrer-Policy",
            "strict-origin-when-cross-origin",
        )

        response.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=()",
        )

        csp = getattr(
            settings,
            "CONTENT_SECURITY_POLICY",
            None,
        )

        if csp is None:
            allow_inline = getattr(
                settings,
                "CSP_ALLOW_UNSAFE_INLINE",
                settings.DEBUG,
            )

            script_inline = (
                " 'unsafe-inline'"
                if allow_inline
                else ""
            )

            style_inline = (
                " 'unsafe-inline'"
                if allow_inline
                else ""
            )

            csp = (
                "default-src 'self'; "
                f"script-src 'self'{script_inline} "
                "https://cdn.jsdelivr.net "
                "https://cdnjs.cloudflare.com "
                "https://unpkg.com "
                "https://code.jquery.com; "
                f"style-src 'self'{style_inline} "
                "https://cdn.jsdelivr.net "
                "https://cdnjs.cloudflare.com "
                "https://fonts.googleapis.com "
                "https://unpkg.com; "
                "font-src 'self' data: "
                "https://fonts.gstatic.com "
                "https://cdnjs.cloudflare.com "
                "https://unpkg.com "
                "https://cdn.jsdelivr.net; "
                "img-src 'self' data: https:; "
                "connect-src 'self' ws: wss:; "
                "frame-ancestors 'self'; "
                "base-uri 'self'; "
                "form-action 'self'"
            )

        response.setdefault(
            "Content-Security-Policy",
            csp,
        )

        return response


class ApiSecurityMiddleware:
    """
    Sanitize API errors, log security events,
    and enforce API authentication consistency.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        response = self._normalize_unauthenticated_ajax_redirect(
            request,
            response,
        )

        self._log_security_event(
            request,
            response,
        )

        if self._is_api_response(request, response):
            self._sanitize_json_error(response)

        return response

    def _is_json_like_request(self, request):
        accepts = (
            request.headers.get("Accept") or ""
        ).lower()

        requested_with = (
            request.headers.get("X-Requested-With") or ""
        ).lower()

        return (
            "application/json" in accepts
            or requested_with == "xmlhttprequest"
            or request.path.startswith(
                "/vfmBatchProcessing/api/"
            )
            or request.path.startswith(
                "/vfmDigitalSystem/api/"
            )
            or request.path.startswith(
                "/vfmBatchProcessing/authoriser/transactions/batch/data/"
            )
        )

    def _normalize_unauthenticated_ajax_redirect(
        self,
        request,
        response,
    ):
        user = getattr(
            request,
            "user",
            None,
        )

        if getattr(
            user,
            "is_authenticated",
            False,
        ):
            return response

        if response.status_code not in {
            301,
            302,
            303,
            307,
            308,
        }:
            return response

        if not self._is_json_like_request(request):
            return response

        login_url = reverse("signin")

        next_target = request.get_full_path()
        referer = request.headers.get("Referer", "")
        if referer and url_has_allowed_host_and_scheme(
            referer,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        ):
            referer_parts = urlsplit(referer)
            referer_path = referer_parts.path or "/"
            api_prefixes = (
                "/api",
                "/vfmBatchProcessing/api",
                "/vfmDigitalSystem/api",
                "/vfmBatchProcessing/authoriser/dashboard/data",
                "/vfmBatchProcessing/authoriser/transactions/batch/data",
            )
            if not any(referer_path == prefix or referer_path.startswith(f"{prefix}/") for prefix in api_prefixes):
                next_target = referer_path
                if referer_parts.query:
                    next_target = f"{next_target}?{referer_parts.query}"

        next_path = quote(next_target, safe="/?:=&")

        redirect_url = (
            f"{login_url}?next={next_path}"
        )

        return JsonResponse(
            {
                "success": False,
                "error": "Session expired. Redirecting to sign in.",
                "redirect_url": redirect_url,
            },
            status=401,
        )

    def _is_api_response(
        self,
        request,
        response,
    ):
        content_type = response.get(
            "Content-Type",
            "",
        )

        return (
            request.path.startswith(
                "/vfmBatchProcessing/api/"
            )
            or request.path.startswith(
                "/vfmDigitalSystem/api/"
            )
            or request.path.startswith(
                "/vfmBatchProcessing/authoriser/dashboard/data/"
            )
            or request.path.startswith(
                "/vfmBatchProcessing/authoriser/transactions/batch/data/"
            )
            or "application/json" in content_type
        )

    def _sanitize_json_error(self, response):
        if (
            response.status_code < 400
            or "application/json"
            not in response.get(
                "Content-Type",
                "",
            )
        ):
            return

        try:
            payload = json.loads(
                response.content.decode(
                    response.charset or "utf-8"
                )
            )
        except Exception:
            return

        error = str(
            payload.get(
                "error",
                "",
            )
        )

        if (
            response.status_code >= 500
            or SENSITIVE_ERROR_RE.search(error)
        ):
            payload["error"] = (
                "The request could not be completed. "
                "Please try again or contact support."
            )

            payload.pop(
                "traceback",
                None,
            )

            response.content = json.dumps(
                payload
            ).encode(
                response.charset or "utf-8"
            )

            response["Content-Length"] = str(
                len(response.content)
            )

    def _log_security_event(
        self,
        request,
        response,
    ):
        if (
            response.status_code in {
                401,
                403,
                429,
            }
            or (
                request.method == "POST"
                and response.status_code == 403
            )
        ):
            user = getattr(
                request,
                "user",
                None,
            )

            security_logger.warning(
                "security_event status=%s method=%s path=%s user=%s ip=%s",
                response.status_code,
                request.method,
                request.path,
                (
                    getattr(user, "pk", None)
                    if getattr(
                        user,
                        "is_authenticated",
                        False,
                    )
                    else "anonymous"
                ),
                request.META.get(
                    "HTTP_X_FORWARDED_FOR",
                    request.META.get(
                        "REMOTE_ADDR",
                        "",
                    ),
                ).split(",")[0],
            )


def get_current_user():
    return getattr(
        _thread_locals,
        "user",
        None,
    )


class AdminMFAMiddleware:
    """
    Controls access to the Django Admin.

    Access rules:

    1. Superusers:
       - Full Django Admin access.
       - Can see all registered models.
       - Can perform all permitted actions.

    2. Staff users with permissions:
       - Can enter Django Admin.
       - Can only see models for which they have permissions.
       - Can only perform actions for which they have permissions.

    3. Staff users without permissions:
       - Cannot access Django Admin.

    4. Non-staff users:
       - Cannot access Django Admin.

    Django's AdminSite and ModelAdmin permission system are responsible
    for filtering applications, models and actions.
    """

    ADMIN_PREFIX = "/admin.vfmsuite/"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):

        # ---------------------------------------------------------
        # Only process Django Admin URLs
        # ---------------------------------------------------------

        if not request.path.startswith(
            self.ADMIN_PREFIX
        ):
            return self.get_response(request)

        user = getattr(
            request,
            "user",
            None,
        )

        # ---------------------------------------------------------
        # REAL REQUEST DEBUGGING
        # ---------------------------------------------------------
        #
        # This tells us what the actual browser session sees.
        #

        try:
            permissions = (
                sorted(user.get_all_permissions())
                if (
                    user
                    and user.is_authenticated
                )
                else []
            )
        except Exception:
            permissions = []

        logger.warning(
            "ADMIN DEBUG | "
            "path=%s | "
            "user=%s | "
            "authenticated=%s | "
            "active=%s | "
            "staff=%s | "
            "superuser=%s | "
            "permissions=%s | "
            "mfa=%s",
            request.path,
            getattr(
                user,
                "username",
                None,
            ),
            getattr(
                user,
                "is_authenticated",
                False,
            ),
            getattr(
                user,
                "is_active",
                False,
            ),
            getattr(
                user,
                "is_staff",
                False,
            ),
            getattr(
                user,
                "is_superuser",
                False,
            ),
            permissions,
            request.session.get(
                "admin_mfa_verified",
                False,
            ),
        )

        # ---------------------------------------------------------
        # 1. USER MUST BE AUTHENTICATED
        # ---------------------------------------------------------

        if not user or not user.is_authenticated:

            logger.warning(
                "ADMIN DENIED | "
                "reason=NOT_AUTHENTICATED | "
                "path=%s",
                request.path,
            )

            from django.contrib.admin import site as admin_site

            return redirect(
                getattr(
                    admin_site,
                    "login_url",
                    reverse("signin"),
                )
            )

        # ---------------------------------------------------------
        # 2. SUPERUSER
        # ---------------------------------------------------------
        #
        # Superusers bypass the permission requirement.
        # Django Admin will give them full access.
        #

        if user.is_superuser:

            logger.info(
                "ADMIN ALLOWED | "
                "reason=SUPERUSER | "
                "user=%s",
                user.username,
            )

            return self._check_admin_mfa(
                request
            )

        # ---------------------------------------------------------
        # 3. NON-SUPERUSER MUST BE STAFF
        # ---------------------------------------------------------

        if not user.is_staff:

            logger.warning(
                "ADMIN DENIED | "
                "reason=NOT_STAFF | "
                "user=%s",
                user.username,
            )

            return redirect(
                reverse("signin")
            )

        # ---------------------------------------------------------
        # 4. STAFF USER MUST HAVE PERMISSIONS
        # ---------------------------------------------------------
        #
        # This includes permissions inherited from Groups.
        #

        permissions = user.get_all_permissions()

        if not permissions:

            logger.warning(
                "ADMIN DENIED | "
                "reason=NO_PERMISSIONS | "
                "user=%s",
                user.username,
            )

            return redirect(
                reverse("signin")
            )

        # ---------------------------------------------------------
        # 5. PERMISSION-BASED ADMIN USER
        # ---------------------------------------------------------
        #
        # The user is allowed into Django Admin.
        #
        # Django's AdminSite/ModelAdmin permission system then
        # controls exactly which applications, models and actions
        # are visible.
        #

        logger.info(
            "ADMIN ALLOWED | "
            "reason=STAFF_WITH_PERMISSIONS | "
            "user=%s | "
            "permissions=%s",
            user.username,
            sorted(permissions),
        )

        return self._check_admin_mfa(
            request
        )

    def _check_admin_mfa(
        self,
        request,
    ):
        """
        Require Admin MFA for both superusers and
        permission-based staff administrators.
        """

        if not request.session.get(
            "admin_mfa_verified"
        ):

            logger.warning(
                "ADMIN MFA REQUIRED | "
                "user=%s | "
                "path=%s",
                getattr(
                    request.user,
                    "username",
                    None,
                ),
                request.path,
            )

            request.session[
                "admin_mfa_next"
            ] = request.get_full_path()

            return redirect(
                reverse(
                    "admin_mfa_verify"
                )
            )

        logger.info(
            "ADMIN MFA VERIFIED | "
            "user=%s | "
            "path=%s",
            getattr(
                request.user,
                "username",
                None,
            ),
            request.path,
        )

        return self.get_response(
            request
        )


class ForcePasswordChangeMiddleware:
    """
    Redirect authenticated users who must change their password.
    """

    def __init__(self, get_response):
        self.get_response = get_response
        self._exempt_prefixes = None

    def _get_exempt_prefixes(self):

        if self._exempt_prefixes is None:

            self._exempt_prefixes = (
                reverse(
                    "force_password_change"
                ),
                reverse(
                    "signout"
                ),
                reverse(
                    "mfa_verify"
                ),
                reverse(
                    "admin_mfa_verify"
                ),
                reverse(
                    "admin:index"
                ),
                settings.STATIC_URL,
                "/favicon.ico",
            )

        return self._exempt_prefixes

    def __call__(self, request):

        user = getattr(
            request,
            "user",
            None,
        )

        if (
            user is not None
            and user.is_authenticated
            and getattr(
                user,
                "must_change_password",
                False,
            )
            and not any(
                request.path.startswith(p)
                for p in self._get_exempt_prefixes()
            )
        ):

            return redirect(
                reverse(
                    "force_password_change"
                )
            )

        return self.get_response(
            request
        )