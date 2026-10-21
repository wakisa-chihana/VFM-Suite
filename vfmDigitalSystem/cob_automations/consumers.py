import asyncio
import logging
import re
import socket
import threading
import time

import paramiko
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.utils import timezone

from . import views

logger = logging.getLogger(__name__)

_RUN_LOCK = threading.Lock()
_MAX_STEPS = 100
_MAX_COMMAND_LENGTH = 4096
_MAX_OUTPUT_BYTES = 1024 * 1024

# Asks the server's own bash to expand its own PS1, so the terminal shows the
# prompt exactly as the server does (nothing is hard coded here).
# -l loads the login files (~/.bash_profile, /etc/profile.d), -i loads ~/.bashrc,
# PROMPT_COMMAND is evaluated first because some setups build PS1 inside it.
# ${PS1@P} needs bash >= 4.4; on older bash the markers are missing and the
# page falls back to a plain user@host:~$ prompt.
_PROMPT_CMD = (
    r"""bash -lic 'eval "$PROMPT_COMMAND" >/dev/null 2>&1; """
    r"""printf "__COB_PS1_BEGIN__%s__COB_PS1_END__" "${PS1@P}"' 2>/dev/null"""
)
_PROMPT_RE = re.compile(r"__COB_PS1_BEGIN__(.*?)__COB_PS1_END__", re.DOTALL)


@database_sync_to_async
def _load_configuration(environment):
    record = views.COBAutomationSettings.objects.filter(environment=environment).first()
    return views._normalize_configuration(
        record.configuration if record else {},
        environment,
    )


def _open_ssh_client(environment, port):
    host = views._cob_setting("HOST", environment)
    username = views._cob_setting("USER", environment)
    if not host or not username:
        raise ValueError(
            f"Set T24_COB_{environment.upper()}_HOST and "
            f"T24_COB_{environment.upper()}_USER, or the shared COB host and user."
        )

    client = paramiko.SSHClient()
    known_hosts_file = views._cob_setting("KNOWN_HOSTS_FILE", environment)

    connect_kwargs = {
        "hostname": host,
        "port": port,
        "username": username,
        "timeout": 10,
        "banner_timeout": 10,
        "auth_timeout": 10,
    }
    password = views._cob_setting("SSH_PASSWORD", environment)
    key_path = views._cob_setting("SSH_KEY_PATH", environment)
    if password:
        connect_kwargs.update(
            password=password,
            allow_agent=False,
            look_for_keys=False,
        )
    else:
        connect_kwargs.update(
            allow_agent=True,
            look_for_keys=True,
        )
        if key_path:
            connect_kwargs["key_filename"] = key_path

    try:
        if known_hosts_file:
            client.load_host_keys(known_hosts_file)
        else:
            client.load_system_host_keys()
        client.set_missing_host_key_policy(paramiko.RejectPolicy())
        client.connect(**connect_kwargs)
    except Exception:
        client.close()
        raise
    return client, host, username


