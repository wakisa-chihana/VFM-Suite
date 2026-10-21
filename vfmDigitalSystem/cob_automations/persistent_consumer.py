import asyncio
import base64
import codecs
import logging
import uuid
from datetime import timedelta

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.db import ProgrammingError, transaction
from django.utils import timezone

from . import views
from .consumers import (
    _configured_steps,
    _connection_error,
    _fetch_banner,
    _fetch_prompt,
    _load_configuration,
    _open_ssh_client,
)
from .models import COBRun, COBRunArchive, COBRunLog, COBRunLogArchive
from .persistent_runner import (
    launch_remote_run,
    read_remote_file,
    read_remote_snapshot,
    read_remote_state,
    write_remote_control,
)

logger = logging.getLogger(__name__)
_ACTIVE_STATUSES = (
    COBRun.Status.STARTING,
    COBRun.Status.RUNNING,
    COBRun.Status.PAUSED,
    COBRun.Status.WAITING,
)
_LOG_PAGE_SIZE = 64
_POLL_INTERVAL_SECONDS = 1
_POST_RUN_QUIET_SECONDS = 30
_RETENTION_DAYS = 5
_MAX_PTY_INPUT_LENGTH = 8192
_PTY_OUTPUT_CHUNK = 32768


def _sudo_password(environment):
    return (
        views._cob_setting("SUDO_PASSWORD", environment)
        or views._cob_setting("SSH_PASSWORD", environment)
        or ""
    )


def _open_pty_channel(client, cols, rows):
    return client.invoke_shell(
        term="xterm-256color",
        width=max(1, min(int(cols), 300)),
        height=max(1, min(int(rows), 100)),
    )


def _public_steps(steps):
    return [
        {key: value for key, value in step.items() if key not in {"on", "onfail"}}
        for step in steps
    ]


def _public_run(run):
    return {
        "id": str(run.pk),
        "status": run.status,
        "env": run.environment,
        "operator": run.operator_name,
        "user": views._cob_setting("USER", run.environment) or run.operator_name,
        "host": run.host,
        "prompt": run.prompt,
        "started_at": run.started_at.isoformat(),
        "date": timezone.localtime(run.started_at).date().isoformat(),
        "current_step": run.current_step,
        "steps": run.steps,
    }


@database_sync_to_async
def _recent_runs(environment):
    return [{
        "id": "all",
        "environment": environment,
        "operator": "All operators",
        "status": "All dates",
        "started_at": timezone.now().isoformat(),
    }]


@database_sync_to_async
def _get_run(run_id, environment):
    try:
        return COBRun.objects.get(pk=run_id, environment=environment)
    except (COBRun.DoesNotExist, ValueError, TypeError):
        return None


@database_sync_to_async
def _latest_run(environment):
    return COBRun.objects.filter(
        environment=environment,
        started_at__gte=timezone.now() - timedelta(days=_RETENTION_DAYS),
    ).first()


@database_sync_to_async
def _all_history_page(environment, before_sequence=None):
    live_query = COBRunLog.objects.filter(run__environment=environment)
    archive_query = COBRunLogArchive.objects.filter(run__environment=environment)
    if before_sequence is not None:
        live_query = live_query.filter(sequence__lt=before_sequence)
        archive_query = archive_query.filter(sequence__lt=before_sequence)

    fields = ("sequence", "captured_at", "stream", "content", "run_id", "run__prompt")
    rows = list(live_query.order_by("-sequence").values(*fields)[:_LOG_PAGE_SIZE])
    rows.extend(list(archive_query.order_by("-sequence").values(*fields)[:_LOG_PAGE_SIZE]))
    rows.sort(key=lambda row: row["sequence"], reverse=True)
    rows = rows[:_LOG_PAGE_SIZE]
    rows.reverse()

    logs = []
    for row in rows:
        content = row["content"]
        if row["stream"] == "event":
            readable_events = []
            for raw_line in content.splitlines():
                fields = raw_line.split("\t", 3)
                if len(fields) == 4 and fields[1].isdigit():
                    readable_events.append(
                        f"Step {int(fields[1]) + 1} {fields[2]}: {fields[3]}"
                    )
                elif raw_line:
                    readable_events.append(raw_line)
            content = "\n".join(readable_events)
        logs.append({
            "sequence": row["sequence"],
            "ts": row["captured_at"].isoformat(),
            "stream": row["stream"],
            "line": content,
            "run_id": str(row["run_id"]),
            "prompt": row["run__prompt"],
        })

    oldest_sequence = rows[0]["sequence"] if rows else None
    has_older = bool(
        oldest_sequence is not None
        and (
            COBRunLog.objects.filter(
                run__environment=environment,
                sequence__lt=oldest_sequence,
            ).exists()
            or COBRunLogArchive.objects.filter(
                run__environment=environment,
                sequence__lt=oldest_sequence,
            ).exists()
        )
    )
    return {
        "logs": logs,
        "has_older": has_older,
        "oldest_sequence": oldest_sequence,
    }


