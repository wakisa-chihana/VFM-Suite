import json
import logging
import re
import threading
from urllib.parse import quote

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse

_thread_locals = threading.local()

logger = logging.getLogger(__name__)
security_logger = logging.getLogger("security")

SENSITIVE_ERROR_RE = re.compile(
    r"(traceback|password|secret|token|key|database|sql|connection|stack)",
    re.I,
)


class CurrentUserMiddleware:
    """
    Middleware that stores the current request user in thread-local storage.

    Useful for model-level save() methods or signals that need access to the
    request user when saving objects outside of admin.save_model or views that
    explicitly set the audit fields.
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
    Sanitize API errors, log security events, and enforce API auth
    consistency.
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

        if self._is_api_response(
            request,
            response,
        ):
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

        next_path = quote(
            request.get_full_path(),
            safe="/?:=&",
        )

        redirect_url = (
            f"{login_url}?next={next_path}"
        )

        return JsonResponse(
            {
                "success": False,
                "error": (
                    "Session expired. "
                    "Redirecting to sign in."
                ),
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
                "security_event status=%s method=%s "
                "path=%s user=%s ip=%s",
                response.status_code,
                request.method,
                request.path,
                (
                    getattr(
                        user,
                        "pk",
                        None,
                    )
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
    Controls access to the VFM Suite Django Admin.

    Access rules:

    1. Superusers have full Admin access.
    2. Non-superusers must be authenticated, active, and staff.
    3. Non-superusers must have at least one permission for a model
       registered in Django Admin.
    4. Users without Admin permissions are denied.
    5. Authorized users must complete Admin MFA.
    6. Django Admin remains responsible for enforcing the user's
       individual model/action permissions.
    """

    ADMIN_PREFIX = "/admin.vfmsuite/"

    def __init__(self, get_response):
        self.get_response = get_response

    @staticmethod
    def _has_admin_permission(user):
        """
        Return True when the user is authorized to enter Django Admin.

        Superusers automatically have access.

        Non-superusers must:
            - be authenticated
            - be active
            - be staff
            - have at least one permission on a model registered
              in Django Admin.
        """

        if not user:
            return False

        if not user.is_authenticated:
            return False

        if not user.is_active:
            return False

        # Superusers have unrestricted Admin access.
        if user.is_superuser:
            return True

        # Django Admin requires staff status for normal users.
        if not user.is_staff:
            return False

        try:
            from django.contrib import admin

            # Check every ModelAdmin registered with the AdminSite.
            for model, model_admin in admin.site._registry.items():
                opts = model._meta

                app_label = opts.app_label
                model_name = opts.model_name

                # If the user has module permissions for this app,
                # they are potentially authorized for that Admin app.
                if user.has_module_perms(app_label):
                    return True

                permissions = (
                    f"{app_label}.view_{model_name}",
                    f"{app_label}.add_{model_name}",
                    f"{app_label}.change_{model_name}",
                    f"{app_label}.delete_{model_name}",
                )

                if any(
                    user.has_perm(permission)
                    for permission in permissions
                ):
                    return True

        except Exception:
            logger.exception(
                "Failed to determine Django Admin permissions "
                "for user=%s",
                getattr(
                    user,
                    "pk",
                    None,
                ),
            )

            return False

        return False

    def __call__(self, request):

        # Only protect the VFM Suite Admin URL.
        if not request.path.startswith(
            self.ADMIN_PREFIX
        ):
            return self.get_response(request)

        user = getattr(
            request,
            "user",
            None,
        )

        # ------------------------------------------------------
        # AUTHENTICATION + ADMIN PERMISSION
        # ------------------------------------------------------
        #
        # Superuser:
        #     allowed.
        #
        # Non-superuser:
        #     must be active.
        #     must be staff.
        #     must have at least one Admin permission.
        #
        if not self._has_admin_permission(user):
            from django.contrib.admin import site as admin_site

            return redirect(
                (
                    admin_site.login_url
                    if hasattr(
                        admin_site,
                        "login_url",
                    )
                    else reverse("signin")
                )
            )

        # ------------------------------------------------------
        # ADMIN MFA
        # ------------------------------------------------------
        if not request.session.get(
            "admin_mfa_verified"
        ):
            request.session[
                "admin_mfa_next"
            ] = request.get_full_path()

            return redirect(
                reverse(
                    "admin_mfa_verify"
                )
            )

        return self.get_response(request)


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
                request.path.startswith(prefix)
                for prefix in self._get_exempt_prefixes()
            )
        ):
            return redirect(
                reverse(
                    "force_password_change"
                )
            )

        return self.get_response(request)