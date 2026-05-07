import uuid
from django.conf import settings
from django.db import models
from django.utils.text import slugify
from .app import App
from .permission import Permission


class Role(models.Model):
    """
    A named bundle of permissions — e.g. "Accountant", "Support Agent".

    Roles are configurable at runtime: you can add/remove permissions without
    touching code or doing a deployment. Keep role names stable; change their
    permission set freely.
    """

    id          = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name        = models.CharField(max_length=100, unique=True)
    slug        = models.SlugField(
        max_length=100,
        unique=True,
        blank=True,        # auto-populated in save()
        db_index=True,
        help_text="URL-safe identifier, auto-generated from name",
    )
    description = models.TextField(blank=True)
    is_active   = models.BooleanField(
        default=True,
        help_text="Inactive roles are ignored by has_permission() checks",
    )
    permissions = models.ManyToManyField(
        Permission,
        through="RolePermission",
        related_name="roles",
    )
    apps = models.ManyToManyField(
        App,
        blank=True,
        related_name="roles",
        help_text="Apps available to this role",
    )
    created_at  = models.DateTimeField(auto_now_add=True)
    updated_at  = models.DateTimeField(auto_now=True)

    class Meta:
        app_label           = "userManagement"
        ordering            = ["name"]
        verbose_name        = "Role"
        verbose_name_plural = "Roles"

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return self.name

    # ----------------------------------------------------------
    # Configuration helpers — safe to call in views / management
    # commands without worrying about duplicates or bad state
    # ----------------------------------------------------------

    def grant_permission(self, permission: Permission, assigned_by=None) -> tuple["RolePermission", bool]:
        """
        Attach a permission to this role.
        Returns (RolePermission, created) — idempotent, safe to call repeatedly.
        """
        return RolePermission.objects.get_or_create(
            role=self,
            permission=permission,
            defaults={"assigned_by": assigned_by},
        )

    def revoke_permission(self, permission: Permission) -> int:
        """
        Remove a permission from this role.
        Returns the number of rows deleted (0 or 1).
        """
        deleted, _ = RolePermission.objects.filter(
            role=self, permission=permission
        ).delete()
        return deleted

    def sync_permissions(self, permissions: list[Permission], assigned_by=None) -> dict:
        """
        Replaces this role's permission set with exactly `permissions`.
        Adds missing ones, removes extras. Returns a summary dict:
            {"added": [...codes...], "removed": [...codes...]}

        Useful for bulk role configuration from an API or fixture.
        """
        desired = set(p.pk for p in permissions)
        current = set(
            RolePermission.objects.filter(role=self)
            .values_list("permission_id", flat=True)
        )

        to_add    = desired - current
        to_remove = current - desired

        RolePermission.objects.bulk_create([
            RolePermission(role=self, permission_id=pk, assigned_by=assigned_by)
            for pk in to_add
        ])
        RolePermission.objects.filter(role=self, permission_id__in=to_remove).delete()

        return {
            "added":   list(to_add),
            "removed": list(to_remove),
        }


class RolePermission(models.Model):
    """
    Junction table — which permissions belong to which role.
    Carries audit fields so you know who changed what and when.
    """

    id          = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    role        = models.ForeignKey(Role,       on_delete=models.CASCADE,     related_name="role_permissions")
    permission  = models.ForeignKey(Permission, on_delete=models.CASCADE,     related_name="role_permissions")
    assigned_at = models.DateTimeField(auto_now_add=True)
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="permissions_granted",
        help_text="Admin who added this permission to the role; NULL = seeded via fixture",
    )

    class Meta:
        app_label           = "userManagement"
        unique_together     = [("role", "permission")]
        verbose_name        = "Role permission"
        verbose_name_plural = "Role permissions"

    def __str__(self) -> str:
        return f"{self.role} → {self.permission.code}"