def _read_remote(client, command, pty=False, timeout=10):
    """Run a short, fixed read-only command and return its text output ('' on any problem)."""
    stdin = stdout = stderr = None
    try:
        stdin, stdout, stderr = client.exec_command(command, get_pty=pty, timeout=timeout)
        channel = stdout.channel
        channel.settimeout(timeout)
        return stdout.read().decode("utf-8", errors="replace")
    except Exception:
        logger.warning("COB could not read remote output for a prompt/banner command", exc_info=True)
        return ""
    finally:
        if stdout is not None:
            channel = stdout.channel
            for stream in (stdin, stdout, stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        logger.warning("Could not close a COB prompt/banner SSH stream", exc_info=True)
            try:
                channel.close()
            except Exception:
                logger.warning("Could not close a COB prompt/banner SSH channel", exc_info=True)


def _fetch_prompt(client):
    """The prompt exactly as the server's shell renders it, e.g.
    '[vfm.suite] [wchihana@VFMSuite Live ~]$'. Empty string if it cannot be read."""
    text = _read_remote(client, _PROMPT_CMD, pty=True)
    match = _PROMPT_RE.search(text)
    if not match:
        return ""
    # bash wraps colour codes in \x01 \x02 markers; the page strips them too
    return match.group(1).replace("\r", "").replace("\n", " ").strip()


def _fetch_banner(client):
    """The server's own login banner (/etc/motd), or '' if it has none."""
    return _read_remote(client, "cat /etc/motd 2>/dev/null", pty=False).replace("\r", "").strip("\n")


def _connection_error(exc, environment):
    if isinstance(exc, paramiko.AuthenticationException):
        return (
            "The SSH server rejected password authentication. Verify "
            f"T24_COB_{environment.upper()}_USER and T24_COB_SSH_PASSWORD, and confirm "
            "password-based SSH login is enabled for that account."
        )
    if isinstance(exc, paramiko.BadHostKeyException):
        return "The SSH host key does not match the trusted known_hosts entry."
    if isinstance(exc, FileNotFoundError):
        return "A configured SSH key or known_hosts file is missing from the Django runtime."
    if isinstance(exc, PermissionError):
        return "The Django service account cannot read a configured SSH key or known_hosts file."
    if isinstance(exc, socket.gaierror):
        return "The configured COB SSH host could not be resolved from the Django server."
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "The SSH connection timed out. Check network access and the configured port."
    if isinstance(exc, ConnectionRefusedError):
        return "The COB host refused the SSH connection. Verify the SSH port and firewall rules."
    if isinstance(exc, paramiko.SSHException):
        return "SSH negotiation or host-key verification failed. Check the trusted host key."
    if isinstance(exc, ValueError):
        return str(exc)
    return "Could not connect to the COB SSH server. Check the Django service logs for details."


def _configured_steps(configuration):
    configured = configuration.get("steps", [])
    if len(configured) > _MAX_STEPS:
        raise ValueError(f"COB configuration can contain at most {_MAX_STEPS} steps.")

    steps = []
    for index, raw in enumerate(configured):
        if not isinstance(raw, dict):
            raise ValueError(f"Step {index + 1} must be an object.")

        enabled = bool(raw.get("on", False))
        manual = bool(raw.get("manual", False))
        command = raw.get("command", "")
        expected = raw.get("expect", "")
        timeout = raw.get("timeout", 300)
        if not isinstance(command, str) or len(command) > _MAX_COMMAND_LENGTH or "\x00" in command:
            raise ValueError(f"Step {index + 1} has an invalid command.")
        if not isinstance(expected, str):
            raise ValueError(f"Step {index + 1} has an invalid expected-output pattern.")
        if enabled and not manual and not command.strip():
            raise ValueError(f"Enabled step {index + 1} needs a command.")
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 3600:
            raise ValueError(f"Step {index + 1} timeout must be between 1 and 3600 seconds.")
        try:
            re.compile(expected)
        except re.error as exc:
            raise ValueError(f"Step {index + 1} has an invalid expected-output pattern: {exc}.") from exc

        phase = raw.get("phase", "batch")
        if phase not in {"pre", "batch", "post"}:
            raise ValueError(f"Step {index + 1} has an invalid phase.")
        onfail = raw.get("onfail", "stop")
        if onfail not in {"stop", "retry", "continue"}:
            onfail = "stop"
        steps.append(
            {
                "id": f"step-{index}",
                "phase": phase,
                "name": str(raw.get("name") or f"Step {index + 1}")[:160],
                "command": command,
                "expected": expected,
                "timeout": timeout,
                "typ": timeout,
                "manual": manual,
                "on": enabled,
                "onfail": onfail,
                "status": "pending" if enabled else "skipped",
                "actual": "",
            }
        )

    return steps


class COBRunConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        self.ssh_client = None
        self.ssh_host = ""
        self.ssh_user = ""
        self.server_prompt = ""
        self.server_banner = ""
        self.active_channel = None
        self.run_task = None
        self.manual_action = None
        self.manual_action_type = None
        self.resume_event = asyncio.Event()
        self.resume_event.set()
        self.abort_requested = False
        self.pause_requested = False
        self.holds_run_lock = False

        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            await self.close(code=4401)
            return
        if not user.is_staff:
            await self.close(code=4403)
            return

        self.environment = self.scope["url_route"]["kwargs"]["environment"]
        if self.environment not in views.COBAutomationSettings.Environment.values:
            await self.close(code=4400)
            return

        self.configuration = await _load_configuration(self.environment)
        self.steps = []
        self.configuration_error = ""
        try:
            self.steps = _configured_steps(self.configuration)
        except ValueError as exc:
            self.configuration_error = str(exc)
        self.started_at = None
        self.run_has_failures = False
        await self.accept()

        try:
            port = self.configuration["conn"].get("port") or views._cob_port(self.environment)
            self.ssh_client, host, ssh_username = await asyncio.to_thread(
                _open_ssh_client,
                self.environment,
                port,
            )
        except Exception as exc:
            logger.exception("COB SSH connection failed for environment %s", self.environment)
            await self.send_json(
                {
                    "type": "connection",
                    "ok": False,
                    "message": _connection_error(exc, self.environment),
                }
            )
            await self.close(code=4400)
            return

        self.ssh_host = host
        self.ssh_user = ssh_username

        # Read the server's real prompt and login banner. Failure here is not fatal:
        # the page falls back to a plain user@host prompt.
        self.server_prompt, self.server_banner = await asyncio.gather(
            asyncio.to_thread(_fetch_prompt, self.ssh_client),
            asyncio.to_thread(_fetch_banner, self.ssh_client),
        )

        await self.send_json(
            {
                "type": "connection",
                "ok": True,
                "message": "SSH connected",
                "host": self.ssh_host,
                "user": self.ssh_user,
                "prompt": self.server_prompt,
                "banner": self.server_banner,
            }
        )
        await self.send_json(
            {
                "type": "snapshot",
                "run": {
                    "status": "idle",
                    "env": self.environment,
                    "operator": user.get_username(),
                    "user": self.ssh_user,
                    "host": self.ssh_host,
                    "prompt": self.server_prompt,
                    "date": timezone.localdate().isoformat(),
                    "warn_h": self.configuration["thr"].get("total_warn_h"),
                    "instance": {
                        "type": self.configuration["aws"].get("cob_type") or "",
                    },
                    "next_date": "",
                },
                "steps": self._public_steps(),
                "logs": [],
            }
        )
        if self.configuration_error:
            await self.send_json({"type": "error", "message": self.configuration_error})

    async def disconnect(self, close_code):
        if self.run_task and not self.run_task.done():
            self.abort_requested = True
            self.resume_event.set()
            if self.manual_action and not self.manual_action.done():
                self.manual_action.set_result("abort")
            if self.active_channel:
                self.active_channel.close()
            self.run_task.cancel()
        if self.ssh_client:
            await asyncio.to_thread(self.ssh_client.close)
        if self.holds_run_lock:
            _RUN_LOCK.release()
            self.holds_run_lock = False

    def _public_steps(self):
        return [
            {key: value for key, value in step.items() if key != "onfail" and key != "on"}
            for step in self.steps
        ]

    async def receive_json(self, content, **kwargs):
        if not isinstance(content, dict):
            await self.send_json({"type": "error", "message": "Invalid control message."})
            return
        action = content.get("action")
        if action == "start":
            await self._start_run()
        elif action == "pause":
            self.pause_requested = True
            await self.send_json(
                {"type": "log", "stream": "system", "line": "Pause requested; it takes effect after the current step."}
            )
        elif action == "resume":
            self.pause_requested = False
            self.resume_event.set()
        elif action == "abort":
            self.abort_requested = True
            self.resume_event.set()
            if self.manual_action and not self.manual_action.done():
                self.manual_action.set_result("abort")
            if self.active_channel:
                self.active_channel.close()
        elif action in {"confirm", "retry", "skip"}:
            valid_action = (
                action == "confirm" and self.manual_action_type == "manual"
            ) or (
                action in {"retry", "skip"} and self.manual_action_type == "failed"
            )
            if not valid_action:
                return
            if self.manual_action and not self.manual_action.done():
                self.manual_action.set_result(action)
        else:
            await self.send_json({"type": "error", "message": "Unsupported COB control action."})

    async def receive(self, text_data=None, bytes_data=None, **kwargs):
        if bytes_data is not None:
            await self.send_json(
                {"type": "error", "message": "Direct terminal input is disabled; only saved COB steps can run."}
            )
            return
        await super().receive(text_data=text_data, **kwargs)

    async def _start_run(self):
        if self.run_task and not self.run_task.done():
            await self.send_json({"type": "error", "message": "A COB run is already active in this session."})
            return
        transport = self.ssh_client.get_transport() if self.ssh_client else None
        if transport is None or not transport.is_active():
            await self.send_json({"type": "error", "message": "SSH is not connected. Reload the page to reconnect."})
            return

        try:
            self.steps = _configured_steps(self.configuration)
        except ValueError as exc:
            await self.send_json({"type": "error", "message": str(exc)})
            return
        if not any(step["on"] for step in self.steps):
            await self.send_json(
                {
                    "type": "error",
                    "message": "No enabled COB steps are configured. Add and save steps before starting.",
                }
            )
            return

        if not await asyncio.to_thread(_RUN_LOCK.acquire, False):
            await self.send_json({"type": "error", "message": "Another COB run is active on this application worker."})
            return
        self.holds_run_lock = True
        self.abort_requested = False
        self.pause_requested = False
        self.resume_event.set()
        self.started_at = timezone.now()
        self.run_has_failures = False
        await self.send_json(
            {
                "type": "snapshot",
                "run": {
                    "status": "running",
                    "env": self.environment,
                    "operator": self.scope["user"].get_username(),
                    "user": self.ssh_user,
                    "host": self.ssh_host,
                    "prompt": self.server_prompt,
                    "date": timezone.localdate().isoformat(),
                    "started_at": self.started_at.isoformat(),
                    "warn_h": self.configuration["thr"].get("total_warn_h"),
                    "instance": {
                        "type": self.configuration["aws"].get("cob_type") or "",
                    },
                    "next_date": "",
                },
                "steps": self._public_steps(),
                "logs": [],
            }
        )
        self.run_task = asyncio.create_task(self._execute_run())

    async def _execute_run(self):
        await self._send_run("running")
        try:
            index = 0
            while index < len(self.steps):
                await self._wait_if_paused()
                if self.abort_requested:
                    break
                step = self.steps[index]
                if not step["on"]:
                    index += 1
                    continue

                if step["manual"]:
                    action = await self._wait_for_manual_step(step)
                    if action == "abort":
                        break
                    if action == "skip":
                        await self._send_step(step, "skipped", message="Skipped by operator.")
                    else:
                        await self._send_step(step, "success", message="Confirmed by operator.")
                    index += 1
                    continue

                retry_count = 1 if step["onfail"] == "retry" else 0
                while True:
                    succeeded, actual, message = await self._execute_step(step)
                    if succeeded:
                        await self._send_step(step, "success", actual=actual, message=message)
                        break
                    if self.abort_requested:
                        break
                    await self._send_step(step, "failed", actual=actual, message=message)
                    if step["onfail"] == "continue":
                        self.run_has_failures = True
                        break
                    if retry_count:
                        retry_count -= 1
                        await self._send_log("system", f"Retrying step: {step['name']}")
                        continue
                    action = await self._wait_for_failed_step(step)
                    if action == "abort":
                        break
                    if action == "skip":
                        await self._send_step(step, "skipped", actual=actual, message="Skipped by operator.")
                        break
                if self.abort_requested:
                    break
                index += 1

            final_status = (
                "aborted"
                if self.abort_requested
                else "failed"
                if self.run_has_failures
                else "done"
            )
            await self._send_run(final_status)
            if final_status == "done":
                await self._send_log("system", "All configured COB steps completed.")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("COB run failed unexpectedly for environment %s", self.environment)
            await self._send_log("stderr", "The COB run stopped because of an unexpected server error.")
            await self._send_run("failed")
        finally:
            self.active_channel = None
            if self.holds_run_lock:
                _RUN_LOCK.release()
                self.holds_run_lock = False

    async def _wait_if_paused(self):
        if not self.pause_requested:
            return
        self.resume_event.clear()
        await self._send_run("paused")
        await self.resume_event.wait()
        if not self.abort_requested:
            await self._send_run("running")

    async def _wait_for_manual_step(self, step):
        self.manual_action = asyncio.get_running_loop().create_future()
        self.manual_action_type = "manual"
        await self._send_step(step, "waiting", message="Complete this manual step, then confirm to continue.")
        await self._send_run("waiting")
        await self._send_log("system", f"Manual step required: {step['name']}")
        action = await self.manual_action
        self.manual_action = None
        self.manual_action_type = None
        if action != "abort":
            await self._send_run("running")
        return action

    async def _wait_for_failed_step(self, step):
        self.manual_action = asyncio.get_running_loop().create_future()
        self.manual_action_type = "failed"
        await self._send_run("waiting")
        await self._send_log("stderr", f"Step failed: {step['name']}. Choose retry, skip, or abort.")
        action = await self.manual_action
        self.manual_action = None
        self.manual_action_type = None
        if action != "abort":
            await self._send_run("running")
        return action

    async def _execute_step(self, step):
        await self._send_step(step, "running")
        await self._send_log("system", f">> {step['name']}")
        await self._send_log("cmd", step["command"])
        output = bytearray()
        try:
            transport = self.ssh_client.get_transport()
            channel = transport.open_session(timeout=step["timeout"])
            self.active_channel = channel
            channel.settimeout(0.1)
            channel.exec_command(step["command"])
            deadline = time.monotonic() + step["timeout"]

            while True:
                if self.abort_requested:
                    channel.close()
                    return False, "", "Run aborted by operator."
                if time.monotonic() >= deadline:
                    channel.close()
                    return False, _last_line(output), f"Step timed out after {step['timeout']} seconds."

                received = False
                for stream_name, ready, receive in (
                    ("stdout", channel.recv_ready, channel.recv),
                    ("stderr", channel.recv_stderr_ready, channel.recv_stderr),
                ):
                    if ready():
                        data = receive(4096)
                        if data:
                            received = True
                            remaining = _MAX_OUTPUT_BYTES - len(output)
                            if remaining <= 0:
                                channel.close()
                                return False, _last_line(output), "Step output exceeded the 1 MiB limit."
                            output.extend(data[:remaining])
                            text = data[:remaining].decode("utf-8", errors="replace")
                            await self._send_log(stream_name, text)
                            if len(data) > remaining:
                                channel.close()
                                return False, _last_line(output), "Step output exceeded the 1 MiB limit."
                if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                    break
                if not received:
                    await asyncio.sleep(0.05)

            exit_status = channel.recv_exit_status()
            text_output = output.decode("utf-8", errors="replace")
            expected = step["expected"]
            matched = not expected or re.search(expected, text_output, re.MULTILINE) is not None
            if exit_status != 0:
                return False, _last_line(output), f"Remote command exited with status {exit_status}."
            if not matched:
                return False, _last_line(output), "Command completed, but output did not match the expected pattern."
            return True, _last_line(output), "Command completed and expected output matched."
        except Exception as exc:
            logger.exception("COB step execution failed: %s", step["name"])
            return False, _last_line(output), f"Could not execute the remote step ({type(exc).__name__})."
        finally:
            self.active_channel = None

    async def _send_step(self, step, status, **extra):
        await self.send_json({"type": "step", "id": step["id"], "status": status, **extra})

    async def _send_run(self, status):
        await self.send_json({"type": "run", "status": status})

    async def _send_log(self, stream, line):
        await self.send_json(
            {
                "type": "log",
                "ts": timezone.now().isoformat(),
                "stream": stream,
                "line": line,
            }
        )


def _last_line(output):
    text = output.decode("utf-8", errors="replace").strip()
    return text.splitlines()[-1][:500] if text else ""