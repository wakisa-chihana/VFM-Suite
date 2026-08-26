"""Idempotent registration for VFM Suite apps shown on the home page."""

from __future__ import annotations

import logging
import textwrap

from typing import Dict, Iterable

from django.apps import apps
from django.conf import settings
from django.db import DatabaseError, OperationalError, ProgrammingError

logger = logging.getLogger(__name__)


# ============================================================
# DEFAULT VFM SUITE APPLICATIONS
# ============================================================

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
    {
        "slug": "admin",
        "name": "Administration",
        "description": "System administration and management",
        "icon": "fas fa-user-shield",
        "url_name": "admin:index",
        "color_from": "from-slate-600",
        "color_to": "to-slate-700",
        "order": 2,
        "is_active": True,
    },
)


# Fields Django admin users are expected to customize per-app once a row
# exists. These are only ever set at creation time; a later re-run of
# ensure_registered_apps() will not clobber admin edits to them.
_PRESENTATION_FIELDS = (
    "name",
    "description",
    "icon",
    "color_from",
    "color_to",
    "order",
    "is_active",
)

# Fields that are determined by code (routes, slugs) rather than admin
# preference, and so should always be kept in sync with the registration
# source even for apps that already exist.
_STRUCTURAL_FIELDS = (
    "url_name",
)

# Cap on how much of an auto-discovered AppConfig's module docstring is
# used as a fallback card description, so a dev-facing multi-paragraph
# docstring never dumps verbatim onto the dashboard.
_AUTO_DESCRIPTION_MAX_CHARS = 160


# ============================================================
# NORMALIZE APPLICATION DATA
# ============================================================

def _normalize_app_data(
    app_data: Dict[str, object] | None,
) -> Dict[str, object] | None:
    """Validate and normalize an application registration definition."""

    if not isinstance(app_data, dict):
        return None

    slug = str(app_data.get("slug", "")).strip()

    if not slug:
        return None

    normalized = dict(app_data)
    normalized["slug"] = slug

    return normalized


# ============================================================
# EXTRACT APPLICATION REGISTRATION FROM APP CONFIG
# ============================================================

def _extract_app_registration_from_config(
    app_config,
) -> Dict[str, object] | None:
    """
    Extract optional VFM application registration metadata from
    an installed Django application.
    """

    registration = getattr(
        app_config,
        "vfm_app_registration",
        None,
    )

    if registration is None:
        registration = getattr(
            app_config.module,
            "VFM_APP_REGISTRATION",
            None,
        )

    if registration is None:
        registration = {
            key.removeprefix("vfm_app_"): value
            for key, value in vars(app_config).items()
            if key.startswith("vfm_app_")
            and key != "vfm_app_registration"
        }

    normalized = _normalize_app_data(registration)

    if normalized is None:
        return None

    normalized.setdefault(
        "name",
        app_config.verbose_name
        or app_config.label.replace("_", " ").title(),
    )

    # Only fall back to the module docstring when no explicit description
    # was supplied, and trim it to a card-appropriate length so a
    # dev-facing multi-paragraph docstring never lands verbatim on the
    # dashboard.
    if not normalized.get("description"):
        raw_doc = (app_config.module.__doc__ or "").strip()
        first_line = raw_doc.splitlines()[0].strip() if raw_doc else ""
        normalized["description"] = textwrap.shorten(
            first_line,
            width=_AUTO_DESCRIPTION_MAX_CHARS,
            placeholder="…",
        )

    normalized.setdefault(
        "icon",
        "fas fa-cube",
    )

    normalized.setdefault(
        "url_name",
        normalized["slug"],
    )

    normalized.setdefault(
        "color_from",
        "from-slate-500",
    )

    normalized.setdefault(
        "color_to",
        "to-slate-600",
    )

    normalized.setdefault(
        "order",
        1000,
    )

    normalized.setdefault(
        "is_active",
        True,
    )

    return normalized


# ============================================================
# ITERATE THROUGH ALL REGISTERED APPLICATIONS
# ============================================================

