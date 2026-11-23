import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import COBAutomationSettings


class ServerConnectionConfigurationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="cob-connection-user",
            email="cob-connection@example.com",
            first_name="COB",
            last_name="Operator",
            password="testpass123",
            is_staff=True,
        )
        self.client.force_login(self.user)

    def configuration_data(self, environment="live", port=22):
        return {
            "conn": {"env": environment, "port": port},
            "thr": {
                "min_root_gb": 1.5,
                "min_t24_gb": 65,
                "batch_warn_h": 3,
                "total_warn_h": 6,
                "backup_multiplier": 3,
            },
            "aws": {
                "region": "eu-west-1",
                "instance_id": "i-real-instance",
                "online_type": "m4.4xlarge",
                "cob_type": "c4.8xlarge",
                "auto_change": True,
            },
            "misc": {
                "notify_email": "ops@example.test",
                "slack_webhook": "",
                "pause_on_fail": True,
                "require_confirm_start": True,
                "is_eom": False,
                "kill_filechecker": True,
            },
            "steps": [
                {
                    "on": True,
                    "phase": "pre",
                    "name": "Operator-defined step",
                    "command": "operator-command",
                    "expect": "complete",
                    "onfail": "stop",
                    "timeout": 60,
                    "manual": False,
                }
            ],
        }

    def test_configuration_page_loads_saved_connection(self):
        config = self.configuration_data(port=2222)
        COBAutomationSettings.objects.create(
            environment=COBAutomationSettings.Environment.LIVE,
            configuration=config,
        )

        response = self.client.get(reverse("vfmDigitalSystem:cob_automation_config"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Server connection")
        self.assertContains(response, "Not monitored")
        self.assertNotContains(response, "/ws/cob/status/")
        self.assertContains(response, "SSH port")
        self.assertNotContains(response, "Host</label>")
        self.assertEqual(response.context["config"], config)
        self.assertContains(response, "Operator-defined step")

    @patch.dict("os.environ", {"T24_COB_HOST": "cob-env.example.test"})
    def test_configuration_page_has_no_sample_configuration(self):
        response = self.client.get(reverse("vfmDigitalSystem:cob_automation_config"))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(COBAutomationSettings.objects.exists())
        self.assertEqual(response.context["config"]["conn"]["env"], "live")
        self.assertEqual(response.context["config"]["steps"], [])
        self.assertIsNone(response.context["config"]["thr"]["min_root_gb"])
        self.assertEqual(response.context["config"]["aws"]["region"], "")

    def test_save_configuration_persists_every_page_section(self):
        payload = self.configuration_data(environment="training", port=2222)

        response = self.client.post(
            reverse("vfmDigitalSystem:cob_automation_save_config"),
            data=json.dumps(payload),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        settings_record = COBAutomationSettings.objects.get(environment="training")
        self.assertEqual(settings_record.configuration, payload)
        self.assertEqual(response.json()["configuration"], payload)

        page = self.client.get(reverse("vfmDigitalSystem:cob_automation_config"))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(
            page.context["configuration_profiles"]["training"],
            payload,
        )

    def test_invalid_port_is_rejected(self):
        payload = self.configuration_data(port=70000)
        response = self.client.post(
            reverse("vfmDigitalSystem:cob_automation_save_config"),
            data=json.dumps(payload),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["ok"])
        self.assertFalse(COBAutomationSettings.objects.exists())

    @patch.dict(
        "os.environ",
        {
            "T24_COB_HOST": "live.example.test",
            "T24_COB_USER": "cob-user",
            "T24_COB_SSH_KEY_PATH": "",
            "T24_COB_SSH_PASSWORD": "",
        },
    )
    @patch("paramiko.SSHClient")
    def test_test_connection_uses_unsaved_port(self, ssh_client_class):
        response = self.client.post(
            reverse("vfmDigitalSystem:cob_automation_test_connection"),
            data=json.dumps({"env": "live", "port": 2200}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        ssh_client_class.return_value.connect.assert_called_once_with(
            hostname="live.example.test",
            port=2200,
            username="cob-user",
            timeout=10,
            allow_agent=True,
            look_for_keys=True,
        )

    def test_test_connection_rejects_invalid_port(self):
        response = self.client.post(
            reverse("vfmDigitalSystem:cob_automation_test_connection"),
            data=json.dumps({"env": "live", "port": 70000}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("SSH port", response.json()["message"])

    @patch.dict("os.environ", {"T24_COB_HOST": "", "T24_COB_LIVE_HOST": ""})
    def test_test_connection_requires_host_environment_setting(self):
        response = self.client.post(
            reverse("vfmDigitalSystem:cob_automation_test_connection"),
            data=json.dumps({"env": "live"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["ok"])
        self.assertIn("T24_COB_HOST", response.json()["message"])

    @patch.dict(
        "os.environ",
        {
            "T24_COB_HOST": "live.example.test",
            "T24_COB_USER": "cob-user",
            "T24_COB_SSH_KEY_PATH": "C:/keys/cob-key",
            "T24_COB_SSH_PASSWORD": "test-password",
            "T24_COB_LIVE_KNOWN_HOSTS_FILE": "",
            "T24_COB_KNOWN_HOSTS_FILE": "",
        },
    )
    @patch("paramiko.SSHClient")
    def test_test_connection_uses_password_without_trying_key_or_agent(self, ssh_client_class):
        COBAutomationSettings.objects.create(
            environment=COBAutomationSettings.Environment.LIVE,
            configuration=self.configuration_data(port=2222),
        )
        client = ssh_client_class.return_value

        response = self.client.post(
            reverse("vfmDigitalSystem:cob_automation_test_connection"),
            data=json.dumps({"env": "live"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        client.load_system_host_keys.assert_called_once_with()
        client.set_missing_host_key_policy.assert_called_once()
        client.connect.assert_called_once_with(
            hostname="live.example.test",
            port=2222,
            username="cob-user",
            timeout=10,
            allow_agent=False,
            look_for_keys=False,
            password="test-password",
        )
        client.close.assert_called_once()

    @patch.dict(
        "os.environ",
        {
            "T24_COB_HOST": "live.example.test",
            "T24_COB_USER": "cob-user",
            "T24_COB_SSH_KEY_PATH": "",
            "T24_COB_SSH_PASSWORD": "",
        },
    )
    @patch("paramiko.SSHClient")
    def test_test_connection_reports_authentication_failure(self, ssh_client_class):
        import paramiko

        COBAutomationSettings.objects.create(
            environment=COBAutomationSettings.Environment.LIVE,
            configuration=self.configuration_data(),
        )
        ssh_client_class.return_value.connect.side_effect = paramiko.AuthenticationException()

        response = self.client.post(
            reverse("vfmDigitalSystem:cob_automation_test_connection"),
            data=json.dumps({"env": "live"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("rejected public-key authentication", response.json()["message"])

    @patch.dict(
        "os.environ",
        {
            "T24_COB_HOST": "live.example.test",
            "T24_COB_USER": "cob-user",
            "T24_COB_SSH_KEY_PATH": "",
            "T24_COB_SSH_PASSWORD": "",
        },
    )
    @patch("paramiko.SSHClient")
    def test_test_connection_reports_unavailable_key_file(self, ssh_client_class):
        COBAutomationSettings.objects.create(
            environment=COBAutomationSettings.Environment.LIVE,
            configuration=self.configuration_data(),
        )
        ssh_client_class.return_value.connect.side_effect = FileNotFoundError()

        response = self.client.post(
            reverse("vfmDigitalSystem:cob_automation_test_connection"),
            data=json.dumps({"env": "live"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("file is missing", response.json()["message"])

    @patch.dict(
        "os.environ",
        {
            "T24_COB_HOST": "live.example.test",
            "T24_COB_USER": "cob-user",
            "T24_COB_SSH_KEY_PATH": "",
            "T24_COB_SSH_PASSWORD": "",
        },
    )
    @patch("paramiko.SSHClient")
    def test_test_connection_reports_unreachable_host(self, ssh_client_class):
        COBAutomationSettings.objects.create(
            environment=COBAutomationSettings.Environment.LIVE,
            configuration=self.configuration_data(),
        )
        ssh_client_class.return_value.connect.side_effect = ConnectionRefusedError()

        response = self.client.post(
            reverse("vfmDigitalSystem:cob_automation_test_connection"),
            data=json.dumps({"env": "live"}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("refused the SSH connection", response.json()["message"])