@database_sync_to_async
def _active_runs(environment):
    return list(
        COBRun.objects.filter(
            environment=environment,
            status__in=_ACTIVE_STATUSES,
        ).order_by("-started_at")
    )


@database_sync_to_async
def _create_run(environment, user, host, steps, prompt):
    with transaction.atomic():
        settings_record = (
            views.COBAutomationSettings.objects.select_for_update()
            .filter(environment=environment)
            .first()
        )
        if settings_record is None:
            raise ValueError("Save the COB configuration before starting a run.")
        if COBRun.objects.filter(environment=environment, status__in=_ACTIVE_STATUSES).exists():
            raise ValueError("A COB run is already active. Attach to it before starting another.")
        run = COBRun.objects.create(
            environment=environment,
            operator=user,
            operator_name=user.get_username(),
            host=host,
            prompt=prompt,
            remote_directory=f".vfm-cob/runs/{uuid.uuid4().hex}",
            steps=steps,
        )
        return run


@database_sync_to_async
def _set_run_state(run_id, status, current_step=None, finished=False):
    run = COBRun.objects.get(pk=run_id)
    state_changed = run.status != status
    step_changed = run.current_step != (
        current_step if current_step is not None and current_step >= 0 else None
    )
    previous_finished_at = run.finished_at
    run.status = status
    run.current_step = current_step if current_step is not None and current_step >= 0 else None
    if finished and previous_finished_at is None:
        run.finished_at = timezone.now()
    if state_changed or step_changed or (finished and previous_finished_at is None):
        run.save(update_fields=["status", "current_step", "finished_at", "updated_at"])
    return run


@database_sync_to_async
def _append_remote_output(run_id, expected_offset, content, byte_length):
    with transaction.atomic():
        run = COBRun.objects.select_for_update().get(pk=run_id)
        if run.last_output_offset != expected_offset:
            return None
        COBRunLog.objects.create(run=run, stream="stdout", content=content)
        run.last_output_offset += byte_length
        run.save(update_fields=["last_output_offset", "updated_at"])
        return run.last_output_offset


@database_sync_to_async
def _append_pty_output(run_id, content):
    if not run_id:
        return None
    log = COBRunLog.objects.create(
        run_id=run_id,
        stream="pty",
        content=content,
    )
    return {
        "sequence": log.sequence,
        "ts": log.captured_at.isoformat(),
        "stream": log.stream,
        "line": log.content,
        "run_id": str(run_id),
    }


@database_sync_to_async
def _append_remote_events(run_id, expected_offset, content, byte_length):
    with transaction.atomic():
        run = COBRun.objects.select_for_update().get(pk=run_id)
        if run.last_event_offset != expected_offset:
            return None
        parsed_events = []
        for raw_line in content.splitlines():
            fields = raw_line.split("\t", 3)
            if len(fields) != 4 or not fields[1].isdigit():
                continue
            parsed_events.append(
                {
                    "ts": fields[0],
                    "index": int(fields[1]),
                    "status": fields[2],
                    "message": fields[3],
                }
            )
        COBRunLog.objects.create(run=run, stream="event", content=content)
        run.last_event_offset += byte_length
        steps = list(run.steps)
        for event in parsed_events:
            index = event["index"]
            if index < len(steps):
                steps[index]["status"] = event["status"]
                steps[index]["message"] = event["message"]
                steps[index]["actual"] = event["message"]
        run.steps = steps
        run.save(update_fields=["last_event_offset", "steps", "updated_at"])
    return parsed_events


