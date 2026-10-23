import json
import logging
import os
import socket

from django.core.exceptions import ImproperlyConfigured
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .models import COBAutomationSettings

logger = logging.getLogger(__name__)

_EMPTY_SETTINGS = {
    "conn": {"port": 22},
    "thr": {
        "min_root_gb": None,
        "min_t24_gb": None,
        "batch_warn_h": None,
        "total_warn_h": None,
        "backup_multiplier": None,
    },
    "aws": {
        "region": "",
        "instance_id": "",
        "online_type": "",
        "cob_type": "",
        "auto_change": False,
    },
    "misc": {
        "notify_email": "",
        "slack_webhook": "",
        "pause_on_fail": False,
        "require_confirm_start": False,
        "is_eom": False,
        "kill_filechecker": False,
    },
    "steps": [],
}


def _cob_setting(name, environment, default=""):
    environment_key = f"T24_COB_{environment.upper()}_{name}"
    shared_key = f"T24_COB_{name}"
    return os.environ.get(environment_key, os.environ.get(shared_key, default)).strip()


def _cob_port(environment):
    value = _cob_setting("PORT", environment, "22")
    try:
        port = int(value)
    except ValueError as exc:
        raise ImproperlyConfigured("COB SSH port must be an integer.") from exc
    if not 1 <= port <= 65535:
        raise ImproperlyConfigured("COB SSH port must be between 1 and 65535.")
    return port


def _empty_configuration(environment):
    configuration = json.loads(json.dumps(_EMPTY_SETTINGS))
    configuration["conn"]["env"] = environment
    return configuration


def _normalize_configuration(configuration, environment):
    if not isinstance(configuration, dict):
        configuration = {}
    normalized = _empty_configuration(environment)
    for group in ("conn", "thr", "aws", "misc"):
        values = configuration.get(group)
        if isinstance(values, dict):
            normalized[group].update(values)
    steps = configuration.get("steps")
    normalized["steps"] = steps if isinstance(steps, list) else []
    normalized["conn"]["env"] = environment
    return normalized


def _configuration_profiles():
    return {
        saved.environment: _normalize_configuration(saved.configuration, saved.environment)
        for saved in COBAutomationSettings.objects.all()
    }


@login_required
def process(request):
    if not request.user.is_staff:
        return HttpResponseForbidden("Staff access is required to run COB automation.")

    environment = request.GET.get("env", COBAutomationSettings.Environment.LIVE)
    if environment not in COBAutomationSettings.Environment.values:
        return JsonResponse({"error": "Choose a valid COB environment."}, status=400)
    return render(
        request,
        "vfmDigitalSystem/COB-Atomation/COB-Process.html",
        {
            "config_url": reverse("vfmDigitalSystem:cob_automation_config"),
            "ws_path": f"/ws/cob/run/{environment}/",
            "environment": environment,
        },
    )


@login_required
def configuration(request):
    if not request.user.is_staff:
        return HttpResponseForbidden("Staff access is required to manage server connections.")

    profiles = _configuration_profiles()
    default_configuration = profiles.get(
        COBAutomationSettings.Environment.LIVE,
        _empty_configuration(COBAutomationSettings.Environment.LIVE),
    )
    return render(
        request,
        "vfmDigitalSystem/COB-Atomation/COB-Configurations.html",
        {
            "demo_mode": False,
            "run_url": reverse("vfmDigitalSystem:cob_automation_process"),
            "configuration_save_url": reverse("vfmDigitalSystem:cob_automation_save_config"),
            "connection_test_url": reverse("vfmDigitalSystem:cob_automation_test_connection"),
            "configuration_profiles": profiles,
            "config": default_configuration,
        },
    )


@login_required
@require_POST
def save_configuration(request):
    if not request.user.is_staff:
        return JsonResponse({"ok": False, "error": "Staff access is required."}, status=403)

    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "Invalid JSON request."}, status=400)

    if not isinstance(payload, dict):
        return JsonResponse({"ok": False, "error": "A COB automation configuration is required."}, status=400)
    if any(not isinstance(payload.get(group), dict) for group in ("conn", "thr", "aws", "misc")):
        return JsonResponse({"ok": False, "error": "Configuration groups must be objects."}, status=400)
    if not isinstance(payload.get("steps"), list):
        return JsonResponse({"ok": False, "error": "Procedure steps must be a list."}, status=400)

    environment = payload["conn"].get("env")
    if environment not in COBAutomationSettings.Environment.values:
        return JsonResponse({"ok": False, "error": "Choose a valid environment."}, status=400)

    port = payload["conn"].get("port")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        return JsonResponse({"ok": False, "error": "SSH port must be an integer between 1 and 65535."}, status=400)

    configuration = _normalize_configuration(payload, environment)
    saved, _ = COBAutomationSettings.objects.update_or_create(
        environment=environment,
        defaults={"configuration": configuration},
    )
    return JsonResponse({"ok": True, "configuration": saved.configuration})


