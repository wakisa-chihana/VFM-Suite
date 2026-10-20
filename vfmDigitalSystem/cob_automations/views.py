import json
import os

from django.core.exceptions import ValidationError
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_POST

from .models import ServerConnection


def _connection_data(connection):
    return {
        "env": connection.environment,
        "host": connection.host,
        "port": connection.port,
        "user": connection.linux_username,
        "ssh_key": connection.ssh_key_path,
        "sudo_user": connection.sudo_user,
        "jbase_shell": connection.jbase_shell,
    }


def _connection_profiles():
    return {
        connection.environment: _connection_data(connection)
        for connection in ServerConnection.objects.all()
    }


@login_required
def configuration(request):
    profiles = _connection_profiles()
    default_connection = profiles.get(
        ServerConnection.Environment.LIVE,
        {
            "env": ServerConnection.Environment.LIVE,
            "host": "",
            "port": 22,
            "user": "",
            "ssh_key": "",
            "sudo_user": "",
            "jbase_shell": "jsh",
        },
    )
    return render(
        request,
        "vfmDigitalSystem/COB-Atomation/COB-Configurations.html",
        {
            "demo_mode": True,
            "run_url": reverse("vfmDigitalSystem:cob_automation_process"),
            "connection_save_url": reverse("vfmDigitalSystem:cob_automation_save_connection"),
            "connection_test_url": reverse("vfmDigitalSystem:cob_automation_test_connection"),
            "connection_profiles": profiles,
            "connection_config": {"conn": default_connection},
        },
    )


@login_required
@require_POST
def save_connection(request):
    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "error": "Invalid JSON request."}, status=400)

    if not isinstance(payload, dict):
        return JsonResponse({"ok": False, "error": "A connection profile is required."}, status=400)

    environment = payload.get("env")
    if environment not in ServerConnection.Environment.values:
        return JsonResponse({"ok": False, "error": "Choose a valid environment."}, status=400)

    try:
        connection = ServerConnection.objects.get(environment=environment)
    except ServerConnection.DoesNotExist:
        connection = ServerConnection(
            environment=environment,
            "host": "",
        )
    connection.host = str(payload.get("host", "")).strip()
    connection.port = payload.get("port", 22)
    connection.linux_username = str(payload.get("user", "")).strip()
    connection.ssh_key_path = str(payload.get("ssh_key", "")).strip()
    connection.sudo_user = str(payload.get("sudo_user", "")).strip()
    connection.jbase_shell = str(payload.get("jbase_shell", "")).strip()

    try:
        connection.full_clean()
    except ValidationError as exc:
        errors = [
            message
            for messages in exc.message_dict.values()
            for message in messages
        ] if hasattr(exc, "message_dict") else exc.messages
        return JsonResponse({"ok": False, "error": " ".join(errors)}, status=400)

    connection.save()
    return JsonResponse({"ok": True, "connection": _connection_data(connection)})


@login_required
@require_POST
def test_connection(request):
    try:
        payload = json.loads(request.body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"ok": False, "message": "Invalid JSON request."}, status=400)

    environment = payload.get("env") if isinstance(payload, dict) else None
    if environment not in ServerConnection.Environment.values:
        return JsonResponse({"ok": False, "message": "Choose a valid environment."}, status=400)

    try:
        connection = ServerConnection.objects.get(environment=environment)
    except ServerConnection.DoesNotExist:
        return JsonResponse(
            {"ok": False, "message": "Save this environment's connection settings before testing."},
            status=400,
        )

    import paramiko

    client = paramiko.SSHClient()
    try:
        known_hosts_file = os.environ.get("T24_SSH_KNOWN_HOSTS_FILE", "").strip()
        if not known_hosts_file:
            return JsonResponse(
                {
                    "ok": False,
                    "message": "T24_SSH_KNOWN_HOSTS_FILE is missing from the server environment.",
                },
                status=400,
            )
        client.load_host_keys(known_hosts_file)
        client.set_missing_host_key_policy(paramiko.RejectPolicy())

        connect_kwargs = {
            "hostname": connection.host,
            "port": connection.port,
            "username": connection.linux_username,
            "timeout": 10,
        }
        key_path = connection.ssh_key_path or os.environ.get("T24_SSH_KEY_PATH", "").strip()
        password = os.environ.get("T24_SSH_PASSWORD", "").strip()
        if key_path:
            connect_kwargs["key_filename"] = key_path
        elif password:
            connect_kwargs["password"] = password
        else:
            return JsonResponse(
                {
                    "ok": False,
                    "message": "Configure T24_SSH_KEY_PATH or T24_SSH_PASSWORD in the server environment.",
                },
                status=400,
            )
        client.connect(**connect_kwargs)
    except (OSError, ValueError, paramiko.SSHException) as exc:
        client.close()
        return JsonResponse(
            {"ok": False, "message": f"SSH connection failed: {exc}"},
            status=400,
        )
    client.close()
    return JsonResponse({"ok": True, "message": "SSH connection succeeded."})
