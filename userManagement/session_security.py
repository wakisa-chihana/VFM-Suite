"""Server-side helpers for the single-active-session policy."""

from importlib import import_module

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import ActiveUserSession


PENDING_USER_KEY = 'pending_session_user_pk'
PENDING_NEXT_KEY = 'pending_session_next_url'
PENDING_REMEMBER_KEY = 'pending_session_remember_me'
PENDING_TRUST_DEVICE_KEY = 'pending_session_trust_device'


def _delete_session(session_key):
    """Delete a Django session using the configured session backend."""
    if session_key:
        import_module(settings.SESSION_ENGINE).SessionStore(session_key=session_key).delete()


def clear_pending_session(request):
    for key in (
        PENDING_USER_KEY,
        PENDING_NEXT_KEY,
        PENDING_REMEMBER_KEY,
        PENDING_TRUST_DEVICE_KEY,
    ):
        request.session.pop(key, None)


def replace_active_session(user, session_key, expires_at):
    """Atomically replace a user's session record and invalidate its predecessor."""
    previous_key = None
    with transaction.atomic():
        active = ActiveUserSession.objects.select_for_update().filter(user=user).first()
        if active:
            previous_key = active.session_key
            active.session_key = session_key
            active.expires_at = expires_at
            active.last_seen_at = timezone.now()
            active.save(update_fields=['session_key', 'expires_at', 'last_seen_at'])
        else:
            ActiveUserSession.objects.create(
                user=user,
                session_key=session_key,
                expires_at=expires_at,
            )
    if previous_key and previous_key != session_key:
        _delete_session(previous_key)


def rotate_active_session(user, previous_key, session_key, expires_at):
    """Keep the active-session record in sync with a rotated Django session key."""
    if not previous_key or not session_key or previous_key == session_key:
        return False
    return ActiveUserSession.objects.filter(
        user=user,
        session_key=previous_key,
    ).update(
        session_key=session_key,
        expires_at=expires_at,
        last_seen_at=timezone.now(),
    ) == 1


def clear_current_session(user, session_key):
    """Remove tracking only when the caller owns the currently active key."""
    ActiveUserSession.objects.filter(user=user, session_key=session_key).delete()
