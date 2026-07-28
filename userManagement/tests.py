import os
from unittest import mock

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .admin import UserCreationForm
from .modelsComponents.Audit import TRUSTED_DEVICE_COOKIE_NAME, TrustedDevice, _trusted_device_expiry_hours


@override_settings(ALLOWED_HOSTS=['testserver', 'example.com'])
class SigninSecurityTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='security-user',
            email='security-user@example.com',
            first_name='Security',
            last_name='User',
            password='correct-horse-battery-staple',
        )


class AdminUserCreationEmailTests(TestCase):
    def test_admin_create_user_sends_credentials_email(self):
        form = UserCreationForm(data={
            'username': 'new-admin-user',
            'email': 'new-admin-user@example.com',
            'first_name': 'New',
            'last_name': 'User',
            'phone': '+265991234567',
            'password1': 'StrongPass123!',
            'password2': 'StrongPass123!',
        })

        self.assertTrue(form.is_valid(), form.errors)
        user = form.save()

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, [user.email])
        self.assertIn('Your VFM Suite account has been created', email.subject)
        self.assertIn(user.username, email.body)
        self.assertIn('StrongPass123!', email.body)


class TrustedDeviceExpiryTests(TestCase):
    def test_trusted_device_expiry_helper_reads_environment_override(self):
        with mock.patch.dict(os.environ, {'TRUSTED_DEVICE_EXPIRY_HOURS': '8'}, clear=False):
            with override_settings(TRUSTED_DEVICE_EXPIRY_HOURS=None):
                self.assertEqual(_trusted_device_expiry_hours(), 8)


class SigninSecurityTests2(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='security-user-two',
            email='security-user-two@example.com',
            first_name='Security',
            last_name='User',
            password='correct-horse-battery-staple',
        )

    def test_signin_rejects_external_next_url(self):
        response = self.client.post(reverse('signin'), {
            'username': 'security-user',
            'password': 'correct-horse-battery-staple',
            'next': 'https://attacker.example/phish',
        })

        self.assertRedirects(response, reverse('vfmSuite_home'), fetch_redirect_response=False)

    def test_signin_allows_local_next_url(self):
        response = self.client.post(reverse('signin'), {
            'username': 'security-user',
            'password': 'correct-horse-battery-staple',
            'next': '/vfmBatchProcessing/',
        })

        self.assertRedirects(response, '/vfmBatchProcessing/', fetch_redirect_response=False)

    def test_signout_requires_post(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('signout'))

        self.assertEqual(response.status_code, 405)

    def test_signout_accepts_post(self):
        self.client.force_login(self.user)

        response = self.client.post(reverse('signout'))

        self.assertRedirects(response, reverse('signin'), fetch_redirect_response=False)

    def test_signout_does_not_revoke_trusted_device(self):
        raw_token = TrustedDevice.generate_token()
        trusted_device = TrustedDevice.objects.create(
            user=self.user,
            token_hash=TrustedDevice.hash_token(raw_token),
            expires_at=timezone.now() + timezone.timedelta(hours=1),
            is_revoked=False,
        )
        self.client.cookies[TRUSTED_DEVICE_COOKIE_NAME] = raw_token
        self.client.force_login(self.user)

        response = self.client.post(reverse('signout'))

        self.assertRedirects(response, reverse('signin'), fetch_redirect_response=False)
        trusted_device.refresh_from_db()
        self.assertFalse(trusted_device.is_revoked)