@database_sync_to_async
def _log_page(run_id, before_sequence=None):
    query = COBRunLog.objects.filter(run_id=run_id).exclude(stream="event")
    if before_sequence:
        query = query.filter(sequence__lt=before_sequence)
    rows = list(query.order_by("-sequence")[:_LOG_PAGE_SIZE])
    rows.reverse()
    return {
        "logs": [
            {
                "sequence": row.sequence,
                "ts": row.captured_at.isoformat(),
                "stream": row.stream,
                "line": row.content,
                "run_id": str(run_id),
            }
            for row in rows
        ],
        "has_older": bool(rows)
        and COBRunLog.objects.filter(run_id=run_id, sequence__lt=rows[0].sequence)
        .exclude(stream="event")
        .exists(),
        "oldest_sequence": rows[0].sequence if rows else None,
    }


class COBRunConsumer(AsyncJsonWebsocketConsumer):
    async def connect(self):
        self.ssh_client = None
        self.ssh_lock = asyncio.Lock()
        self.monitor_task = None
        self.pty_channel = None
        self.pty_task = None
        self.pty_persistence_warned = False
        self.run = None
        self.configuration = {}
        self.ssh_prompt = ""
        self.ssh_banner = ""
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
        await self.accept()
        try:
            port = self.configuration["conn"].get("port") or views._cob_port(self.environment)
            self.ssh_client, self.ssh_host, self.ssh_user = await asyncio.to_thread(
                _open_ssh_client,
                self.environment,
                port,
            )
            self.ssh_prompt = await asyncio.to_thread(_fetch_prompt, self.ssh_client)
            self.ssh_banner = await asyncio.to_thread(_fetch_banner, self.ssh_client)
        except Exception as exc:
            logger.exception("COB SSH connection failed for environment %s", self.environment)
            self.ssh_client = None
            self.ssh_host = views._cob_setting("HOST", self.environment) or ""
            self.ssh_user = views._cob_setting("USER", self.environment) or ""
            await self.send_json(
                {"type": "connection", "ok": False, "message": _connection_error(exc, self.environment)}
            )

        await self.send_json(
            {
                "type": "connection",
                "ok": bool(self.ssh_client),
                "message": "SSH connected" if self.ssh_client else "SSH unavailable; showing saved run history",
                "host": self.ssh_host,
                "user": self.ssh_user,
                "prompt": self.ssh_prompt,
                "banner": self.ssh_banner,
            }
        )
        await self.send_json(
            {
                "type": "sessions",
                "sessions": await _recent_runs(self.environment),
                "selected": "all",
            }
        )
        try:
            active_runs = await _active_runs(self.environment)
            active_run = active_runs[0] if active_runs else None
            selected_run = active_run or await _latest_run(self.environment)
            if selected_run:
                await self._attach_run(selected_run)
            else:
                await self._send_idle_snapshot()
        except ProgrammingError:
            logger.exception(
                "COB database schema is not up to date for environment %s",
                self.environment,
            )
            await self.send_json(
                {
                    "type": "fatal",
                    "message": (
                        "COB controls are unavailable because the database migration "
                        "is missing. Run `python manage.py migrate --noinput` on the "
                        "server, then reload this page."
                    ),
                }
            )
            await self.close(code=4500)

    async def disconnect(self, _close_code):
        await self._close_pty()
        if self.monitor_task and not self.monitor_task.done():
            self.monitor_task.cancel()
            try:
                await self.monitor_task
            except asyncio.CancelledError:
                pass
        async with self.ssh_lock:
            client = self.ssh_client
            self.ssh_client = None
            if client:
                await asyncio.to_thread(client.close)

    async def _ssh_call(self, operation, *args):
        async with self.ssh_lock:
            client = self.ssh_client
            if not client:
                raise ConnectionError("SSH is unavailable for COB remote operations.")
            task = asyncio.create_task(asyncio.to_thread(operation, client, *args))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                try:
                    await asyncio.shield(task)
                except Exception:
                    logger.exception("COB SSH operation failed while its caller was cancelled")
                raise

    async def _send_idle_snapshot(self):
        try:
            steps = _configured_steps(self.configuration)
        except ValueError as exc:
            steps = []
            await self.send_json({"type": "error", "message": str(exc)})
        await self.send_json(
            {
                "type": "snapshot",
                "run": {
                    "status": "idle",
                    "env": self.environment,
                    "operator": self.scope["user"].get_username(),
                    "user": self.ssh_user,
                    "host": self.ssh_host,
                    "date": timezone.localdate().isoformat(),
                    "instance": {"type": self.configuration["aws"].get("cob_type") or ""},
                    "next_date": "",
                },
                "steps": _public_steps(steps),
                "logs": [],
                "has_older": False,
            }
        )

    async def _attach_run(self, run):
        if self.monitor_task and not self.monitor_task.done():
            self.monitor_task.cancel()
        self.run = run
        should_monitor = False

        if self.ssh_client:
            try:
                await self._sync_remote_files(run.pk, send_live=False)
                remote_state = None
                for _ in range(5):
                    remote_state = await self._ssh_call(read_remote_state, run.pk)
                    if remote_state["alive"] or remote_state["status"] != "starting":
                        break
                    await asyncio.sleep(1)
                if run.status in _ACTIVE_STATUSES:
                    if not remote_state["alive"] and remote_state["status"] not in {
                        "done",
                        "failed",
                        "aborted",
                    }:
                        still_starting = (
                            remote_state["status"] == "starting"
                            and run.started_at > timezone.now() - timedelta(seconds=30)
                        )
                        if not still_starting:
                            run = await _set_run_state(
                                run.pk,
                                COBRun.Status.INTERRUPTED,
                                remote_state["step"],
                                finished=True,
                            )
                            self.run = run
                            await self._append_system_log(
                                "Remote runner is no longer active. The run was marked interrupted and was not restarted."
                            )
                    else:
                        await self._apply_remote_state(remote_state)
                should_monitor = remote_state["alive"] or run.status in _ACTIVE_STATUSES
                run = await _get_run(run.pk, self.environment)
            except Exception:
                logger.exception("Could not inspect persistent COB run %s", run.pk)

        self.run = run
        page = await _log_page(run.pk)
        self.run = await _get_run(run.pk, self.environment)
        await self.send_json(
            {
                "type": "snapshot",
                "run": _public_run(self.run),
                "steps": self.run.steps,
                "logs": page["logs"],
                "has_older": page["has_older"],
            }
        )
        if self.ssh_client and should_monitor:
            self.monitor_task = asyncio.create_task(self._monitor_run(str(self.run.pk)))

    async def _append_system_log(self, content):
        if not self.run:
            return
        log = await database_sync_to_async(COBRunLog.objects.create)(
            run=self.run,
            stream="system",
            content=content,
        )
        await self.send_json(
            {
                "type": "log",
                "sequence": log.sequence,
                "ts": log.captured_at.isoformat(),
                "stream": "system",
                "line": content,
                "run_id": str(self.run.pk),
            }
        )

    async def receive_json(self, content, **_kwargs):
        if not isinstance(content, dict):
            await self.send_json({"type": "error", "message": "Invalid control message."})
            return
        action = content.get("action")
        if action == "pty_open":
            await self._open_pty(content.get("cols"), content.get("rows"))
        elif action == "pty_input":
            await self._write_pty(content.get("data"))
        elif action == "pty_resize":
            await self._resize_pty(content.get("cols"), content.get("rows"))
        elif action == "start":
            await self._start_run()
        elif action == "attach":
            await self._attach_selected_run(content.get("run_id"))
        elif action == "older":
            await self._send_older_logs(
                content.get("before_sequence"),
                content.get("history_all") is True,
            )
        elif action == "history_all":
            await self._send_all_history()
        elif action in {"pause", "resume", "abort", "confirm", "retry", "skip"}:
            await self._send_remote_control(action)
        else:
            await self.send_json({"type": "error", "message": "Unsupported COB control action."})

    async def _open_pty(self, cols, rows):
        await self._close_pty()
        if not self.ssh_client:
            await self.send_json(
                {
                    "type": "pty_unavailable",
                    "message": "Interactive shell is unavailable because SSH is disconnected.",
                }
            )
            return
        try:
            channel = await self._ssh_call(_open_pty_channel, cols or 80, rows or 24)
        except Exception:
            logger.exception("Could not open interactive COB shell for %s", self.environment)
            await self.send_json(
                {
                    "type": "pty_unavailable",
                    "message": "Could not open an interactive SSH shell. Check the server SSH account and logs.",
                }
            )
            return
        self.pty_channel = channel
        await self.send_json({"type": "pty_ready"})
        self.pty_task = asyncio.create_task(self._stream_pty(channel))

    async def _stream_pty(self, channel):
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while True:
                if channel.recv_ready():
                    data = channel.recv(_PTY_OUTPUT_CHUNK)
                    if data:
                        text = decoder.decode(data)
                        saved_log = None
                        if self.run and text:
                            try:
                                saved_log = await _append_pty_output(
                                    self.run.pk,
                                    text,
                                )
                            except Exception:
                                logger.exception(
                                    "Could not persist interactive COB shell output for run %s",
                                    self.run.pk,
                                )
                                if not self.pty_persistence_warned:
                                    self.pty_persistence_warned = True
                                    await self.send_json(
                                        {
                                            "type": "error",
                                            "message": "Terminal output is visible, but could not be saved to the COB logs.",
                                        }
                                    )
                        await self.send_json(
                            {
                                "type": "pty_output",
                                "b64": base64.b64encode(data).decode("ascii"),
                            }
                        )
                        if saved_log:
                            await self.send_json({"type": "log", **saved_log})
                elif channel.closed or not channel.active or channel.exit_status_ready():
                    break
                else:
                    await asyncio.sleep(0.03)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Interactive COB shell stream failed for %s", self.environment)
            await self.send_json(
                {
                    "type": "pty_unavailable",
                    "message": "The interactive SSH shell stream failed. Reconnect and open a new shell.",
                }
            )
        finally:
            remaining = decoder.decode(b"", final=True)
            if remaining and self.run:
                try:
                    saved_log = await _append_pty_output(self.run.pk, remaining)
                    if saved_log:
                        await self.send_json({"type": "log", **saved_log})
                except Exception:
                    logger.exception(
                        "Could not persist final interactive COB shell output for run %s",
                        self.run.pk,
                    )
            if self.pty_channel is channel:
                self.pty_channel = None
                await self.send_json({"type": "pty_closed"})

    async def _write_pty(self, data):
        channel = self.pty_channel
        if not channel or not isinstance(data, str) or len(data) > _MAX_PTY_INPUT_LENGTH:
            await self.send_json(
                {"type": "error", "message": "Interactive shell input is unavailable or too large."}
            )
            return
        try:
            await asyncio.to_thread(channel.sendall, data.encode("utf-8"))
        except Exception:
            logger.exception("Could not send input to interactive COB shell")
            await self.send_json(
                {"type": "error", "message": "Could not send input to the interactive SSH shell."}
            )

    async def _resize_pty(self, cols, rows):
        channel = self.pty_channel
        if not channel:
            return
        try:
            width = max(1, min(int(cols), 300))
            height = max(1, min(int(rows), 100))
        except (TypeError, ValueError):
            await self.send_json({"type": "error", "message": "Invalid terminal dimensions."})
            return
        try:
            await asyncio.to_thread(channel.resize_pty, width=width, height=height)
        except Exception:
            logger.exception("Could not resize interactive COB shell")
            await self.send_json(
                {"type": "error", "message": "Could not resize the interactive SSH shell."}
            )

    async def _close_pty(self):
        channel = self.pty_channel
        task = self.pty_task
        self.pty_channel = None
        self.pty_task = None
        if task and task is not asyncio.current_task() and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if channel and not channel.closed:
            await asyncio.to_thread(channel.close)

    async def _attach_selected_run(self, run_id):
        run = await _get_run(run_id, self.environment)
        if not run:
            await self.send_json({"type": "error", "message": "That COB session was not found."})
            return
        await self._attach_run(run)

    async def _send_older_logs(self, before_sequence, history_all=False):
        if not isinstance(before_sequence, int):
            await self.send_json({"type": "error", "message": "Choose a COB session before loading history."})
            return
        if history_all:
            page = await _all_history_page(self.environment, before_sequence)
        elif self.run:
            page = await _log_page(self.run.pk, before_sequence)
        else:
            await self.send_json({"type": "error", "message": "Choose a COB session before loading history."})
            return
        await self.send_json({"type": "history_page", **page})

    async def _send_all_history(self):
        page = await _all_history_page(self.environment)
        await self.send_json({"type": "history_snapshot", **page})

    async def _start_run(self):
        if not self.ssh_client:
            await self.send_json({"type": "error", "message": "SSH is not connected. Reload the page to reconnect."})
            return
        try:
            steps = _configured_steps(self.configuration)
        except ValueError as exc:
            await self.send_json({"type": "error", "message": str(exc)})
            return
        if not any(step["on"] for step in steps):
            await self.send_json({"type": "error", "message": "No enabled COB steps are configured. Add and save steps before starting."})
            return
        live_runs = []
        for active_run in await _active_runs(self.environment):
            try:
                remote_state = await self._ssh_call(read_remote_state, active_run.pk)
            except Exception:
                logger.exception("Could not reconcile active COB run %s", active_run.pk)
                await self.send_json(
                    {
                        "type": "error",
                        "message": "An existing COB run could not be checked on the host. No new run was started.",
                    }
                )
                return

            if remote_state["status"] in {"done", "failed", "aborted"}:
                final_status = {
                    "done": COBRun.Status.DONE,
                    "failed": COBRun.Status.FAILED,
                    "aborted": COBRun.Status.ABORTED,
                }[remote_state["status"]]
                await _set_run_state(
                    active_run.pk,
                    final_status,
                    remote_state["step"],
                    finished=True,
                )
                continue

            if remote_state["alive"]:
                live_runs.append(active_run)
                continue

            if (
                remote_state["status"] == "starting"
                and active_run.started_at > timezone.now() - timedelta(seconds=30)
            ):
                await self.send_json(
                    {"type": "error", "message": "The COB runner is still starting. Wait a moment, then try again."}
                )
                return

            self.run = await _set_run_state(
                active_run.pk,
                COBRun.Status.INTERRUPTED,
                remote_state["step"],
                finished=True,
            )
            await self._append_system_log(
                "Remote runner is no longer active. The run was marked interrupted and was not restarted."
            )

        if live_runs:
            await self._attach_run(live_runs[0])
            await self.send_json(
                {
                    "type": "error",
                    "message": "A COB run is still active. Reconnected to its saved session.",
                }
            )
            return

        try:
            run = await _create_run(
                self.environment,
                self.scope["user"],
                self.ssh_host,
                steps,
                self.ssh_prompt,
            )
        except ValueError as exc:
            active_runs = await _active_runs(self.environment)
            if active_runs:
                await self._attach_run(active_runs[0])
                await self.send_json(
                    {
                        "type": "error",
                        "message": "A COB run was started in another session. Reconnected to its saved session.",
                    }
                )
                return
            await self.send_json({"type": "error", "message": str(exc)})
            return

        self.run = run
        try:
            sudo_password = _sudo_password(self.environment)
            directory = await self._ssh_call(
                launch_remote_run,
                self.run.pk,
                steps,
                sudo_password,
            )
            self.run.remote_directory = directory
            await database_sync_to_async(self.run.save)(update_fields=["remote_directory", "updated_at"])
        except Exception as exc:
            logger.exception("Could not launch persistent COB run for %s", self.environment)
            self.run = await _set_run_state(self.run.pk, COBRun.Status.FAILED, finished=True)
            await self._append_system_log(f"Could not start the detached runner ({type(exc).__name__}).")
            await self.send_json({"type": "error", "message": "Could not start the persistent COB runner. Check server logs and remote account permissions."})
            return

        self.run = await _set_run_state(self.run.pk, COBRun.Status.RUNNING)
        await self.send_json(
            {
                "type": "sessions",
                "sessions": await _recent_runs(self.environment),
                "selected": str(self.run.pk),
            }
        )
        await self._attach_run(self.run)

    async def _send_remote_control(self, action):
        if not self.run or self.run.status not in _ACTIVE_STATUSES:
            await self.send_json({"type": "error", "message": "There is no active COB run to control."})
            return
        if action == "pause" and self.run.status not in {COBRun.Status.RUNNING, COBRun.Status.WAITING}:
            await self.send_json({"type": "error", "message": "The COB run cannot be paused in its current state."})
            return
        if action == "resume" and self.run.status != COBRun.Status.PAUSED:
            await self.send_json({"type": "error", "message": "The COB run is not paused."})
            return
        try:
            if not self.ssh_client and not await self._reconnect_ssh():
                raise ConnectionError("SSH is unavailable for COB control.")
            try:
                await self._ssh_call(write_remote_control, self.run.pk, action)
            except Exception:
                logger.exception("COB control channel failed; reconnecting before retry")
                if not await self._reconnect_ssh():
                    raise
                await self._ssh_call(write_remote_control, self.run.pk, action)
            await self._append_system_log(f"Operator requested: {action}.")
        except Exception:
            logger.exception("Could not send COB control action for run %s", self.run.pk)
            await self.send_json({"type": "error", "message": "The control action could not be sent to the remote runner."})

    async def _reconnect_ssh(self):
        async with self.ssh_lock:
            old_client = self.ssh_client
            self.ssh_client = None
            if old_client:
                try:
                    await asyncio.to_thread(old_client.close)
                except Exception:
                    logger.exception("Could not close the previous COB SSH connection")

            port = self.configuration["conn"].get("port") or views._cob_port(self.environment)
            try:
                client, host, username = await asyncio.to_thread(
                    _open_ssh_client,
                    self.environment,
                    port,
                )
                prompt = await asyncio.to_thread(_fetch_prompt, client)
                banner = await asyncio.to_thread(_fetch_banner, client)
            except Exception as exc:
                logger.exception("Could not reconnect to COB SSH for environment %s", self.environment)
                await self.send_json(
                    {
                        "type": "connection",
                        "ok": False,
                        "message": _connection_error(exc, self.environment),
                        "host": self.ssh_host,
                        "user": self.ssh_user,
                    }
                )
                return False

            self.ssh_client, self.ssh_host, self.ssh_user = client, host, username
            self.ssh_prompt = prompt
            self.ssh_banner = banner
        await self.send_json(
            {
                "type": "connection",
                "ok": True,
                "message": "SSH reconnected",
                "host": host,
                "user": username,
                "prompt": self.ssh_prompt,
                "banner": self.ssh_banner,
            }
        )
        return True

    async def _monitor_run(self, run_id):
        quiet_since = None
        retry_delay = 1
        try:
            while True:
                run = await _get_run(run_id, self.environment)
                if not run:
                    return
                try:
                    remote_snapshot = await self._ssh_call(
                        read_remote_snapshot,
                        run.pk,
                        run.last_output_offset,
                        run.last_event_offset,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("Persistent COB run monitor SSH poll failed for run %s", run_id)
                    await self._reconnect_ssh()
                    await asyncio.sleep(retry_delay)
                    retry_delay = min(retry_delay * 2, 30)
                    continue

                retry_delay = 1
                output = remote_snapshot["output"]
                if output:
                    text = output.decode("utf-8", errors="replace")
                    new_offset = await _append_remote_output(
                        run.pk,
                        run.last_output_offset,
                        text,
                        len(output),
                    )
                    if new_offset is not None:
                        await self.send_json(
                            {
                                "type": "log",
                                "ts": timezone.now().isoformat(),
                                "stream": "stdout",
                                "line": text,
                                "run_id": str(run.pk),
                            }
                        )
                    quiet_since = None

                run = await _get_run(run_id, self.environment)
                event_data = remote_snapshot["events"]
                if event_data:
                    complete_length = event_data.rfind(b"\n") + 1
                    complete_events = event_data[:complete_length]
                    event_text = complete_events.decode("utf-8", errors="replace")
                    events = (
                        await _append_remote_events(
                            run.pk,
                            run.last_event_offset,
                            event_text,
                            len(complete_events),
                        )
                        if complete_events
                        else None
                    )
                    if events:
                        for event in events:
                            await self._send_step_event(event)

                remote_state = remote_snapshot["state"]
                await self._apply_remote_state(remote_state)
                if (
                    not remote_state["alive"]
                    and self.run.status == COBRun.Status.INTERRUPTED
                ):
                    return
                if remote_state["status"] in {"done", "failed", "aborted"} and not remote_state["alive"]:
                    if quiet_since is None:
                        quiet_since = asyncio.get_running_loop().time()
                    elif asyncio.get_running_loop().time() - quiet_since >= _POST_RUN_QUIET_SECONDS:
                        return
                await asyncio.sleep(_POLL_INTERVAL_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Persistent COB run monitor failed for run %s", run_id)

    async def _sync_remote_files(self, run_id, send_live):
        while self.ssh_client:
            run = await _get_run(run_id, self.environment)
            output = await self._ssh_call(
                read_remote_file,
                run.pk,
                "output.log",
                run.last_output_offset,
            )
            if not output:
                break
            text = output.decode("utf-8", errors="replace")
            offset = await _append_remote_output(run.pk, run.last_output_offset, text, len(output))
            if offset is None:
                continue
            if send_live:
                await self.send_json(
                    {
                        "type": "log",
                        "ts": timezone.now().isoformat(),
                        "stream": "stdout",
                        "line": text,
                        "run_id": str(run.pk),
                    }
                )

        while self.ssh_client:
            run = await _get_run(run_id, self.environment)
            event_data = await self._ssh_call(
                read_remote_file,
                run.pk,
                "events.log",
                run.last_event_offset,
            )
            if not event_data:
                break
            complete_length = event_data.rfind(b"\n") + 1
            if not complete_length:
                break
            event_text = event_data[:complete_length].decode("utf-8", errors="replace")
            events = await _append_remote_events(
                run.pk,
                run.last_event_offset,
                event_text,
                complete_length,
            )
            if events and send_live:
                for event in events:
                    await self._send_step_event(event)

    async def _send_step_event(self, event):
        if event["status"] in {"running", "success", "failed", "skipped"}:
            await self.send_json(
                {
                    "type": "step",
                    "id": f"step-{event['index']}",
                    "status": event["status"],
                    "message": event["message"],
                }
            )

    async def _apply_remote_state(self, remote_state):
        if self.run.status == COBRun.Status.INTERRUPTED:
            return
        status_mapping = {
            "starting": COBRun.Status.STARTING,
            "running": COBRun.Status.RUNNING,
            "paused": COBRun.Status.PAUSED,
            "waiting_manual": COBRun.Status.WAITING,
            "waiting_failed": COBRun.Status.WAITING,
            "done": COBRun.Status.DONE,
            "failed": COBRun.Status.FAILED,
            "aborted": COBRun.Status.ABORTED,
        }
        status = status_mapping.get(remote_state["status"])
        if status in _ACTIVE_STATUSES and not remote_state["alive"]:
            starting_grace = (
                status == COBRun.Status.STARTING
                and self.run.started_at > timezone.now() - timedelta(seconds=30)
            )
            if not starting_grace:
                status = COBRun.Status.INTERRUPTED
        if status is None:
            return
        finished = status in {
            COBRun.Status.DONE,
            COBRun.Status.FAILED,
            COBRun.Status.ABORTED,
            COBRun.Status.INTERRUPTED,
        }
        self.run = await _set_run_state(
            self.run.pk,
            status,
            remote_state["step"],
            finished=finished,
        )
        await self.send_json(
            {
                "type": "run",
                "status": status,
                "current_step": remote_state["step"],
            }
        )
