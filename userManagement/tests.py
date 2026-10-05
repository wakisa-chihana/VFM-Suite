import os
from unittest import mock

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.cache import cache
from django.core import mail
from django.core.management import call_command, CommandError
from django.http import HttpResponse
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .admin import UserAdmin, UserCreationForm
from .mfa import grant_trusted_device, is_device_trusted, issue_mfa_token
from .modelsComponents.Audit import LoginAttempt, TRUSTED_DEVICE_COOKIE_NAME, TrustedDevice, _trusted_device_expiry_hours
from .models import ActiveUserSession, TemporaryPassword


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


@override_settings(ALLOWED_HOSTS=['testserver'])
class ReconnaissanceProbeBlockTests(TestCase):
    def test_common_probe_paths_are_blocked(self):
        for path in (
            '/.env',
            '/ecp/Current/exporttool/microsoft.exchange.ediscovery.exporttool.application',
            '/sellers.json',
            '/.well-known/security.txt',
        ):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 403, path)


class ClientIPResolutionTests(TestCase):
    def test_forwarded_client_ip_is_canonicalized_and_invalid_value_falls_back(self):
        from vfmSuite.client_ip import get_client_ip

        request = RequestFactory().get(
            '/',
            HTTP_X_FORWARDED_FOR='2001:0db8::1, 10.0.0.1',
            REMOTE_ADDR='127.0.0.1',
        )
        self.assertEqual(get_client_ip(request), '2001:db8::1')

        request = RequestFactory().get(
            '/',
            HTTP_X_FORWARDED_FOR='not-an-ip',
            REMOTE_ADDR='127.0.0.1',
        )
        self.assertEqual(get_client_ip(request), '127.0.0.1')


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
        user = form.save(commit=False)
        request = RequestFactory().post('/admin.vfmsuite/userManagement/user/add/')
        UserAdmin(get_user_model(), admin.site).save_model(
            request,
            user,
            form,
            change=False,
        )

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, [user.email])
        self.assertIn('Your VFM Suite account has been created', email.subject)
        self.assertIn(user.username, email.body)
        self.assertIn('StrongPass123!', email.body)

    def test_create_superuser_sets_password_change_flag_and_sends_email(self):
        user = get_user_model().objects.create_superuser(
            username='new-superuser',
            email='new-superuser@example.com',
            first_name='New',
            last_name='Superuser',
            password='StrongPass123!',
        )

        self.assertTrue(user.must_change_password)
        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]
        self.assertEqual(email.to, [user.email])
        self.assertIn('Your VFM Suite account has been created', email.subject)
        self.assertIn(user.username, email.body)
        self.assertIn('StrongPass123!', email.body)


class ForgotPasswordTests(TestCase):
    @mock.patch('userManagement.views.build_password_reset_message')
    def test_ajax_request_sends_generated_password(self, build_message):
        user = get_user_model().objects.create_user(
            username='forgot-password-user',
            email='forgot-password-user@example.com',
            first_name='Forgot',
            last_name='Password',
            password='correct-horse-battery-staple',
        )
        user.is_locked = True
        user.save(update_fields=['is_locked'])
        LoginAttempt.objects.create(
            username=user.username,
            success=False,
            failure_reason='invalid_credentials',
        )
        LoginAttempt.objects.create(
            username=user.username,
            success=False,
            failure_reason='invalid_credentials',
        )

        response = self.client.post(
            reverse('forgot_password'),
            {'email': user.email},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['success'], True)
        self.assertIn('temporary password', response.json()['message'])
        self.assertTrue(TemporaryPassword.objects.filter(user=user).exists())
        build_message.return_value.send.assert_called_once_with()
        user.refresh_from_db()
        self.assertFalse(user.is_locked)
        self.assertFalse(LoginAttempt.objects.filter(username=user.username, success=False).exists())

    @mock.patch('userManagement.views.verify_mfa_token', return_value=True)
    @mock.patch('userManagement.views.send_mfa_email', return_value=True)
    def test_temporary_password_requires_mfa_before_change(self, send_mfa, verify_mfa):
        user = get_user_model().objects.create_user(
            username='temporary-login-user',
            email='temporary-login-user@example.com',
            first_name='Temporary',
            last_name='Login',
            password='OriginalPass123!',
        )
        temporary_password = 'TemporaryPass123!'
        TemporaryPassword.objects.create(
            user=user,
            password_hash=make_password(temporary_password),
            expires_at=timezone.now() + timezone.timedelta(hours=24),
        )

        signin_response = self.client.post(reverse('signin'), {
            'username': user.username,
            'password': temporary_password,
        })

        self.assertEqual(signin_response.status_code, 302)
        self.assertEqual(signin_response.url, reverse('mfa_verify'))
        self.client.post(reverse('mfa_verify'), {'mfa_code': 'ABC123'})
        user.refresh_from_db()
        self.assertTrue(user.check_password(temporary_password))
        self.assertTrue(user.must_change_password)

        change_response = self.client.post(reverse('force_password_change'), {
            'old_password': temporary_password,
            'new_password1': 'NewStrongPass123!',
            'new_password2': 'NewStrongPass123!',
        })

        self.assertEqual(change_response.status_code, 302)
        user.refresh_from_db()
        self.assertTrue(user.check_password('NewStrongPass123!'))
        self.assertFalse(user.must_change_password)


class ForcePasswordChangeAjaxTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='ajax-password-user',
            email='ajax-password-user@example.com',
            first_name='Ajax',
            last_name='Password',
            password='CurrentPass123!',
            must_change_password=True,
        )
        self.client.force_login(self.user)

    def test_ajax_password_change_redirects_after_success(self):
        previous_session_key = self.client.session.session_key
        response = self.client.post(
            reverse('force_password_change'),
            {
                'old_password': 'CurrentPass123!',
                'new_password1': 'NewStrongPass123!',
                'new_password2': 'NewStrongPass123!',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            'success': True,
            'redirect_url': reverse('vfmSuite_home'),
        })
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('NewStrongPass123!'))
        self.assertFalse(self.user.must_change_password)
        active_session = ActiveUserSession.objects.get(user=self.user)
        self.assertNotEqual(active_session.session_key, previous_session_key)
        self.assertEqual(active_session.session_key, self.client.session.session_key)

        home_response = self.client.get(reverse('vfmSuite_home'))
        self.assertEqual(home_response.status_code, 200)
        self.assertEqual(ActiveUserSession.objects.get(user=self.user).session_key,
                         self.client.session.session_key)

    def test_ajax_password_change_returns_validation_errors(self):
        response = self.client.post(
            reverse('force_password_change'),
            {
                'old_password': 'wrong-password',
                'new_password1': 'NewStrongPass123!',
                'new_password2': 'NewStrongPass123!',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()['success'])
        self.assertIn('old_password', response.json()['field_errors'])


class TrustedDeviceExpiryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='trusted-device-user',
            email='trusted-device-user@example.com',
            first_name='Trusted',
            last_name='Device',
            password='correct-horse-battery-staple',
        )
        self.factory = RequestFactory()

    def test_trusted_device_expiry_helper_reads_environment_override(self):
        with mock.patch.dict(os.environ, {'TRUSTED_DEVICE_EXPIRY_HOURS': '8'}, clear=False):
            with override_settings(TRUSTED_DEVICE_EXPIRY_HOURS=None):
                self.assertEqual(_trusted_device_expiry_hours(), 8)

    def test_trusted_device_is_bound_to_browser_fingerprint(self):
        raw_token = TrustedDevice.generate_token()
        device = TrustedDevice.objects.create(
            user=self.user,
            token_hash=TrustedDevice.hash_token(raw_token),
            user_agent='Mozilla/5.0',
            expires_at=timezone.now() + timezone.timedelta(hours=1),
            is_revoked=False,
        )

        request = self.factory.get('/signin', HTTP_USER_AGENT='Mozilla/5.0')
        request.COOKIES[TRUSTED_DEVICE_COOKIE_NAME] = raw_token
        self.assertTrue(is_device_trusted(request, self.user))

        request = self.factory.get('/signin', HTTP_USER_AGENT='Mozilla/5.0 (different browser)')
        request.COOKIES[TRUSTED_DEVICE_COOKIE_NAME] = raw_token
        self.assertFalse(is_device_trusted(request, self.user))

        device.refresh_from_db()
        self.assertTrue(device.is_revoked)

    def test_trusted_device_is_revoked_when_account_is_locked(self):
        raw_token = TrustedDevice.generate_token()
        device = TrustedDevice.objects.create(
            user=self.user,
            token_hash=TrustedDevice.hash_token(raw_token),
            user_agent='Mozilla/5.0',
            expires_at=timezone.now() + timezone.timedelta(hours=1),
            is_revoked=False,
        )

        request = self.factory.get('/signin', HTTP_USER_AGENT='Mozilla/5.0')
        request.COOKIES[TRUSTED_DEVICE_COOKIE_NAME] = raw_token
        self.user.is_locked = True
        self.user.save(update_fields=['is_locked'])

        self.assertFalse(is_device_trusted(request, self.user))

        device.refresh_from_db()
        self.assertTrue(device.is_revoked)

    def test_expired_trusted_device_is_rejected_and_revoked(self):
        raw_token = TrustedDevice.generate_token()
        device = TrustedDevice.objects.create(
            user=self.user,
            token_hash=TrustedDevice.hash_token(raw_token),
            user_agent='Mozilla/5.0',
            expires_at=timezone.now() - timezone.timedelta(minutes=5),
            is_revoked=False,
        )

        request = self.factory.get('/signin', HTTP_USER_AGENT='Mozilla/5.0')
        request.COOKIES[TRUSTED_DEVICE_COOKIE_NAME] = raw_token

        self.assertFalse(is_device_trusted(request, self.user))

        device.refresh_from_db()
        self.assertTrue(device.is_revoked)

    def test_trusted_device_survives_accept_header_changes(self):
        issue_request = self.factory.post(
            '/mfa/',
            HTTP_USER_AGENT='Mozilla/5.0',
            HTTP_ACCEPT_LANGUAGE='en-US,en;q=0.9',
            HTTP_ACCEPT='text/html,application/xhtml+xml',
        )
        response = HttpResponse('ok')
        grant_trusted_device(response, issue_request, self.user, trust_device=True)

        raw_token = response.cookies[TRUSTED_DEVICE_COOKIE_NAME].value
        verify_request = self.factory.post(
            '/signin-ajax/',
            HTTP_USER_AGENT='Mozilla/5.0',
            HTTP_ACCEPT_LANGUAGE='en-US,en;q=0.9',
            HTTP_ACCEPT='application/json',
        )
        verify_request.COOKIES[TRUSTED_DEVICE_COOKIE_NAME] = raw_token

        self.assertTrue(is_device_trusted(verify_request, self.user))


