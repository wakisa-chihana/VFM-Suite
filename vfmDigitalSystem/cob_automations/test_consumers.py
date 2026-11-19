import os
from unittest.mock import patch

from asgiref.sync import async_to_sync
from channels.testing import WebsocketCommunicator
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase

from .consumers import COBRunConsumer, _open_ssh_client
from .models import COBAutomationSettings


class FakeChannel:
    def __init__(self):
        self.output = [b"COB step complete\n"]
        self.command = None

    def settimeout(self, timeout):
        pass

    def exec_command(self, command):
        self.command = command

    def recv_ready(self):
        return bool(self.output)

    def recv(self, size):
        return self.output.pop(0)

    def recv_stderr_ready(self):
        return False

    def recv_stderr(self, size):
        return b""

    def exit_status_ready(self):
        return not self.output

    def recv_exit_status(self):
        return 0

    def close(self):
        pass


class FakeTransport:
    def __init__(self, channel):
        self.channel = channel

    def is_active(self):
        return True

    def open_session(self, timeout):
        return self.channel


class FakeSSHClient:
    def __init__(self, channel):
        self.transport = FakeTransport(channel)

    def get_transport(self):
        return self.transport

    def exec_command(self, command, get_pty=False, timeout=None):
        stream_channel = FakeCommandChannel()
        return (
            FakeCommandStream(stream_channel),
            FakeCommandStream(stream_channel),
            FakeCommandStream(stream_channel),
        )

    def close(self):
        pass


class FakeCommandChannel:
    def settimeout(self, timeout):
        pass

    def close(self):
        pass


class FakeCommandStream:
    def __init__(self, channel):
        self.channel = channel

    def read(self):
        return b""

    def close(self):
        pass


class COBRunConsumerTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="cob-run-operator",
            email="cob-run-operator@example.test",
            first_name="COB",
            last_name="Operator",
            password="test-password",
            is_staff=True,
        )
        self.channel = FakeChannel()
        self.ssh_client = FakeSSHClient(self.channel)
        self.configuration = {
            "conn": {"env": "live", "port": 22},
            "steps": [
                {
                    "on": True,
                    "phase": "pre",
                    "name": "Check COB",
                    "command": "echo COB step complete",
                    "expect": "COB step complete",
                    "timeout": 10,
                    "manual": False,
                    "onfail": "stop",
                },
                {
                    "on": False,
                    "phase": "post",
                    "name": "Disabled step",
                    "command": "must not run",
                    "expect": "",
                    "timeout": 10,
                    "manual": False,
                    "onfail": "stop",
                },
            ],
        }
        COBAutomationSettings.objects.create(
            environment=COBAutomationSettings.Environment.LIVE,
            configuration=self.configuration,
        )

    def test_start_executes_saved_enabled_steps_and_streams_real_output(self):
        async_to_sync(self._run_saved_steps)

    @patch.dict(
        os.environ,
        {
            "T24_COB_HOST": "live.example.test",
            "T24_COB_USER": "cob-user",
            "T24_COB_SSH_KEY_PATH": "C:/unused/key",
            "T24_COB_SSH_PASSWORD": "test-password",
            "T24_COB_LIVE_KNOWN_HOSTS_FILE": "",
            "T24_COB_KNOWN_HOSTS_FILE": "",
        },
    )
    @patch("paramiko.SSHClient")
    def test_ssh_connection_uses_password_instead_of_configured_key(self, client_class):
        client = client_class.return_value

        _open_ssh_client("live", 2222)

        client.load_system_host_keys.assert_called_once_with()
        client.set_missing_host_key_policy.assert_called_once()
        client.connect.assert_called_once_with(
            hostname="live.example.test",
            port=2222,
            username="cob-user",
            timeout=10,
            banner_timeout=10,
            auth_timeout=10,
            password="test-password",
            allow_agent=False,
            look_for_keys=False,
        )

    async def _run_saved_steps(self):
        communicator = WebsocketCommunicator(
            COBRunConsumer.as_asgi(),
            "/ws/cob/run/live/",
        )
        communicator.scope["user"] = self.user
        communicator.scope["url_route"] = {"kwargs": {"environment": "live"}}

        with patch(
            "vfmDigitalSystem.cob_automations.consumers._open_ssh_client",
            return_value=(self.ssh_client, "cob.example.test", "cob-user"),
        ):
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            self.assertTrue((await communicator.receive_json_from())["ok"])
            initial = await communicator.receive_json_from()
            self.assertEqual(initial["type"], "snapshot")
            self.assertEqual(len(initial["steps"]), 2)

            await communicator.send_json_to({"action": "start"})
            events = []
            while True:
                event = await communicator.receive_json_from(timeout=3)
                events.append(event)
                if event.get("type") == "run" and event.get("status") == "done":
                    break

            self.assertEqual(self.channel.command, "echo COB step complete")
            self.assertTrue(
                any(
                    event.get("type") == "log"
                    and event.get("line") == "COB step complete\n"
                    for event in events
                )
            )
            result = next(
                event
                for event in events
                if event.get("type") == "step" and event.get("status") == "success"
            )
            self.assertEqual(result["id"], "step-0")
            await communicator.disconnect()

    def test_start_rejects_configuration_without_enabled_steps(self):
        self.configuration["steps"][0]["on"] = False
        COBAutomationSettings.objects.filter(environment="live").update(
            configuration=self.configuration
        )
        async_to_sync(self._start_without_enabled_steps)

    async def _start_without_enabled_steps(self):
        communicator = WebsocketCommunicator(
            COBRunConsumer.as_asgi(),
            "/ws/cob/run/live/",
        )
        communicator.scope["user"] = self.user
        communicator.scope["url_route"] = {"kwargs": {"environment": "live"}}

        with patch(
            "vfmDigitalSystem.cob_automations.consumers._open_ssh_client",
            return_value=(self.ssh_client, "cob.example.test", "cob-user"),
        ):
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            await communicator.receive_json_from()
            await communicator.receive_json_from()
            await communicator.send_json_to({"action": "start"})
            error = await communicator.receive_json_from()
            self.assertEqual(error["type"], "error")
            self.assertIn("No enabled COB steps", error["message"])
            self.assertIsNone(self.channel.command)
            await communicator.disconnect()
