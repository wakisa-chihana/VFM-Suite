"""Idempotent registration for VFM Suite apps shown on the home page."""

from __future__ import annotations

import logging
from typing import Dict, Iterable

from django.apps import apps
from django.conf import settings
from django.db import DatabaseError, OperationalError, ProgrammingError

logger = logging.getLogger(__name__)

DEFAULT_REGISTERED_APPS: Iterable[Dict[str, object]] = (
    {
        "slug": "digital-system",
        "name": "Digital System",
        "description": "COB operations and workflows",
        "icon": "fas fa-chart-line",
        "url_name": "vfmDigitalSystem:dashboard",
        "color_from": "from-orange-500",
        "color_to": "to-orange-600",
        "order": 0,
        "is_active": True,
    },
    {
        "slug": "batch-processing",
        "name": "Batch Processing",
        "description": "Batch operations and payment workflows",
        "icon": "fas fa-layer-group",
        "url_name": "vfmBatchProcessing:dashboard",
        "color_from": "from-purple-500",
        "color_to": "to-purple-600",
        "order": 1,
        "is_active": True,
    },
)


def _normalize_app_data(app_data: Dict[str, object] | None) -> Dict[str, object] | None:
    if not isinstance(app_data, dict):
        return None

    slug = str(app_data.get("slug", "")).strip()
    if not slug:
        return None

    normalized = dict(app_data)
    normalized["slug"] = slug
    return normalized


def _extract_app_registration_from_config(app_config) -> Dict[str, object] | None:
    registration = getattr(app_config, "vfm_app_registration", None)
    if registration is None:
        registration = getattr(app_config.module, "VFM_APP_REGISTRATION", None)

    if registration is None:
        registration = {
            key.removeprefix("vfm_app_"): value
            for key, value in vars(app_config).items()
            if key.startswith("vfm_app_") and key != "vfm_app_registration"
        }

    normalized = _normalize_app_data(registration)
    if normalized is None:
        return None

    normalized.setdefault("name", app_config.verbose_name or app_config.label.replace("_", " ").title())
    normalized.setdefault("description", app_config.module.__doc__ or "")
    normalized.setdefault("icon", "fas fa-cube")
    normalized.setdefault("url_name", normalized["slug"])
    normalized.setdefault("color_from", "from-slate-500")
    normalized.setdefault("color_to", "to-slate-600")
    normalized.setdefault("order", 1000)
    normalized.setdefault("is_active", True)
    return normalized


def _iter_registered_apps() -> Iterable[Dict[str, object]]:
    """
    Yield the built-in app definitions and any extra ones supplied in settings.

    External apps can be registered by adding a ``VFM_REGISTERED_APPS`` setting
    or by defining ``vfm_app_registration`` / ``VFM_APP_REGISTRATION`` on an
    installed app's config or module.
    """
    seen_slugs: set[str] = set()

    for app_data in DEFAULT_REGISTERED_APPS:
        normalized = _normalize_app_data(app_data)
        if normalized is None:
            continue
        slug = normalized["slug"]
        if not slug or slug in seen_slugs:
            continue
        seen_slugs.add(slug)
        yield normalized

    for app_data in getattr(settings, "VFM_REGISTERED_APPS", ()):
        normalized = _normalize_app_data(app_data)
        if normalized is None:
            logger.warning("Skipping invalid VFM_REGISTERED_APPS entry: %r", app_data)
            continue

        slug = normalized["slug"]
        if slug in seen_slugs:
            continue

        seen_slugs.add(slug)
        yield normalized

    for app_config in apps.get_app_configs():
        app_data = _extract_app_registration_from_config(app_config)
        if app_data is None:
            continue

        slug = app_data["slug"]
        if slug in seen_slugs:
            continue

        seen_slugs.add(slug)
        yield app_data


def ensure_registered_apps(**_kwargs) -> None:
    """
    Ensure all suite apps exist in the userManagement.App table.

    Safe to call from Django's post_migrate signal. It is intentionally
    idempotent and non-fatal: if one app row fails, the remaining rows are still
    attempted, and startup/migrations are not blocked.
    """
    try:
        from userManagement.models import App
    except Exception as exc:  # pragma: no cover - defensive startup guard
        logger.exception("Could not import App model for VFM Suite app registration: %s", exc)
        return

    for app_data in _iter_registered_apps():
        slug = str(app_data["slug"])
        defaults = {key: value for key, value in app_data.items() if key != "slug"}
        try:
            app, created = App.objects.update_or_create(slug=slug, defaults=defaults)
            if created:
                logger.info("Registered VFM Suite app '%s'.", slug)
            else:
                logger.debug("Ensured VFM Suite app '%s' is registered.", slug)
        except (DatabaseError, OperationalError, ProgrammingError) as exc:
            logger.exception("Could not register VFM Suite app '%s': %s", slug, exc)
        except Exception as exc:  # pragma: no cover - keep registration non-fatal
            logger.exception("Unexpected error registering VFM Suite app '%s': %s", slug, exc)