@override_settings(CACHES={
    'default': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'signin-security-tests',
    },
})
class SigninSecurityTests2(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(
            username='security-user',
            email='security-user@example.com',
            first_name='Security',
            last_name='User',
            password='correct-horse-battery-staple',
        )

    def _create_active_session(self, client):
        signin_response = client.post(reverse('signin'), {
            'username': self.user.username,
            'password': 'correct-horse-battery-staple',
        })
        self.assertRedirects(signin_response, reverse('mfa_verify'), fetch_redirect_response=False)
        _, raw_code = issue_mfa_token(self.user)
        response = client.post(reverse('mfa_verify'), {'mfa_code': raw_code})
        self.assertEqual(response.status_code, 302)
        return response

    def test_signin_rejects_external_next_url(self):
        response = self.client.post(reverse('signin'), {
            'username': 'security-user',
            'password': 'correct-horse-battery-staple',
            'next': 'https://attacker.example/phish',
        })

        self.assertRedirects(response, reverse('mfa_verify'), fetch_redirect_response=False)
        self.assertEqual(self.client.session['mfa_next_url'], reverse('vfmSuite_home'))

    def test_admin_unlock_allows_existing_password_after_lockout(self):
        LoginAttempt.objects.bulk_create([
            LoginAttempt(
                username=self.user.username,
                success=False,
                failure_reason='invalid_credentials',
            )
            for _ in range(3)
        ])
        self.user.is_locked = True
        self.user.save(update_fields=['is_locked'])

        self.user.is_locked = False
        admin_user = get_user_model().objects.create_superuser(
            username='unlock-admin',
            email='unlock-admin@example.com',
            first_name='Unlock',
            last_name='Admin',
            password='StrongPass123!',
        )
        request = RequestFactory().post('/admin/')
        request.user = admin_user
        UserAdmin(get_user_model(), None).save_model(
            request,
            self.user,
            mock.Mock(),
            change=True,
        )

        response = self.client.post(reverse('signin'), {
            'username': self.user.username,
            'password': 'correct-horse-battery-staple',
        })

        self.assertRedirects(response, reverse('mfa_verify'), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_locked)

    def test_signin_allows_local_next_url(self):
        response = self.client.post(reverse('signin'), {
            'username': 'security-user',
            'password': 'correct-horse-battery-staple',
            'next': '/vfmBatchProcessing/',
        })

        self.assertRedirects(response, reverse('mfa_verify'), fetch_redirect_response=False)
        self.assertEqual(self.client.session['mfa_next_url'], '/vfmBatchProcessing/')

    def test_signin_ignores_api_next_urls(self):
        response = self.client.post(reverse('signin'), {
            'username': 'security-user',
            'password': 'correct-horse-battery-staple',
            'next': '/vfmBatchProcessing/api/batches/?page=1',
        })

        self.assertRedirects(response, reverse('mfa_verify'), fetch_redirect_response=False)
        self.assertEqual(self.client.session['mfa_next_url'], reverse('vfmSuite_home'))

    def test_signin_ignores_api_root_next_urls(self):
        response = self.client.post(reverse('signin'), {
            'username': 'security-user',
            'password': 'correct-horse-battery-staple',
            'next': '/vfmBatchProcessing/api',
        })

        self.assertRedirects(response, reverse('mfa_verify'), fetch_redirect_response=False)
        self.assertEqual(self.client.session['mfa_next_url'], reverse('vfmSuite_home'))

    def test_signin_maps_authoriser_api_next_urls_to_frontend_pages(self):
        next_page_by_api = {
            '/vfmBatchProcessing/authoriser/dashboard/data/': reverse('vfmBatchProcessing:authoriser_dashboard'),
            '/vfmBatchProcessing/authoriser/transactions/batch/data/': reverse('vfmBatchProcessing:authoriser_batch_transactions'),
            '/vfmBatchProcessing/authoriser/transactions/batch/data/9f6e52c7-24c1-4ce9-a05d-1807769da1b5/': reverse('vfmBatchProcessing:authoriser_batch_transactions'),
        }
        for api_url, frontend_url in next_page_by_api.items():
            with self.subTest(api_url=api_url):
                response = self.client.post(reverse('signin'), {
                    'username': 'security-user',
                    'password': 'correct-horse-battery-staple',
                    'next': api_url,
                })

                self.assertRedirects(response, reverse('mfa_verify'), fetch_redirect_response=False)
                self.assertEqual(self.client.session['mfa_next_url'], frontend_url)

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

    def test_mfa_success_auto_grants_trusted_device_cookie(self):
        self.client.post(reverse('signin'), {
            'username': 'security-user',
            'password': 'correct-horse-battery-staple',
        })
        token, raw_code = issue_mfa_token(self.user)

        response = self.client.post(reverse('mfa_verify'), {
            'mfa_code': raw_code,
            'next': reverse('vfmSuite_home'),
        })

        self.assertEqual(response.status_code, 302)
        self.assertIn(TRUSTED_DEVICE_COOKIE_NAME, response.cookies)

    def test_trusted_device_skips_mfa_after_logout_and_relogin(self):
        self.client.post(reverse('signin'), {
            'username': 'security-user',
            'password': 'correct-horse-battery-staple',
        })
        token, raw_code = issue_mfa_token(self.user)
        mfa_response = self.client.post(reverse('mfa_verify'), {
            'mfa_code': raw_code,
            'next': reverse('vfmSuite_home'),
        })
        self.assertEqual(mfa_response.status_code, 302)
        self.assertIn(TRUSTED_DEVICE_COOKIE_NAME, mfa_response.cookies)
        self.client.cookies[TRUSTED_DEVICE_COOKIE_NAME] = mfa_response.cookies[TRUSTED_DEVICE_COOKIE_NAME].value

        self.client.post(reverse('signout'))

        response = self.client.post(reverse('signin'), {
            'username': 'security-user',
            'password': 'correct-horse-battery-staple',
        })

        self.assertEqual(response.status_code, 302)
        self.assertNotEqual(response.url, reverse('mfa_verify'))

    def test_trusted_login_replaces_another_clients_active_session(self):
        old_client = Client()
        trusted_response = self._create_active_session(old_client)
        old_session_key = old_client.session.session_key

        new_client = Client()
        new_client.cookies[TRUSTED_DEVICE_COOKIE_NAME] = trusted_response.cookies[
            TRUSTED_DEVICE_COOKIE_NAME
        ].value
        response = new_client.post(reverse('signin'), {
            'username': self.user.username,
            'password': 'correct-horse-battery-staple',
        })

        self.assertRedirects(response, reverse('vfmSuite_home'), fetch_redirect_response=False)
        self.assertNotEqual(new_client.session.session_key, old_session_key)
        self.assertEqual(
            ActiveUserSession.objects.get(user=self.user).session_key,
            new_client.session.session_key,
        )
        self.assertNotIn('_auth_user_id', old_client.session)

    def test_ajax_trusted_login_replaces_another_clients_active_session(self):
        old_client = Client()
        trusted_response = self._create_active_session(old_client)
        old_session_key = old_client.session.session_key

        new_client = Client()
        new_client.cookies[TRUSTED_DEVICE_COOKIE_NAME] = trusted_response.cookies[
            TRUSTED_DEVICE_COOKIE_NAME
        ].value
        response = new_client.post(reverse('signin_ajax'), {
            'username': self.user.username,
            'password': 'correct-horse-battery-staple',
        })

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])
        self.assertEqual(response.json()['redirect_url'], reverse('vfmSuite_home'))
        self.assertNotIn('session_conflict', response.json())
        self.assertNotEqual(new_client.session.session_key, old_session_key)
        self.assertEqual(
            ActiveUserSession.objects.get(user=self.user).session_key,
            new_client.session.session_key,
        )
        self.assertNotIn('_auth_user_id', old_client.session)

    def test_mfa_login_replaces_another_clients_active_session(self):
        old_client = Client()
        self._create_active_session(old_client)
        old_session_key = old_client.session.session_key

        new_client = Client()
        signin_response = new_client.post(reverse('signin'), {
            'username': self.user.username,
            'password': 'correct-horse-battery-staple',
        })
        self.assertRedirects(signin_response, reverse('mfa_verify'), fetch_redirect_response=False)

        _, raw_code = issue_mfa_token(self.user)
        response = new_client.post(reverse('mfa_verify'), {'mfa_code': raw_code})

        self.assertRedirects(response, reverse('vfmSuite_home'), fetch_redirect_response=False)
        self.assertNotEqual(new_client.session.session_key, old_session_key)
        self.assertEqual(
            ActiveUserSession.objects.get(user=self.user).session_key,
            new_client.session.session_key,
        )
        self.assertNotIn('_auth_user_id', old_client.session)