def _iter_registered_apps() -> Iterable[Dict[str, object]]:
    """
    Yield built-in application definitions and any additional
    applications supplied through settings or Django AppConfig.

    External applications can be registered by adding a
    ``VFM_REGISTERED_APPS`` setting or by defining
    ``vfm_app_registration`` / ``VFM_APP_REGISTRATION`` on an
    installed application's config or module.
    """

    seen_slugs: set[str] = set()

    # --------------------------------------------------------
    # Built-in VFM Suite applications
    # --------------------------------------------------------

    for app_data in DEFAULT_REGISTERED_APPS:
        normalized = _normalize_app_data(app_data)

        if normalized is None:
            continue

        slug = str(normalized["slug"])

        if not slug or slug in seen_slugs:
            continue

        seen_slugs.add(slug)

        yield normalized

    # --------------------------------------------------------
    # Applications supplied through Django settings
    # --------------------------------------------------------

    for app_data in getattr(
        settings,
        "VFM_REGISTERED_APPS",
        (),
    ):
        normalized = _normalize_app_data(app_data)

        if normalized is None:
            logger.warning(
                "Skipping invalid VFM_REGISTERED_APPS entry: %r",
                app_data,
            )
            continue

        slug = str(normalized["slug"])

        if slug in seen_slugs:
            continue

        seen_slugs.add(slug)

        yield normalized

    # --------------------------------------------------------
    # Applications registered through AppConfig
    # --------------------------------------------------------

    for app_config in apps.get_app_configs():
        app_data = _extract_app_registration_from_config(
            app_config
        )

        if app_data is None:
            continue

        slug = str(app_data["slug"])

        if slug in seen_slugs:
            continue

        seen_slugs.add(slug)

        yield app_data


# ============================================================
# ENSURE APPLICATIONS ARE REGISTERED
# ============================================================

def ensure_registered_apps(**kwargs) -> None:
    """
    Ensure all suite applications exist in the
    userManagement.App table.

    This function is safe to call repeatedly and is intended
    to be used from Django's post_migrate signal.

    Registration is intentionally non-fatal. If one application
    cannot be registered, the remaining applications are still
    attempted and Django startup/migrations are not blocked.

    Presentation fields (name, description, icon, color_from,
    color_to, order, is_active) are only ever written when the
    App row is first created — if an admin has since edited any
    of them in Django admin, a later migration will not silently
    overwrite that edit. Structural fields (currently url_name)
    are always kept in sync with the registration source, since
    those reflect real routes rather than admin preference.
    """

    try:
        from userManagement.models import App

    except Exception as exc:  # pragma: no cover
        logger.exception(
            "Could not import App model for VFM Suite "
            "application registration: %s",
            exc,
        )
        return

    # --------------------------------------------------------
    # Register each application independently
    # --------------------------------------------------------

    for app_data in _iter_registered_apps():

        slug = str(app_data["slug"])

        creation_defaults = {
            key: value
            for key, value in app_data.items()
            if key != "slug"
        }

        try:
            app, created = App.objects.get_or_create(
                slug=slug,
                defaults=creation_defaults,
            )

            if created:
                logger.info(
                    "Registered VFM Suite app '%s'.",
                    slug,
                )
                continue

            # Existing app: only resync structural fields, leave any
            # admin-customized presentation fields untouched.
            update_fields = []

            for field in _STRUCTURAL_FIELDS:
                new_value = app_data.get(field)

                if new_value is None:
                    continue

                if getattr(app, field, None) != new_value:
                    setattr(app, field, new_value)
                    update_fields.append(field)

            if update_fields:
                app.save(update_fields=update_fields)
                logger.info(
                    "Resynced structural fields %s for VFM Suite "
                    "app '%s'.",
                    update_fields,
                    slug,
                )
            else:
                logger.debug(
                    "Ensured VFM Suite app '%s' is registered.",
                    slug,
                )

        except (
            DatabaseError,
            OperationalError,
            ProgrammingError,
        ) as exc:

            logger.exception(
                "Could not register VFM Suite app '%s': %s",
                slug,
                exc,
            )

        except Exception as exc:  # pragma: no cover

            logger.exception(
                "Unexpected error registering VFM Suite app '%s': %s",
                slug,
                exc,
            )