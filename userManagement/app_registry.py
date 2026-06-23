"""Idempotent registration for VFM Suite apps shown on the home page."""

from __future__ import annotations

import logging
from typing import Dict, Iterable

from django.db import DatabaseError, OperationalError, ProgrammingError

logger = logging.getLogger(__name__)

REGISTERED_APPS: Iterable[Dict[str, object]] = (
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

    for app_data in REGISTERED_APPS:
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
