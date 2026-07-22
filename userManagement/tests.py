from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .modelsComponents.Audit import TRUSTED_DEVICE_COOKIE_NAME, TrustedDevice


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