@login_required
@require_POST
def test_connection(request):
    if not request.user.is_staff:
        return JsonResponse({"ok": False, "message": "Staff access is required."}, status=403)

    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "message": "Invalid JSON request."}, status=400)

    environment = payload.get("env") if isinstance(payload, dict) else None
    if environment not in COBAutomationSettings.Environment.values:
        return JsonResponse({"ok": False, "message": "Choose a valid environment."}, status=400)

    if "port" in payload:
        port = payload["port"]
    else:
        settings_record = COBAutomationSettings.objects.filter(environment=environment).first()
        port = (
            settings_record.configuration.get("conn", {}).get("port")
            if settings_record
            else _cob_port(environment)
        )
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        return JsonResponse(
            {"ok": False, "message": "SSH port must be an integer between 1 and 65535."},
            status=400,
        )

    host = _cob_setting("HOST", environment)
    if not host:
        return JsonResponse(
            {"ok": False, "message": f"Set T24_COB_{environment.upper()}_HOST or T24_COB_HOST in the server environment."},
            status=400,
        )
    username = _cob_setting("USER", environment)
    if not username:
        return JsonResponse(
            {"ok": False, "message": f"Set T24_COB_{environment.upper()}_USER or T24_COB_USER in the server environment."},
            status=400,
        )
    key_path = _cob_setting("SSH_KEY_PATH", environment)
    password = _cob_setting("SSH_PASSWORD", environment)
    connect_kwargs = {
        "hostname": host,
        "port": port,
        "username": username,
        "timeout": 10,
    }
    if password:
        connect_kwargs["password"] = password
        connect_kwargs["allow_agent"] = False
        connect_kwargs["look_for_keys"] = False
    else:
        connect_kwargs["allow_agent"] = True
        connect_kwargs["look_for_keys"] = True
        if key_path:
            connect_kwargs["key_filename"] = key_path

    import paramiko

    client = paramiko.SSHClient()
    try:
        known_hosts_file = _cob_setting("KNOWN_HOSTS_FILE", environment)
        if known_hosts_file:
            client.load_host_keys(known_hosts_file)
        else:
            client.load_system_host_keys()
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
    except OSError:
        client.close()
        logger.exception("Could not load trusted SSH host keys for COB environment %s", environment)
        return JsonResponse(
            {
                "ok": False,
                "message": (
                    "Could not load the SSH known_hosts file for the Django service account. "
                    "Configure T24_COB_KNOWN_HOSTS_FILE or install the server host key in "
                    "that account's system known_hosts file."
                ),
            },
            status=400,
        )

    try:
        client.connect(**connect_kwargs)
    except paramiko.AuthenticationException:
        client.close()
        logger.exception("SSH authentication failed for COB environment %s", environment)
        if password:
            message = (
                "The SSH server rejected password authentication. Verify T24_COB_USER and "
                "T24_COB_SSH_PASSWORD, and confirm password-based SSH login is enabled "
                "and permitted for that account."
            )
        else:
            message = (
                "The SSH server rejected public-key authentication. Verify T24_COB_USER, "
                "confirm the public key is authorized for that account, and ensure the "
                "Django service account can access the configured key or SSH agent."
            )
        return JsonResponse(
            {"ok": False, "message": message},
            status=400,
        )
    except paramiko.BadHostKeyException:
        client.close()
        logger.exception("SSH host key mismatch for COB environment %s", environment)
        return JsonResponse(
            {
                "ok": False,
                "message": (
                    "The server's SSH host key does not match the trusted known_hosts entry. "
                    "Verify the server fingerprint with your administrator before updating it."
                ),
            },
            status=400,
        )
    except socket.timeout:
        client.close()
        logger.exception("SSH connection timed out for COB environment %s", environment)
        return JsonResponse(
            {"ok": False, "message": "The SSH connection timed out. Check network access and port."},
            status=400,
        )
    except paramiko.SSHException:
        client.close()
        logger.exception("SSH negotiation or host-key verification failed for COB environment %s", environment)
        return JsonResponse(
            {
                "ok": False,
                "message": (
                    "SSH negotiation or host-key verification failed. Confirm the server's "
                    "host key is installed in the Django service account's known_hosts file."
                ),
            },
            status=400,
        )
    except PermissionError:
        client.close()
        logger.exception("The COB SSH service account cannot access a connection file")
        return JsonResponse(
            {
                "ok": False,
                "message": (
                    "The Django service account cannot read the configured SSH key or "
                    "known_hosts file. Check file permissions for the account running Django."
                ),
            },
            status=400,
        )
    except FileNotFoundError:
        client.close()
        logger.exception("A configured COB SSH key or host-key file was not found")
        return JsonResponse(
            {
                "ok": False,
                "message": (
                    "A configured SSH key or known_hosts file is missing from the Django "
                    "runtime. Check that T24_COB_SSH_KEY_PATH and T24_COB_KNOWN_HOSTS_FILE "
                    "use paths available to the running application."
                ),
            },
            status=400,
        )
    except socket.gaierror:
        client.close()
        logger.exception("Could not resolve the COB SSH host")
        return JsonResponse(
            {"ok": False, "message": "The configured COB SSH host could not be resolved."},
            status=400,
        )
    except ConnectionRefusedError:
        client.close()
        logger.exception("The COB SSH host refused the connection")
        return JsonResponse(
            {"ok": False, "message": "The COB host refused the SSH connection. Verify the SSH port and firewall rules."},
            status=400,
        )
    except OSError as exc:
        client.close()
        logger.exception("Could not open SSH connection for COB environment %s", environment)
        return JsonResponse(
            {
                "ok": False,
                "message": (
                    f"Could not open the SSH connection (network error {exc.errno}). "
                    "Check that the host is reachable from the Django server on the configured port."
                ),
            },
            status=400,
        )
    except ValueError:
        client.close()
        logger.exception("Invalid COB SSH connection setting for environment %s", environment)
        return JsonResponse(
            {"ok": False, "message": "An SSH connection setting is invalid. Verify the configured port and key path."},
            status=400,
        )
    client.close()
    return JsonResponse({"ok": True, "message": "SSH connection succeeded."})
