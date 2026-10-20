from unittest.mock import AsyncMock, patch
from uuid import uuid4

from asgiref.sync import async_to_sync
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase

from .models import COBAutomationSettings, COBRun, COBRunLog
from .persistent_consumer import COBRunConsumer
from .persistent_runner import build_runner_script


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
            }
        ]

        script = build_runner_script(
            run_id,
            steps,
            "/dev/shm/vfm-cob-run/password",
        )

        self.assertNotIn("nohup", script)
        self.assertIn("sudo -S -p", script)
        self.assertIn("/dev/shm/vfm-cob-run/password", script)
        self.assertIn("sudo -u t24 id", script)
        self.assertIn("write_state waiting_failed", script)
        self.assertNotIn("not-a-real-password", script)

    def test_run_starts_as_a_detached_persisted_session(self):
        async_to_sync(self._run_starts_and_disconnects)

    async def _run_starts_and_disconnects(self):
        communicator = self._communicator()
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
            self.assertEqual(launch.call_args.args[2][0]["command"], "echo 'COB step complete'")
            self.assertTrue(any(message.get("type") == "snapshot" for message in messages))
            await communicator.disconnect()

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
        async_to_sync(self._read_history_without_ssh)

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
