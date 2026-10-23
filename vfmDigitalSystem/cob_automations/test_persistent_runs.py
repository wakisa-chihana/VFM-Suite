import asyncio
import base64
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.db import ProgrammingError
from django.test import TransactionTestCase
from django.utils import timezone

from .models import (
    COBAutomationSettings,
    COBRun,
    COBRunArchive,
    COBRunLog,
    COBRunLogArchive,
)
from .persistent_consumer import (
    COBRunConsumer,
    _all_history_page,
    _append_remote_output,
    _log_page,
    _open_pty_channel,
    _recent_runs,
    _sudo_password,
)
from .persistent_runner import (
    build_runner_script,
    _interactive_shell_worker,
    launch_remote_run,
    read_remote_snapshot,
    write_remote_control,
)


class PersistentCOBRunTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="persistent-cob-operator",
            email="persistent-cob-operator@example.test",
            first_name="COB",
            last_name="Operator",
            password="test-only-password",
            is_staff=True,
        )
        self.configuration = {
            "conn": {"env": "live", "port": 22},
            "steps": [
                {
                    "on": True,
                    "phase": "pre",
                    "name": "Persistent health check",
                    "command": "echo 'COB step complete'",
                    "expect": "COB step complete",
                    "timeout": 30,
                    "manual": False,
                    "onfail": "stop",
                }
            ],
        }
        COBAutomationSettings.objects.create(
            environment=COBAutomationSettings.Environment.LIVE,
            configuration=self.configuration,
        )

    def test_runner_script_keeps_commands_and_sudo_secret_out_of_script(self):
        run_id = uuid4()
        steps = [
            {
                "on": True,
                "manual": False,
                "name": "Health check",
                "command": "sudo -u t24 id",
                "expected": "uid=",
                "onfail": "stop",
                "timeout": 30,
            },
            {
                "on": True,
                "manual": True,
                "name": "Manual confirmation",
                "command": "",
                "expected": "",
                "onfail": "stop",
                "timeout": 30,
            },
        ]

        script = build_runner_script(
            run_id,
            steps,
            "/dev/shm/vfm-cob-run/password",
        )

        self.assertNotIn("nohup", script)
        self.assertIn("command sudo -A", script)
        self.assertIn("sudo-askpass.sh", script)
        self.assertIn("chmod 700 \"$SUDO_ASKPASS\"", script)
        self.assertNotIn("cat /dev/tty", script)
        self.assertNotIn("sudo -S", script)
        self.assertIn("command -v script", _interactive_shell_worker())
        self.assertIn("/dev/shm/vfm-cob-run/password", script)
        self.assertIn("sudo -u t24 id", script)
        self.assertIn("write_state waiting_failed", script)
        self.assertIn('setsid bash -c "$COMMAND" >> "$OUT" 2>&1 &', script)
        self.assertIn("signal_command STOP", script)
        self.assertIn("signal_command CONT", script)
        self.assertIn("signal_command TERM", script)
        self.assertIn('SUDO_CHILD_PID_FILE="$RUN_DIR/sudo-child.pid"', script)
        self.assertIn("sudo failed. Configure T24_COB_SUDO_PASSWORD", script)
        self.assertIn("export TERM=xterm", script)
        self.assertIn("Interactive JSH/T24 requires the script utility", _interactive_shell_worker())
        self.assertIn("pause_waiting waiting_manual", script)
        self.assertIn("pause_waiting waiting_failed", script)
        self.assertNotIn("not-a-real-password", script)
        self.assertNotIn("python", script.lower())
        self.assertIn('cat > "$RUN_DIR/shell-worker.sh"', script)

    def test_open_pty_channel_clamps_terminal_dimensions(self):
        client = MagicMock()

        _open_pty_channel(client, 500, 0)

        client.invoke_shell.assert_called_once_with(
            term="xterm-256color",
            width=300,
            height=1,
        )

    def test_interactive_jsh_step_keeps_following_commands_in_same_pty(self):
        steps = [
            {
                "on": True,
                "manual": False,
                "name": "Enter JBASE",
                "command": "sudo -u reporting -i",
                "expected": "",
                "timeout": 60,
                "onfail": "stop",
            },
            {
                "on": True,
                "manual": False,
                "name": "Run JBASE command",
                "command": "LIST-USER",
                "expected": "",
                "timeout": 60,
                "onfail": "stop",
            },
        ]

        script = build_runner_script(uuid4(), steps)

        self.assertIn("SHELL_ACTIVE=1", script)
        self.assertIn("request_shell_step || RESULT=1", script)
        self.assertIn("SHELL_ACTIVE", script)
        self.assertIn("sudo[[:space:]]+-u", script)
        self.assertIn('WORKER_STATE=$(ps -o stat=', script)
        self.assertIn("discard_shell_worker", script)
        self.assertIn("grep -aE -- '-->[[:space:]]*$'", _interactive_shell_worker())
        self.assertIn("AWAITING APPLICATION|SELECT APPLICATION", _interactive_shell_worker())
        self.assertIn("ENCODED_EXPECTED", script)
        self.assertIn("prompt|expected|screen", script)
        self.assertIn("No such file or directory", _interactive_shell_worker())
        self.assertIn("printf '%s\\r' \"$COMMAND_TEXT\" >&9", _interactive_shell_worker())
        self.assertIn("script -q -f -c 'bash --noprofile --norc -i'", _interactive_shell_worker())
        self.assertLess(
            script.index('COMMAND=\'sudo -u reporting -i\''),
            script.index('COMMAND=LIST-USER'),
        )
        self.assertEqual(script.count("request_shell_step || RESULT=1"), 2)

    def test_sudo_password_setting_overrides_ssh_password(self):
        with patch(
            "vfmDigitalSystem.cob_automations.persistent_consumer.views._cob_setting",
            side_effect=lambda name, environment: {
                "SUDO_PASSWORD": "sudo-secret",
                "SSH_PASSWORD": "ssh-secret",
            }[name],
        ):
            self.assertEqual(_sudo_password("live"), "sudo-secret")

    def test_sudo_password_falls_back_to_ssh_password(self):
        with patch(
            "vfmDigitalSystem.cob_automations.persistent_consumer.views._cob_setting",
            side_effect=lambda name, environment: (
                "ssh-secret" if name == "SSH_PASSWORD" else ""
            ),
        ):
            self.assertEqual(_sudo_password("live"), "ssh-secret")

    def test_remote_snapshot_decodes_logs_and_state_from_a_single_poll(self):
        run_id = uuid4()
        encoded_output = b"COB output"
        encoded_events = b"event line\n"
        response = (
            base64.b64encode(encoded_output)
            + b"\n"
            + base64.b64encode(encoded_events)
            + b"\nrunning|2|0\nyes\n"
        )

        with patch(
            "vfmDigitalSystem.cob_automations.persistent_runner._exec",
            return_value=response,
        ) as execute:
            snapshot = read_remote_snapshot(FakeSSHClient(), run_id, 10, 20)

        self.assertEqual(snapshot["output"], encoded_output)
        self.assertEqual(snapshot["events"], encoded_events)
        self.assertEqual(
            snapshot["state"],
            {"status": "running", "step": 2, "code": 0, "alive": True},
        )
        self.assertEqual(execute.call_count, 1)

    def test_runner_launch_is_detached_and_remote_control_is_persisted(self):
        run_id = uuid4()
        client = MagicMock()
        sftp = MagicMock()
        script_file = MagicMock()
        script_file.__enter__.return_value = script_file
        sftp.file.return_value = script_file
        client.open_sftp.return_value = sftp

        with patch(
            "vfmDigitalSystem.cob_automations.persistent_runner._exec",
            side_effect=[b"/home/cob-user", b"", b"STARTED:1234\n"],
        ) as execute:
            directory = launch_remote_run(client, run_id, [])

        self.assertEqual(directory, f"/home/cob-user/.vfm-cob/runs/{run_id.hex}")
        launch_command = execute.call_args.args[1]
        self.assertIn("nohup setsid bash", launch_command)
        self.assertIn("</dev/null", launch_command)
        self.assertIn("launcher.log", launch_command)
        self.assertIn("& printf 'STARTED:%s", launch_command)

        with patch(
            "vfmDigitalSystem.cob_automations.persistent_runner._exec",
        ) as execute_control:
            write_remote_control(client, run_id, "abort")

        control_command = execute_control.call_args.args[1]
        self.assertIn("control.tmp", control_command)
        self.assertIn('mv "$dir/control.tmp" "$dir/control"', control_command)
        self.assertIn(run_id.hex, control_command)

    def test_run_starts_as_a_detached_persisted_session(self):
        async_to_sync(self._run_starts_and_disconnects)

    def test_stale_active_run_is_reconciled_before_starting_a_new_run(self):
        stale_run = COBRun.objects.create(
            environment="live",
            operator=self.user,
            operator_name=self.user.get_username(),
            host="cob.example.test",
            remote_directory=".vfm-cob/runs/stale-run",
            status=COBRun.Status.RUNNING,
            steps=[],
        )
        async_to_sync(self._reconcile_and_restart)(stale_run)

    def test_completed_runner_with_background_process_does_not_remain_active(self):
        completed_runner = COBRun.objects.create(
            environment="live",
            operator=self.user,
            operator_name=self.user.get_username(),
            host="cob.example.test",
            remote_directory=".vfm-cob/runs/completed-run",
            status=COBRun.Status.RUNNING,
            steps=[],
        )
        async_to_sync(self._start_after_completion)(completed_runner)

    async def _start_after_completion(self, completed_runner):
        communicator = self._communicator()
        remote_states = [
            {"status": "done", "step": -1, "code": 0, "alive": True},
            {"status": "running", "step": 0, "code": 0, "alive": True},
        ]
        with (
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._open_ssh_client",
                return_value=(FakeSSHClient(), "cob.example.test", "cob-user"),
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer.views._cob_setting",
                return_value="",
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer.launch_remote_run",
                return_value="/home/cob-user/.vfm-cob/runs/new-run",
            ) as launch,
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer.read_remote_state",
                side_effect=remote_states,
            ),
            patch.object(COBRunConsumer, "_sync_remote_files", new=AsyncMock()),
            patch.object(COBRunConsumer, "_monitor_run", new=AsyncMock()),
        ):
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            await communicator.receive_json_from()  # connection
            await communicator.receive_json_from()  # sessions
            await communicator.receive_json_from()  # run status
            snapshot = await communicator.receive_json_from()
            self.assertEqual(snapshot["run"]["status"], COBRun.Status.DONE)

            await communicator.send_json_to({"action": "start"})
            snapshot = None
            for _ in range(4):
                message = await communicator.receive_json_from(timeout=3)
                if message.get("type") == "snapshot" and message.get("run", {}).get("id") != str(completed_runner.pk):
                    snapshot = message
                    break

            self.assertIsNotNone(snapshot)
            self.assertEqual(snapshot["run"]["status"], COBRun.Status.RUNNING)
            self.assertEqual(launch.call_count, 1)
            completed_status = await database_sync_to_async(
                COBRun.objects.values_list("status", flat=True).get
            )(pk=completed_runner.pk)
            self.assertEqual(completed_status, COBRun.Status.DONE)
            await communicator.disconnect()

    async def _reconcile_and_restart(self, stale_run):
        communicator = self._communicator()
        remote_states = [
            {"status": "running", "step": 0, "code": 0, "alive": False},
            {"status": "running", "step": 0, "code": 0, "alive": True},
        ]
        with (
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._open_ssh_client",
                return_value=(FakeSSHClient(), "cob.example.test", "cob-user"),
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer.views._cob_setting",
                return_value="",
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer.launch_remote_run",
                return_value="/home/cob-user/.vfm-cob/runs/new-run",
            ) as launch,
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer.read_remote_state",
                side_effect=remote_states,
            ),
            patch.object(COBRunConsumer, "_sync_remote_files", new=AsyncMock()),
            patch.object(COBRunConsumer, "_monitor_run", new=AsyncMock()),
        ):
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            snapshot = None
            for _ in range(5):
                message = await communicator.receive_json_from(timeout=3)
                if message.get("type") == "snapshot":
                    snapshot = message
                    break

            self.assertIsNotNone(snapshot)
            self.assertEqual(snapshot["run"]["id"], str(stale_run.pk))
            stale_status = await database_sync_to_async(
                COBRun.objects.values_list("status", flat=True).get
            )(pk=stale_run.pk)
            self.assertEqual(stale_status, COBRun.Status.INTERRUPTED)

            await communicator.send_json_to({"action": "start"})
            snapshot = None
            for _ in range(4):
                message = await communicator.receive_json_from(timeout=3)
                if message.get("type") == "snapshot" and message.get("run", {}).get("id") != str(stale_run.pk):
                    snapshot = message
                    break

            self.assertIsNotNone(snapshot)
            self.assertEqual(snapshot["run"]["status"], COBRun.Status.RUNNING)
            self.assertEqual(launch.call_count, 1)
            stale_status = await database_sync_to_async(
                COBRun.objects.values_list("status", flat=True).get
            )(pk=stale_run.pk)
            self.assertEqual(stale_status, COBRun.Status.INTERRUPTED)
            await communicator.disconnect()

    async def _run_starts_and_disconnects(self):
        communicator = self._communicator()
        with (
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._open_ssh_client",
                return_value=(FakeSSHClient(), "cob.example.test", "cob-user"),
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._fetch_prompt",
                return_value="backup(test.mw):~$",
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._fetch_banner",
                return_value="",
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer.views._cob_setting",
                return_value="",
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer.launch_remote_run",
                return_value="/home/cob-user/.vfm-cob/runs/test-run",
            ) as launch,
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer.read_remote_state",
                return_value={"status": "running", "step": 0, "code": 0, "alive": True},
            ),
            patch.object(COBRunConsumer, "_sync_remote_files", new=AsyncMock()),
            patch.object(COBRunConsumer, "_monitor_run", new=AsyncMock()),
        ):
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            await communicator.receive_json_from()  # connection
            await communicator.receive_json_from()  # session list
            initial = await communicator.receive_json_from()
            self.assertEqual(initial["run"]["status"], "idle")

            await communicator.send_json_to({"action": "start"})
            messages = []
            for _ in range(4):
                messages.append(await communicator.receive_json_from(timeout=3))
                if messages[-1].get("type") == "snapshot" and messages[-1].get("run", {}).get("id"):
                    break

            run = COBRun.objects.get(environment="live")
            self.assertEqual(run.status, COBRun.Status.RUNNING)
            self.assertEqual(run.prompt, "backup(test.mw):~$")
            self.assertEqual(launch.call_args.args[2][0]["command"], "echo 'COB step complete'")
            self.assertTrue(any(message.get("type") == "snapshot" for message in messages))
            await communicator.disconnect()

            refreshed = self._communicator()
            connected, _ = await refreshed.connect()
            self.assertTrue(connected)
            await refreshed.receive_json_from()  # connection
            await refreshed.receive_json_from()  # all-history session list
            attached = await refreshed.receive_json_from()
            self.assertEqual(attached["type"], "snapshot")
            self.assertEqual(attached["run"]["id"], str(run.pk))
            self.assertEqual(attached["run"]["status"], COBRun.Status.RUNNING)
            self.assertEqual(launch.call_count, 1)
            await refreshed.disconnect()

    def test_saved_history_is_available_when_remote_ssh_is_unavailable(self):
        run = COBRun.objects.create(
            environment="live",
            operator=self.user,
            operator_name=self.user.get_username(),
            host="cob.example.test",
            remote_directory=".vfm-cob/runs/history-run",
            status=COBRun.Status.INTERRUPTED,
            steps=[],
        )
        COBRunLog.objects.create(
            run=run,
            stream="stdout",
            content="Historical COB output",
        )
        page = async_to_sync(_log_page)(run.pk)
        self.assertEqual(page["logs"][0]["run_id"], str(run.pk))
        async_to_sync(self._read_history_without_ssh)

    def test_remote_output_chunks_are_saved_in_order_for_all_run_steps(self):
        run = COBRun.objects.create(
            environment="live",
            operator=self.user,
            operator_name=self.user.get_username(),
            host="cob.example.test",
            remote_directory=".vfm-cob/runs/ordered-output",
            status=COBRun.Status.RUNNING,
            steps=[],
        )
        first_chunk = "COMMAND: df -h\r\nFilesystem output\r\n\x1b["
        second_chunk = "2JCOMMAND: sudo -u reporting -i\r\njsh reporting ~ -->\r\n"

        first_offset = async_to_sync(_append_remote_output)(
            run.pk,
            0,
            first_chunk,
            len(first_chunk.encode("utf-8")),
        )
        async_to_sync(_append_remote_output)(
            run.pk,
            first_offset,
            second_chunk,
            len(second_chunk.encode("utf-8")),
        )
        page = async_to_sync(_log_page)(run.pk)

        self.assertEqual(
            "".join(log["line"] for log in page["logs"]),
            first_chunk + second_chunk,
        )

    def test_schema_mismatch_reports_migration_instead_of_reconnecting_silently(self):
        async_to_sync(self._read_history_with_schema_mismatch)

    def test_saved_sessions_offer_one_all_history_entry(self):
        sessions = async_to_sync(_recent_runs)("live")

        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["id"], "all")

    def test_all_history_combines_live_and_archived_logs(self):
        live_run = COBRun.objects.create(
            environment="live",
            operator=self.user,
            operator_name=self.user.get_username(),
            host="cob.example.test",
            prompt="backup(test.mw):~$",
            remote_directory=".vfm-cob/runs/live-history",
            status=COBRun.Status.DONE,
            steps=[],
        )
        COBRunLog.objects.create(
            run=live_run,
            stream="stdout",
            content="Recent COB output",
        )
        archived_run = COBRunArchive.objects.create(
            id=uuid4(),
            environment="live",
            operator_name=self.user.get_username(),
            host="cob.example.test",
            prompt="backup(test.mw):~$",
            remote_directory=".vfm-cob/runs/archived-history",
            status=COBRun.Status.DONE,
            steps=[],
            started_at=live_run.started_at - timedelta(days=6),
            finished_at=live_run.started_at - timedelta(days=6),
        )
        COBRunLogArchive.objects.create(
            sequence=0,
            run=archived_run,
            captured_at=live_run.started_at - timedelta(days=6),
            stream="event",
            content="2026-10-15T10:00:00Z\t0\tsuccess\tArchived step",
        )

        page = async_to_sync(_all_history_page)("live")

        self.assertEqual(len(page["logs"]), 2)
        self.assertEqual(page["logs"][0]["line"], "Step 1 success: Archived step")
        self.assertEqual(page["logs"][0]["run_id"], str(archived_run.pk))
        self.assertEqual(page["logs"][0]["prompt"], "backup(test.mw):~$")
        self.assertEqual(page["logs"][1]["line"], "Recent COB output")
        self.assertEqual(page["logs"][1]["prompt"], "backup(test.mw):~$")

    async def _read_history_without_ssh(self):
        communicator = self._communicator()
        with patch(
            "vfmDigitalSystem.cob_automations.persistent_consumer._open_ssh_client",
            side_effect=ConnectionRefusedError("not connected"),
        ):
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            await communicator.receive_json_from()  # connection error
            await communicator.receive_json_from()  # connection status
            await communicator.receive_json_from()  # session list
            snapshot = await communicator.receive_json_from()
            self.assertEqual(snapshot["run"]["status"], COBRun.Status.INTERRUPTED)
            self.assertEqual(snapshot["logs"][0]["line"], "Historical COB output")
            await communicator.disconnect()

    async def _read_history_with_schema_mismatch(self):
        communicator = self._communicator()
        with (
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._open_ssh_client",
                return_value=(FakeSSHClient(), "cob.example.test", "cob-user"),
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._fetch_prompt",
                return_value="",
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._fetch_banner",
                return_value="",
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._active_runs",
                side_effect=ProgrammingError("missing COB prompt column"),
            ),
        ):
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            await communicator.receive_json_from()  # connection
            await communicator.receive_json_from()  # sessions
            fatal = await communicator.receive_json_from()
            self.assertEqual(fatal["type"], "fatal")
            self.assertIn("python manage.py migrate --noinput", fatal["message"])
            closed = await communicator.receive_output()
            self.assertEqual(closed["type"], "websocket.close")
            self.assertEqual(closed["code"], 4500)

    def test_online_terminal_accepts_pty_input_and_resize(self):
        async_to_sync(self._run_pty_actions)()

    def test_attached_run_does_not_open_a_separate_pty(self):
        async_to_sync(self._reject_pty_for_attached_run)()

    async def _reject_pty_for_attached_run(self):
        run = await database_sync_to_async(COBRun.objects.create)(
            environment="live",
            operator=self.user,
            operator_name=self.user.get_username(),
            host="cob.example.test",
            remote_directory=".vfm-cob/runs/attached-run",
            status=COBRun.Status.DONE,
            steps=[],
        )
        communicator = self._communicator()
        client = MagicMock()
        with (
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._open_ssh_client",
                return_value=(client, "cob.example.test", "cob-user"),
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._fetch_prompt",
                return_value="",
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._fetch_banner",
                return_value="",
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._active_runs",
                new=AsyncMock(return_value=[]),
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._latest_run",
                new=AsyncMock(return_value=run),
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer.COBRunConsumer._sync_remote_files",
                new=AsyncMock(),
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer.read_remote_state",
                return_value={
                    "status": "done",
                    "step": -1,
                    "code": 0,
                    "alive": False,
                },
            ),
        ):
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            await communicator.receive_json_from()  # connection
            await communicator.receive_json_from()  # sessions
            snapshot = await communicator.receive_json_from()
            self.assertEqual(snapshot["run"]["id"], str(run.pk))

            await communicator.send_json_to(
                {"action": "pty_open", "cols": 100, "rows": 30}
            )
            unavailable = await communicator.receive_json_from()
            self.assertEqual(unavailable["type"], "pty_unavailable")
            client.invoke_shell.assert_not_called()
            await communicator.disconnect()

    async def _run_pty_actions(self):
        communicator = self._communicator()
        client = MagicMock()
        channel = MagicMock()
        channel.active = True
        channel.closed = False
        channel.recv_ready.return_value = False
        channel.exit_status_ready.return_value = False
        client.invoke_shell.return_value = channel
        with (
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._open_ssh_client",
                return_value=(client, "cob.example.test", "cob-user"),
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._fetch_prompt",
                return_value="",
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._fetch_banner",
                return_value="",
            ),
            patch(
                "vfmDigitalSystem.cob_automations.persistent_consumer._active_runs",
                new=AsyncMock(return_value=[]),
            ),
        ):
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            await communicator.receive_json_from()  # connection
            await communicator.receive_json_from()  # sessions
            await communicator.receive_json_from()  # idle snapshot

            await communicator.send_json_to(
                {"action": "pty_open", "cols": 100, "rows": 30}
            )
            self.assertEqual(
                await communicator.receive_json_from(),
                {"type": "pty_ready"},
            )
            await communicator.send_json_to(
                {"action": "pty_input", "data": "KCM\r"}
            )
            await communicator.send_json_to(
                {"action": "pty_resize", "cols": 120, "rows": 40}
            )
            await asyncio.sleep(0.05)

            channel.sendall.assert_called_once_with(b"KCM\r")
            channel.resize_pty.assert_called_once_with(width=120, height=40)
            await communicator.disconnect()

    def _communicator(self):
        communicator = WebsocketCommunicator(
            COBRunConsumer.as_asgi(),
            "/ws/cob/run/live/",
        )
        communicator.scope["user"] = self.user
        communicator.scope["url_route"] = {"kwargs": {"environment": "live"}}
        return communicator


class FakeSSHClient:
    def close(self):
        pass
