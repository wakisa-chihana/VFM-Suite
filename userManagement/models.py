import logging
import uuid

from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin, BaseUserManager
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.functional import cached_property

from .email_utils import build_account_creation_message
from userManagement.modelsComponents.app import App
from userManagement.modelsComponents.permission import Permission
from userManagement.modelsComponents.roles import Role, RolePermission
from userManagement.modelsComponents.userRole import UserRole
from userManagement.modelsComponents.Audit import LoginAttempt


logger = logging.getLogger(__name__)


# =========================================================
# USER MANAGER
# =========================================================

class UserManager(BaseUserManager):
    def create_user(
        self,
        username: str,
        email: str,
        first_name: str,
        last_name: str,
        password: str,           
        **extra_fields,
    ) -> "User":
        if not username:
            raise ValueError("Username is required")
        if not email:
            raise ValueError("Email is required")
        if not first_name:
            raise ValueError("First name is required")
        if not last_name:
            raise ValueError("Last name is required")

        user = self.model(
            username=username.strip().lower(),
            email=self.normalize_email(email),
            first_name=first_name.strip(),
            last_name=last_name.strip(),
            **extra_fields,
        )
        user.set_password(password)
        user.full_clean()
        user.save(using=self._db)
        return user

    def create_superuser(
        self,
        username: str,
        email: str,
        first_name: str,
        last_name: str,
        password: str,
        **extra_fields,
    ) -> "User":
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_active", True)
        extra_fields["must_change_password"] = True

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True")
        user = self.create_user(username, email, first_name, last_name, password, **extra_fields)
        if user.email:
            try:
                build_account_creation_message(user, password).send()
            except Exception:
                logger.exception('Failed to send credentials email to superuser=%s', getattr(user, 'id', None))
        return user


# =========================================================
# VALIDATORS
# =========================================================

phone_validator = RegexValidator(
    regex=r"^\+?1?\d{9,15}$",
    message="Enter a valid phone number (e.g. +265999123456).",
)


# =========================================================
# USER
# =========================================================

class User(AbstractBaseUser, PermissionsMixin):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    username = models.CharField(max_length=100, unique=True, db_index=True)
    email = models.EmailField(unique=True, db_index=True)
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    phone = models.CharField(
        max_length=20,
        blank=True,
        validators=[phone_validator],  
    )
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    is_locked = models.BooleanField(default=False)
    must_change_password = models.BooleanField(default=False)
    date_joined = models.DateTimeField(default=timezone.now)
    last_login = models.DateTimeField(blank=True, null=True)

    # Override PermissionsMixin's M2M fields with custom related_name to avoid clashes with auth.User
    groups = models.ManyToManyField(
        'auth.Group',
        related_name='userManagement_user_groups',
        blank=True,
        help_text='The groups this user belongs to. A user will get all permissions granted to each of their groups.',
        verbose_name='groups',
    )
    user_permissions = models.ManyToManyField(
        'auth.Permission',
        related_name='userManagement_user_permissions',
        blank=True,
        help_text='Specific permissions for this user.',
        verbose_name='user permissions',
    )

    roles = models.ManyToManyField(Role, through=UserRole, through_fields=('user', 'role'), related_name='users')
    apps = models.ManyToManyField(
        App,
        blank=True,
        related_name='users',
        help_text='Apps assigned directly to this user.',
    )

    objects = UserManager()

    USERNAME_FIELD = "username"
    REQUIRED_FIELDS = ["email", "first_name", "last_name"]

    class Meta:
        app_label = "userManagement"
        verbose_name = "User"
        verbose_name_plural = "Users"
        ordering = ["last_name", "first_name"]

    def __str__(self) -> str:
        return self.get_full_name() or self.username

    def get_full_name(self) -> str:
        first_name = self.first_name.strip().title() if self.first_name else ''
        last_name = self.last_name.strip().title() if self.last_name else ''
        return f"{first_name} {last_name}".strip()

    def get_short_name(self) -> str:
        return self.first_name.strip().title() if self.first_name else ''

    # ----------------------------------------------------------
    # Permissions — cached to avoid repeated DB hits per request
    # ----------------------------------------------------------

    @cached_property
    def _permission_codes(self) -> set[str]:
        """
        Loads all permission codes for this user in a single query and
        caches the result for the lifetime of the instance (one request cycle).
        Invalidate by deleting the cached_property: del user._permission_codes
        """
        return set(
            Permission.objects.filter(
                role_permissions__role__user_roles__user=self
            ).values_list("code", flat=True).distinct()
        )

    def get_permissions(self) -> set[str]:
        return self._permission_codes

    def has_permission(self, code: str) -> bool:
        return code in self._permission_codes

    @cached_property
    def _app_slugs(self) -> set[str]:
        return set(
            App.objects.filter(
                Q(users=self) | Q(roles__users=self)
            ).values_list("slug", flat=True).distinct()
        )

    def has_app_access(self, app_slug: str) -> bool:
        return app_slug in self._app_slugs


# =========================================================
# ACTIVE SESSIONS
# =========================================================

class ActiveUserSession(models.Model):
    """The one server-side session currently permitted for a user."""

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name='active_session',
    )
    session_key = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    last_seen_at = models.DateTimeField(default=timezone.now)

    class Meta:
        app_label = 'userManagement'
        indexes = [models.Index(fields=['expires_at'], name='userManage_expires_446b83_idx')]

    def __str__(self):
        return f'Active session for {self.user}'


# =========================================================
# PASSWORD HISTORY
# =========================================================

class PasswordHistory(models.Model):
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='password_history',
    )
    password = models.CharField(max_length=128)  # stores the hashed password
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        app_label = 'userManagement'
        ordering = ['-created_at']

    def __str__(self):
        return f'PasswordHistory for {self.user} at {self.created_at}'


class TemporaryPassword(models.Model):
    """
    Stores a one-time temporary password for password-reset signins.
    The temporary password is hashed using Django's password hasher and
    is valid until `expires_at` or until `used` is set True.
    """
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='temporary_passwords',
    )
    password_hash = models.CharField(max_length=128)
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(blank=True, null=True)
    used = models.BooleanField(default=False)

    class Meta:
        app_label = 'userManagement'
        ordering = ['-created_at']

    def __str__(self):
        return f'TemporaryPassword for {self.user} at {self.created_at} (used={self.used})'

