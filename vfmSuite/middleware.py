import threading

_thread_locals = threading.local()


class CurrentUserMiddleware:
    """Middleware that stores the current request user in thread-local storage.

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
            pass

        return response


def get_current_user():
    return getattr(_thread_locals, "user", None)