@override_settings(VFM_SUITE_URL='https://vfm-suite.example.test')
class ResetPasswordCommandTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='reset-command-user',
            email='reset-command-user@example.com',
            first_name='Reset',
            last_name='Command',
            password='OriginalPass123!',
        )

    def test_resetpassword_generated_password_updates_user_and_sends_email(self):
        with mock.patch('builtins.input', return_value='1'):
            with mock.patch(
                'userManagement.management.commands.resetpassword.Command._generate_secure_password',
                return_value='TempPass123!',
            ):
                call_command('resetpassword', self.user.username)

        self.user.refresh_from_db()

        self.assertTrue(self.user.check_password('TempPass123!'))
        self.assertTrue(self.user.must_change_password)
        self.assertFalse(self.user.is_locked)
        self.assertEqual(len(mail.outbox), 1)

        email = mail.outbox[0]
        self.assertEqual(email.to, [self.user.email])
        self.assertIn('Your VFM Suite password has been reset', email.subject)
        self.assertIn(self.user.username, email.body)
        self.assertIn('TempPass123!', email.body)

    def test_resetpassword_manual_password_retries_until_valid(self):
        with mock.patch('builtins.input', return_value='2'):
            with mock.patch(
                'getpass.getpass',
                side_effect=['short', 'short', 'StrongPass123!', 'StrongPass123!'],
            ):
                call_command('resetpassword', self.user.username)

        self.user.refresh_from_db()

        self.assertTrue(self.user.check_password('StrongPass123!'))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('StrongPass123!', mail.outbox[0].body)

    def test_resetpassword_skips_notification_when_email_is_missing(self):
        self.user.email = ''
        self.user.save(update_fields=['email'])

        with mock.patch('builtins.input', return_value='1'):
            with mock.patch(
                'userManagement.management.commands.resetpassword.Command._generate_secure_password',
                return_value='TempPass123!',
            ):
                call_command('resetpassword', self.user.username)

        self.user.refresh_from_db()

        self.assertTrue(self.user.check_password('TempPass123!'))
        self.assertEqual(len(mail.outbox), 0)

    def test_resetpassword_missing_user_raises_command_error(self):
        with self.assertRaises(CommandError):
            call_command('resetpassword', 'missing-reset-command-user')
