from __future__ import annotations

import getpass
import logging

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.contrib.auth import get_user_model

from userManagement.models import PasswordHistory
from userManagement.modelsComponents.Audit import LoginAttempt, TrustedDevice, TrustAuditLog
from userManagement.email_utils import build_password_reset_message

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Change a user's password and perform post-reset cleanup (clear failed logins, revoke trusts, send email)."

    def add_arguments(self, parser):
        parser.add_argument('username', help='Username of the account to change the password for')

    def handle(self, *args, **options):
        username = options.get('username')
        User = get_user_model()

        try:
            user = User.objects.get(username__iexact=username)
        except User.DoesNotExist:
            raise CommandError(f"user '{username}' does not exist")

        self.stdout.write(f"Changing password for user '{user.get_full_name() or user.username}'")

        # Prompt for password until matched
        while True:
            pw1 = getpass.getpass('Password: ')
            pw2 = getpass.getpass('Password (again): ')
            if pw1 != pw2:
                self.stdout.write("Passwords do not match. Please try again.")
                continue
            if not pw1:
                self.stdout.write("Empty passwords are not allowed. Please try again.")
                continue
            break

        # Persist changes and perform cleanup
        try:
            with transaction.atomic():
                # Keep old password for history
                try:
                    PasswordHistory.objects.create(user=user, password=user.password)
                except Exception:
                    logger.exception('Failed to record password history for user=%s', user.pk)

                user.set_password(pw1)
                # enforce change on next login, mirror admin behaviour
                user.must_change_password = True
                user.is_locked = False
                user.save(update_fields=['password', 'must_change_password', 'is_locked'])

                # Revoke trusted devices and create audit log
                try:
                    revoked = TrustedDevice.revoke_all_for_user(user, reason='management password reset')
                    if revoked:
                        TrustAuditLog.objects.create(
                            user=user,
                            event=TrustAuditLog.REVOKED_ALL,
                            detail='password reset via manage.py changepassword',
                        )
                except Exception:
                    logger.exception('Failed to revoke trusted devices for user=%s', user.pk)

                # Clear failed-login history so account isn't immediately re-locked
                try:
                    LoginAttempt.objects.filter(
                        username=user.username,
                        success=False,
                        failure_reason='invalid_credentials',
                    ).update(failure_reason='invalid_credentials_cleared')
                except Exception:
                    logger.exception('Failed to clear LoginAttempt records for user=%s', user.pk)

        except Exception as exc:
            raise CommandError(f'Failed to change password: {exc}')

        # Notify administrator running the command
        self.stdout.write(self.style.SUCCESS(f"Password changed successfully for user '{user.get_full_name() or user.username}'"))

        # Try to send email notification containing the new password
        try:
            # build_password_reset_message expects (user, plain_password)
            build_password_reset_message(user, pw1).send()
            self.stdout.write(self.style.SUCCESS(f"Password reset email sent to {user.email}"))
        except Exception:
            logger.exception('Failed to send password reset email for user=%s', user.pk)
            self.stdout.write(self.style.WARNING('Password was changed, but the notification email could not be sent.'))
from django.contrib.auth.management.commands.changepassword import Command as DjangoChangePassword
from django.core.management.base import CommandError

from django.db import transaction

from userManagement.email_utils import build_password_reset_message
from userManagement.models import PasswordHistory
from userManagement.modelsComponents.Audit import (
    LoginAttempt,
    TrustedDevice,
    TrustAuditLog,
)


class Command(DjangoChangePassword):
    """Extend Django's changepassword management command to perform
    application-specific cleanup when an admin or operator changes a
    user's password from the command line.

    Actions performed after a successful password change:
    - record the previous password hash in PasswordHistory
    - set `must_change_password` on the user
    - clear failed login attempts for the username
    - revoke trusted devices for the user
    - write a TrustAuditLog entry
    - send the password-reset notification email containing the new
      plaintext password (same behaviour as the admin UI)
    """

    help = (
        "Change a user's password and perform VFM Suite post-change actions."
    )

    def handle(self, *args, **options):
        # Reuse Django's logic but capture the user and plaintext password
        username = options.get('username')
        if not username:
            raise CommandError('Username is required')

        UserModel = self.UserModel

        try:
            user = UserModel._default_manager.get_by_natural_key(username)
        except UserModel.DoesNotExist:
            raise CommandError("user '%s' does not exist" % username)

        password = None

        try:
            # Prompt for password using parent implementation
            password = self.get_new_password(options)
        except Exception as exc:
            raise CommandError(str(exc))

        # If get_new_password returns None something went wrong
        if not password:
            raise CommandError('Password was not provided')

        # Perform the change and associated actions in a transaction
        try:
            with transaction.atomic():
                # preserve old hash for PasswordHistory
                old_hash = user.password

                user.set_password(password)
                user.must_change_password = True
                user.is_locked = False
                user.save(update_fields=['password', 'must_change_password', 'is_locked'])

                # record previous password hash
                try:
                    PasswordHistory.objects.create(user=user, password=old_hash)
                except Exception:
                    # non-fatal; don't block password change if history save fails
                    pass

                # revoke trusted devices and record audit
                try:
                    revoked = TrustedDevice.revoke_all_for_user(user, reason='password changed via manage.py changepassword')
                    if revoked:
                        TrustAuditLog.objects.create(
                            user=user,
                            event=TrustAuditLog.REVOKED_ALL,
                            ip_address=None,
                            user_agent='',
                            detail='password changed via management command',
                        )
                except Exception:
                    pass

                # clear failed-login history so account won't immediately re-lock
                try:
                    LoginAttempt.objects.filter(
                        username=user.username,
                        success=False,
                        failure_reason='invalid_credentials',
                    ).update(failure_reason='invalid_credentials_cleared')
                except Exception:
                    pass

                # send notification email with the plaintext password (consistent with admin UI)
                try:
                    build_password_reset_message(user, password).send()
                except Exception:
                    # do not fail the command if email delivery fails
                    pass

        except Exception as exc:
            raise CommandError(f'Failed to change password: {exc}')

        self.stdout.write("Password changed successfully for user '%s'" % username)
