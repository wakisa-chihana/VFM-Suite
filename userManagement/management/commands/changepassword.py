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
