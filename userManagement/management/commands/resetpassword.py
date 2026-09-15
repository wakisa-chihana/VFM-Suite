from __future__ import annotations

import getpass
import logging
import secrets
import string

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from userManagement.email_utils import build_password_reset_message
from userManagement.models import PasswordHistory
from userManagement.modelsComponents.Audit import LoginAttempt, TrustedDevice


logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Reset an existing user's password with an interactive secure workflow."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            'username',
            nargs='?',
            help='Username or email of the account to reset (optional). If omitted you will be prompted.',
        )

    def handle(self, *args, **options):
        username = (options.get('username') or '').strip()

        if not username:
            try:
                username = input('Enter username or email: ').strip()
            except (EOFError, KeyboardInterrupt):
                raise CommandError('Username is required.')

        if not username:
            raise CommandError('Username is required.')

        User = get_user_model()

        user = None
        # If looks like an email, try email lookup first
        if '@' in username:
            users = list(User.objects.filter(email__iexact=username))
            if len(users) == 1:
                user = users[0]
            elif len(users) > 1:
                # Ask operator to choose if multiple accounts share the email
                self.stdout.write(self.style.WARNING(
                    f'Multiple users found with email {username}; please choose one:'
                ))
                for i, u in enumerate(users, start=1):
                    display = u.get_full_name() or u.username
                    self.stdout.write(f'  {i}. {display} (@{u.username})')

                while True:
                    try:
                        choice = input(f'Select a user [1-{len(users)}]: ').strip()
                    except (EOFError, KeyboardInterrupt):
                        raise CommandError('Operation cancelled by operator.')

                    if choice.isdigit() and 1 <= int(choice) <= len(users):
                        user = users[int(choice) - 1]
                        break
                    self.stderr.write(self.style.WARNING('Please enter a valid selection.'))

        # If not found by email (or not an email), try username then email fallback
        if user is None:
            try:
                user = User.objects.get(username__iexact=username)
            except User.DoesNotExist:
                try:
                    user = User.objects.get(email__iexact=username)
                except User.DoesNotExist as exc:
                    raise CommandError(f"user '{username}' does not exist") from exc

        display_name = user.get_full_name() or user.username
        self.stdout.write(self.style.MIGRATE_HEADING('Password Reset'))
        self.stdout.write(f'User: {display_name} (@{user.username})')
        self.stdout.write(f'Registered email: {user.email or "[not set]"}')

        if not user.email:
            self.stdout.write(
                self.style.WARNING(
                    'No email address is registered for this user. The notification email will be skipped.'
                )
            )

        password = self._get_password(user)
        if password is None:
            self.stdout.write(self.style.WARNING('Password reset cancelled by operator.'))
            return

        self.stdout.write('')
        self.stdout.write(self.style.MIGRATE_HEADING('Applying Password Change'))

        try:
            self._reset_password(user, password)
        except Exception as exc:
            raise CommandError(f'Failed to reset password: {exc}') from exc

        email_sent = False
        if user.email:
            try:
                build_password_reset_message(user, password).send()
                email_sent = True
            except Exception:
                logger.exception('Failed to send password reset email for user=%s', user.pk)
                self.stdout.write(
                    self.style.WARNING(
                        'Password was reset, but the notification email could not be sent.'
                    )
                )
        else:
            self.stdout.write(
                self.style.WARNING(
                    'Password was reset, but no email address is available, so no notification was sent.'
                )
            )

        self.stdout.write(self.style.SUCCESS(f"Password reset successfully for {user.username}."))

        if email_sent:
            self.stdout.write(
                self.style.SUCCESS(
                    f'Notification email sent to {user.email}.'
                )
            )


    def _get_password(self, user):
        while True:
            choice = self._prompt_for_choice()

            if choice is None:
                return None

            if choice == '1':
                password = self._generate_secure_password(user)

                if not password:
                    raise CommandError(
                        'Unable to generate a password that satisfies the configured password validators.'
                    )

                return password

            if choice == '2':
                try:
                    return self._prompt_for_manual_password(user)
                except CommandError as exc:
                    self.stderr.write(str(exc))
                    continue

    def _prompt_for_choice(self):
        self.stdout.write('')
        self.stdout.write('Choose how to set the new password:')
        self.stdout.write('  1. Generate a secure password')
        self.stdout.write('  2. Enter a password manually')

        empty_count = 0

        while True:
            try:
                choice = input('Select an option [1/2]: ').strip()
            except (EOFError, KeyboardInterrupt):
                return None

            if not choice:
                empty_count += 1
                # Two consecutive empty enters cancels
                if empty_count >= 2:
                    return None
                self.stderr.write(self.style.WARNING('Please enter 1 or 2 to continue. (Press Enter twice to cancel)'))
                continue

            # reset empty counter when non-empty input received
            empty_count = 0

            if choice in {'1', '2'}:
                return choice

            self.stderr.write(self.style.WARNING('Please enter 1 or 2 to continue.'))

    def _prompt_for_manual_password(self, user):
        while True:
            try:
                first_password = getpass.getpass('New password: ')
                second_password = getpass.getpass('Confirm new password: ')
            except (EOFError, KeyboardInterrupt) as exc:
                return None

            if not first_password:
                self.stderr.write(self.style.WARNING('Password cannot be empty. Please try again.'))
                continue

            if first_password != second_password:
                self.stderr.write(self.style.WARNING('Passwords do not match. Please try again.'))
                continue

            try:
                validate_password(first_password, user=user)
            except ValidationError as exc:
                self.stderr.write(self.style.ERROR('Password does not meet Django validation requirements:'))
                for message in exc.messages:
                    self.stderr.write(f'  - {message}')
                continue

            return first_password

    def _generate_secure_password(self, user):
        for _ in range(100):
            candidate = self._build_candidate_password(24)

            try:
                validate_password(candidate, user=user)
            except ValidationError:
                continue

            return candidate

        return None

    def _build_candidate_password(self, length):
        if length < 12:
            length = 12

        charset_groups = [
            string.ascii_lowercase,
            string.ascii_uppercase,
            string.digits,
            '!@#$%^&*()-_=+[]{}:,.?',
        ]

        password_chars = [secrets.choice(group) for group in charset_groups]
        all_characters = ''.join(charset_groups)

        while len(password_chars) < length:
            password_chars.append(secrets.choice(all_characters))

        secrets.SystemRandom().shuffle(password_chars)
        return ''.join(password_chars)

    def _reset_password(self, user, password):
        previous_password_hash = user.password

        with transaction.atomic():
            try:
                PasswordHistory.objects.create(user=user, password=previous_password_hash)
            except Exception:
                logger.exception('Failed to record password history for user=%s', user.pk)

            user.set_password(password)
            user.must_change_password = True
            user.is_locked = False
            user.save(update_fields=['password', 'must_change_password', 'is_locked'])

            try:
                TrustedDevice.revoke_all_for_user(
                    user,
                    reason='password reset via manage.py resetpassword',
                )
            except Exception:
                logger.exception('Failed to revoke trusted devices for user=%s', user.pk)

            try:
                LoginAttempt.objects.filter(
                    username=user.username,
                    success=False,
                    failure_reason='invalid_credentials',
                ).update(failure_reason='invalid_credentials_cleared')
            except Exception:
                logger.exception('Failed to clear LoginAttempt records for user=%s', user.pk)

    def _write_banner(self, title):
        line = '=' * 58
        self.stdout.write(self.style.MIGRATE_HEADING(line))
        self.stdout.write(self.style.MIGRATE_HEADING(title.center(58)))
        self.stdout.write(self.style.MIGRATE_HEADING(line))

    def _write_detail(self, label, value):
        self.stdout.write(f'{label:<10} {value}')
