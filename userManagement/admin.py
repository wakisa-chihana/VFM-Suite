import logging

from django.contrib import admin, messages
from django.urls import reverse, path
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.db import transaction
from django.db.models import Count
from django.utils import timezone
from django.utils.html import format_html
from django import forms
from django.contrib.auth.forms import ReadOnlyPasswordHashField, SetPasswordForm
from django.contrib.auth.hashers import check_password
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from .email_utils import build_account_creation_message, build_password_reset_message
from .models import User, PasswordHistory
from .modelsComponents.app import App
from .modelsComponents.permission import Permission
from .modelsComponents.roles import Role, RolePermission
from .modelsComponents.userRole import UserRole
from .modelsComponents.Audit import LoginAttempt, MFAToken, MFAResendAttempt, TrustedDevice, TrustAuditLog

logger = logging.getLogger(__name__)


admin.site.site_header = 'VFM Suite Administration'
admin.site.site_title = 'VFM Suite Administration'
admin.site.index_title = 'Administration'
admin.site.site_url = '/'


# Shared colour palette + badge renderer so every admin list column that
# shows a status pill (Active/Locked/Valid/etc.) stays visually consistent
# instead of hand-rolling its own inline HTML string.
BADGE_COLORS = {
    'success': '#198754',
    'danger': '#dc3545',
    'info': '#0dcaf0',
    'warning': '#fd7e14',
    'purple': '#6f42c1',
    'muted': '#6c757d',
}


def render_badge(text, variant='muted'):
    """Return a small colored pill (used across list_display columns)."""
    color = BADGE_COLORS.get(variant, BADGE_COLORS['muted'])
    return format_html(
        '<span style="background-color:{}; color:#fff; padding:3px 8px; '
        'border-radius:3px; font-weight:bold; white-space:nowrap;">{}</span>',
        color,
        text,
    )


def render_link(url, text):
    """Return a plain anchor tag for list_display link-style columns."""
    return format_html('<a href="{}">{}</a>', url, text)


class ExpiringRoleFilter(admin.SimpleListFilter):
    title = 'Role Expiration'
    parameter_name = 'expiring'

    def lookups(self, request, model_admin):
        return (
            ('expired', 'Expired'),
            ('active', 'Active'),
            ('expiring_soon', 'Expiring Soon (30 days)'),
        )

    def queryset(self, request, queryset):
        now = timezone.now()
        if self.value() == 'expired':
            return queryset.filter(expires_at__lt=now)
        if self.value() == 'active':
            return queryset.filter(expires_at__gte=now)
        if self.value() == 'expiring_soon':
            future = now + timezone.timedelta(days=30)
            return queryset.filter(expires_at__range=[now, future])
        return queryset


class UserRoleInline(admin.TabularInline):
    model = UserRole
    fk_name = 'user'
    extra = 0
    autocomplete_fields = ('role',)
    readonly_fields = ('id', 'assigned_at', 'assigned_by_display')
    fields = ('role', 'expires_at', 'assigned_by_display', 'assigned_at')
    ordering = ('-assigned_at',)

    def assigned_by_display(self, obj):
        if obj.assigned_by:
            return format_html(
                '<strong>{}</strong> <span style="color: #6c757d;">({})</span>',
                obj.assigned_by.get_full_name() or obj.assigned_by.username,
                obj.assigned_by.email,
            )
        return format_html('<em>System</em>')
    assigned_by_display.short_description = 'Assigned By'


class RolePermissionInline(admin.TabularInline):
    model = RolePermission
    extra = 0
    autocomplete_fields = ('permission',)
    readonly_fields = ('id', 'assigned_at', 'assigned_by_display')
    fields = ('permission', 'assigned_by_display', 'assigned_at')
    ordering = ('-assigned_at',)

    def assigned_by_display(self, obj):
        if obj.assigned_by:
            return format_html(
                '<strong>{}</strong> <span style="color: #6c757d;">({})</span>',
                obj.assigned_by.get_full_name() or obj.assigned_by.username,
                obj.assigned_by.email,
            )
        return format_html('<em>System</em>')
    assigned_by_display.short_description = 'Assigned By'


class UserCreationForm(forms.ModelForm):
    password1 = forms.CharField(
        label='Password',
        widget=forms.PasswordInput
    )
    password2 = forms.CharField(
        label='Password confirmation',
        widget=forms.PasswordInput
    )

    class Meta:
        model = User
        fields = (
            'username',
            'email',
            'first_name',
            'last_name',
            'phone',
        )

    def clean_username(self):
        username = self.cleaned_data.get('username')
        if username:
            username = username.strip().upper()
        return username

    def clean_first_name(self):
        first_name = self.cleaned_data.get('first_name')
        if first_name:
            first_name = ' '.join(
                word.capitalize()
                for word in first_name.strip().split()
            )
        return first_name

    def clean_last_name(self):
        last_name = self.cleaned_data.get('last_name')
        if last_name:
            last_name = ' '.join(
                word.capitalize()
                for word in last_name.strip().split()
            )
        return last_name

    def clean_password2(self):
        pw1 = self.cleaned_data.get('password1')
        pw2 = self.cleaned_data.get('password2')
        if pw1 and pw2 and pw1 != pw2:
            raise forms.ValidationError(
                "Passwords don't match"
            )
        return pw2

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(
            self.cleaned_data['password1']
        )
        # Require password change on first login
        user.must_change_password = True
        if commit:
            user.save()
            self.save_m2m()
        return user


class UserChangeForm(forms.ModelForm):
    password = ReadOnlyPasswordHashField()

    class Meta:
        model = User
        fields = (
            'username',
            'email',
            'first_name',
            'last_name',
            'phone',
            'is_active',
            'is_staff',
            'is_locked',
            'is_superuser',
            'groups',
            'user_permissions',
            'apps',
        )

    def __init__(self, *args, **kwargs):
        request = kwargs.pop('request', None)
        super().__init__(*args, **kwargs)
        # Only superusers may manage Django Groups, Django User permissions,
        # and app access — these all grant/expand what a user can do, so
        # a non-superuser admin should never be able to touch them.
        if request is None or not request.user.is_superuser:
            self.fields.pop('groups', None)
            self.fields.pop('user_permissions', None)
            self.fields.pop('apps', None)

    def clean_password(self):
        return self.initial.get('password')


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    form = UserChangeForm
    add_form = UserCreationForm
    list_display = ('username', 'full_name_display', 'email', 'phone', 'is_active', 'is_staff', 'is_locked', 'date_joined')
    list_display_links = ('username', 'full_name_display')
    list_filter = ('is_active', 'is_staff', 'is_locked', 'date_joined')
    search_fields = ('username', 'email', 'first_name', 'last_name', 'phone')
    ordering = ('last_name', 'first_name')
    readonly_fields = ('id', 'date_joined', 'last_login', 'set_password_button')
    filter_horizontal = ('groups', 'user_permissions', 'apps')
    inlines = [UserRoleInline]
    save_on_top = True
    list_per_page = 50
    list_select_related = False
    empty_value_display = '—'
    fieldsets = (
        (None, {'fields': ('username',)}),
        ('Identity', {'fields': ('id', 'email', 'first_name', 'last_name', 'phone', 'set_password_button')}),
        ('Access', {'fields': ('is_active', 'is_staff', 'is_locked', 'is_superuser', 'groups', 'user_permissions', 'apps')}),
        ('Roles', {'fields': (), 'classes': ('collapse',)}),
        ('Timestamps', {'fields': ('date_joined', 'last_login'), 'classes': ('collapse',)}),
    )
    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'fields': ('username', 'email', 'first_name', 'last_name', 'phone', 'password1', 'password2', 'is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions', 'apps'),
        }),
    )

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path('<path:object_id>/set_password/', self.admin_site.admin_view(self.set_password_view), name='user_set_password'),
        ]
        return custom_urls + urls

    def get_form(self, request, obj=None, **kwargs):
        FormClass = super().get_form(request, obj, **kwargs)

        if not issubclass(FormClass, UserChangeForm):
            # add form (UserCreationForm) doesn't accept `request`
            return FormClass

        class RequestAwareForm(FormClass):
            def __init__(self, *args, **kw):
                kw['request'] = request
                super().__init__(*args, **kw)

        return RequestAwareForm

    def get_fieldsets(self, request, obj=None):
        # Groups, User permissions, and Apps are superuser-only. Strip them
        # from the fieldset for everyone else so the rendered form always
        # matches the fields UserChangeForm actually exposes.
        fieldsets = super().get_fieldsets(request, obj)
        if request.user.is_superuser:
            return fieldsets
        new_fieldsets = []
        for name, opts in fieldsets:
            opts = dict(opts)
            opts['fields'] = tuple(
                f for f in opts.get('fields', ())
                if f not in ('groups', 'user_permissions', 'apps')
            )
            new_fieldsets.append((name, opts))
        return new_fieldsets

    def set_password_view(self, request, object_id):
        if not request.user.is_authenticated:
            return HttpResponseRedirect(reverse('admin:login'))

        user = self.get_object(request, object_id)
        if not user:
            self.message_user(request, 'User not found.', level=messages.ERROR)
            return HttpResponseRedirect(reverse('admin:userManagement_user_changelist'))

        # Only admins who are actually allowed to edit this user may reset
        # their password — this view bypasses the normal form permission
        # checks Django applies to the change form, so it needs its own.
        if not self.has_change_permission(request, user):
            self.message_user(request, "You don't have permission to reset this user's password.", level=messages.ERROR)
            return HttpResponseRedirect(reverse('admin:userManagement_user_changelist'))

        if request.method == 'POST':
            form = SetPasswordForm(user, request.POST)
            if form.is_valid():
                plain_password = form.cleaned_data.get('new_password1')
                try:
                    with transaction.atomic():
                        PasswordHistory.objects.create(user=user, password=user.password)
                        form.save()
                        user.must_change_password = True
                        user.is_locked = False
                        user.save(update_fields=['must_change_password', 'is_locked'])
                        TrustedDevice.revoke_all_for_user(user, reason='admin password reset')
                        TrustAuditLog.objects.create(
                            user=user,
                            event=TrustAuditLog.REVOKED_ALL,
                            detail=f'password reset by admin {request.user.username}',
                        )
                        # Clear failed-login history so the lockout check in
                        # _authenticate_signin_request doesn't immediately
                        # re-lock the account on the user's next signin attempt.
                        LoginAttempt.objects.filter(
                            username=user.username,
                            success=False,
                            failure_reason='invalid_credentials',
                        ).update(failure_reason='invalid_credentials_cleared')
                except Exception:
                    logger.exception('Password reset failed for user=%s (admin=%s)', user.pk, request.user.pk)
                    self.message_user(request, 'Something went wrong while resetting the password. No changes were saved.', level=messages.ERROR)
                    return HttpResponseRedirect(reverse('admin:userManagement_user_change', args=[object_id]))

                try:
                    build_password_reset_message(user, plain_password).send()
                except Exception:
                    logger.exception('Failed to send password reset email to user=%s', user.pk)
                    self.message_user(request, 'Password was reset, but the notification email could not be sent.', level=messages.WARNING)

                self.message_user(request, 'Password set successfully. The user will be required to change it on next login.', level=messages.SUCCESS)
                return HttpResponseRedirect(reverse('admin:userManagement_user_change', args=[object_id]))
            self.message_user(request, 'Failed to set password.', level=messages.ERROR)
        else:
            form = SetPasswordForm(user)

        context = dict(
            self.admin_site.each_context(request),
            title='Set password',
            form=form,
            user=user,
            opts=self.model._meta,
        )
        return render(request, 'admin/user_set_password.html', context)

    def set_password_button(self, obj):
        if not obj:
            return ''
        url = reverse('admin:user_set_password', args=[obj.id])
        return format_html('<a class="button" href="{}">Set password</a>', url)
    set_password_button.short_description = 'Set Password'

    def save_model(self, request, obj, form, change):
        is_new_user = not change and obj._state.adding
        plain_password = None
        if is_new_user and isinstance(form, UserCreationForm):
            plain_password = form.cleaned_data.get('password1')

        # Detect account being locked so we can revoke trusted devices
        being_locked = False
        being_unlocked = False
        original_username = obj.username
        if change and obj.pk:
            original = User.objects.filter(pk=obj.pk).values('username', 'is_locked').first()
            if original:
                being_locked = not original['is_locked'] and obj.is_locked
                being_unlocked = original['is_locked'] and not obj.is_locked
                original_username = original['username']

        super().save_model(request, obj, form, change)

        if being_unlocked:
            LoginAttempt.objects.filter(
                username__in={original_username, obj.username},
                success=False,
                failure_reason='invalid_credentials',
            ).update(failure_reason='invalid_credentials_cleared')

        if is_new_user and plain_password:
            try:
                build_account_creation_message(obj, plain_password).send()
            except Exception:
                logger.exception('Failed to send credentials email to user=%s', obj.pk)

        if being_locked:
            TrustedDevice.revoke_all_for_user(obj, reason='admin locked account')
            TrustAuditLog.objects.create(
                user=obj,
                event=TrustAuditLog.REVOKED_ALL,
                detail=f'account locked by admin {request.user.username}',
            )
            logger.info('Trusted devices revoked: admin locked user=%s', obj.pk)

    def save_formset(self, request, form, formset, change):
        # Ensure UserRole.assigned_by is set to the admin performing the action
        if formset.model == UserRole:
            for form_instance in formset.forms:
                if form_instance.cleaned_data and not form_instance.cleaned_data.get('assigned_by'):
                    form_instance.instance.assigned_by = request.user
        super().save_formset(request, form, formset, change)

    def full_name_display(self, obj):
        return format_html('{}', obj.get_full_name() or obj.username)
    full_name_display.short_description = 'Full Name'


@admin.register(App)
class AppAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'slug', 'url_name', 'is_active', 'order', 'role_count', 'created_at')
    list_filter = ('is_active', 'created_at')
    search_fields = ('name', 'slug', 'description', 'url_name')
    prepopulated_fields = {'slug': ('name',)}
    readonly_fields = ('created_at', 'updated_at')
    ordering = ('order', 'name')
    save_on_top = True
    list_per_page = 50
    empty_value_display = '—'

    def get_queryset(self, request):
        # Annotate the role count once per query instead of running
        # obj.roles.count() per row (N+1 queries on a long app list).
        return super().get_queryset(request).annotate(_role_count=Count('roles', distinct=True))

    def role_count(self, obj):
        return getattr(obj, '_role_count', obj.roles.count())
    role_count.short_description = 'Roles'
    role_count.admin_order_field = '_role_count'


PERMISSION_CATEGORY_VARIANTS = {
    'read': 'info',
    'write': 'success',
    'delete': 'danger',
    'admin': 'purple',
    'system': 'warning',
}


@admin.register(Permission)
class PermissionAdmin(admin.ModelAdmin):
    list_display = ('id', 'code', 'name', 'category_badge', 'role_count', 'created_at_formatted')
    list_filter = ('category', 'created_at')
    search_fields = ('code', 'name', 'description', 'category')
    readonly_fields = ('id', 'created_at')
    ordering = ('-created_at', 'category', 'code')
    date_hierarchy = 'created_at'
    save_on_top = True
    list_per_page = 50
    empty_value_display = '—'

    def category_badge(self, obj):
        variant = PERMISSION_CATEGORY_VARIANTS.get((obj.category or '').lower(), 'muted')
        return render_badge(obj.category or 'Uncategorized', variant)
    category_badge.short_description = 'Category'
    category_badge.admin_order_field = 'category'

    def role_count(self, obj):
        return format_html('<strong>{}</strong> role(s)', obj.roles.count())
    role_count.short_description = 'Used By'

    def created_at_formatted(self, obj):
        return format_html('{}', obj.created_at.strftime('%b %d, %Y'))
    created_at_formatted.short_description = 'Created'
    created_at_formatted.admin_order_field = 'created_at'


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'slug', 'status_badge', 'permission_count_display', 'user_count_display', 'created_at_formatted', 'updated_at_formatted')
    list_filter = ('is_active', 'created_at', 'updated_at')
    search_fields = ('name', 'slug', 'description')
    prepopulated_fields = {'slug': ('name',)}
    readonly_fields = ('created_at', 'updated_at')
    ordering = ('-updated_at', 'name')
    date_hierarchy = 'created_at'
    inlines = [RolePermissionInline]
    actions = ['activate_roles', 'deactivate_roles']
    filter_horizontal = ('apps',)
    save_on_top = True
    list_per_page = 50
    empty_value_display = '—'

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _permission_count=Count('permissions', distinct=True),
            _user_count=Count('users', distinct=True),
        )

    def get_form(self, request, obj=None, **kwargs):
    # Exclude every non-editable model field from the generated form.
    # This prevents fields such as id, created_at and updated_at
    
        exclude = list(kwargs.get('exclude') or [])

        for field in self.model._meta.fields:
            if not field.editable and field.name not in exclude:
                exclude.append(field.name)

        # Non-superusers cannot modify role application access.
        if not request.user.is_superuser and 'apps' not in exclude:
            exclude.append('apps')

        kwargs['exclude'] = exclude

        return super().get_form(request, obj, **kwargs)

    def get_fieldsets(self, request, obj=None):
        fieldsets = super().get_fieldsets(request, obj)
        if request.user.is_superuser:
            return fieldsets
        new_fieldsets = []
        for name, opts in fieldsets:
            opts = dict(opts)
            opts['fields'] = tuple(f for f in opts.get('fields', ()) if f != 'apps')
            new_fieldsets.append((name, opts))
        return new_fieldsets

    def status_badge(self, obj):
        return render_badge('Active', 'success') if obj.is_active else render_badge('Inactive', 'danger')
    status_badge.short_description = 'Status'
    status_badge.admin_order_field = 'is_active'

    def permission_count_display(self, obj):
        count = getattr(obj, '_permission_count', obj.permissions.count())
        return format_html('<strong>{}</strong> permission(s)', count)
    permission_count_display.short_description = 'Permissions'
    permission_count_display.admin_order_field = '_permission_count'

    def user_count_display(self, obj):
        count = getattr(obj, '_user_count', obj.users.count())
        return format_html('<strong>{}</strong> user(s)', count)
    user_count_display.short_description = 'Users'
    user_count_display.admin_order_field = '_user_count'

    def created_at_formatted(self, obj):
        return format_html('{}', obj.created_at.strftime('%b %d, %Y'))
    created_at_formatted.short_description = 'Created'
    created_at_formatted.admin_order_field = 'created_at'

    def updated_at_formatted(self, obj):
        return format_html('{}', obj.updated_at.strftime('%b %d, %Y'))
    updated_at_formatted.short_description = 'Updated'
    updated_at_formatted.admin_order_field = 'updated_at'

    def activate_roles(self, request, queryset):
        updated = queryset.update(is_active=True)
        self.message_user(request, f'{updated} role(s) activated successfully.', messages.SUCCESS)
    activate_roles.short_description = 'Activate selected roles'

    def deactivate_roles(self, request, queryset):
        updated = queryset.update(is_active=False)
        self.message_user(request, f'{updated} role(s) deactivated successfully.', messages.WARNING)
    deactivate_roles.short_description = 'Deactivate selected roles'

    def save_formset(self, request, form, formset, change):
        if formset.model == RolePermission:
            for form_instance in formset.forms:
                if form_instance.cleaned_data and not form_instance.cleaned_data.get('assigned_by'):
                    form_instance.instance.assigned_by = request.user
        super().save_formset(request, form, formset, change)


@admin.register(RolePermission)
class RolePermissionAdmin(admin.ModelAdmin):
    list_display = ('id', 'role_link', 'permission_link', 'assigned_by_link', 'assigned_at_formatted')
    list_filter = ('role', 'assigned_at')
    search_fields = ('role__name', 'permission__code', 'permission__name', 'assigned_by__username')
    autocomplete_fields = ('role', 'permission')
    raw_id_fields = ('assigned_by',)
    readonly_fields = ('id', 'assigned_at')
    ordering = ('-assigned_at',)
    date_hierarchy = 'assigned_at'
    save_on_top = True
    list_per_page = 50
    empty_value_display = '—'

    def get_queryset(self, request):
        # Every row renders role/permission/assigned_by links — without
        # select_related this is a 3N+1 query list page.
        return super().get_queryset(request).select_related('role', 'permission', 'assigned_by')

    def role_link(self, obj):
        url = reverse('admin:userManagement_role_change', args=[obj.role.id])
        return render_link(url, obj.role.name)
    role_link.short_description = 'Role'
    role_link.admin_order_field = 'role__name'

    def permission_link(self, obj):
        url = reverse('admin:userManagement_permission_change', args=[obj.permission.id])
        return format_html('<code>{}</code>', render_link(url, obj.permission.code))
    permission_link.short_description = 'Permission'
    permission_link.admin_order_field = 'permission__code'

    def assigned_by_link(self, obj):
        if obj.assigned_by:
            url = reverse('admin:userManagement_user_change', args=[obj.assigned_by.id])
            return render_link(url, obj.assigned_by.get_full_name() or obj.assigned_by.username)
        return format_html('<em>System</em>')
    assigned_by_link.short_description = 'Assigned By'

    def assigned_at_formatted(self, obj):
        return format_html('{}', obj.assigned_at.strftime('%b %d, %Y %H:%M'))
    assigned_at_formatted.short_description = 'Assigned At'
    assigned_at_formatted.admin_order_field = 'assigned_at'


@admin.register(UserRole)
class UserRoleAdmin(admin.ModelAdmin):
    list_display = ('id', 'user_link', 'role_link', 'assigned_by_link', 'status_badge', 'assigned_at_formatted', 'expires_at_display')
    list_filter = ('role', 'assigned_at', ExpiringRoleFilter)
    search_fields = ('user__username', 'user__email', 'user__first_name', 'user__last_name', 'role__name')
    autocomplete_fields = ('user', 'role')
    raw_id_fields = ('assigned_by',)
    readonly_fields = ('id', 'assigned_at')
    ordering = ('-assigned_at',)
    date_hierarchy = 'assigned_at'
    save_on_top = True
    list_per_page = 50
    empty_value_display = '—'

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('user', 'role', 'assigned_by')

    def save_model(self, request, obj, form, change):
        # When creating via the standalone UserRole admin, set assigned_by to the current user if missing
        if not change and not obj.assigned_by:
            obj.assigned_by = request.user
        super().save_model(request, obj, form, change)

    def user_link(self, obj):
        url = reverse('admin:userManagement_user_change', args=[obj.user.id])
        return format_html('<strong>{}</strong>', render_link(url, obj.user.get_full_name() or obj.user.username))
    user_link.short_description = 'User'
    user_link.admin_order_field = 'user__username'

    def role_link(self, obj):
        url = reverse('admin:userManagement_role_change', args=[obj.role.id])
        return render_link(url, obj.role.name)
    role_link.short_description = 'Role'
    role_link.admin_order_field = 'role__name'

    def assigned_by_link(self, obj):
        if obj.assigned_by:
            url = reverse('admin:userManagement_user_change', args=[obj.assigned_by.id])
            return render_link(url, obj.assigned_by.get_full_name() or obj.assigned_by.username)
        return format_html('<em>System</em>')
    assigned_by_link.short_description = 'Assigned By'

    def status_badge(self, obj):
        if obj.expires_at and obj.expires_at < timezone.now():
            return render_badge('Expired', 'danger')
        return render_badge('Active', 'success')
    status_badge.short_description = 'Status'

    def assigned_at_formatted(self, obj):
        return format_html('{}', obj.assigned_at.strftime('%b %d, %Y %H:%M'))
    assigned_at_formatted.short_description = 'Assigned At'
    assigned_at_formatted.admin_order_field = 'assigned_at'

    def expires_at_display(self, obj):
        if obj.expires_at:
            return format_html('{}', obj.expires_at.strftime('%b %d, %Y'))
        return format_html('<em>Permanent</em>')
    expires_at_display.short_description = 'Expires'
    expires_at_display.admin_order_field = 'expires_at'


@admin.register(LoginAttempt)
class LoginAttemptAdmin(admin.ModelAdmin):
    """Read-only audit log of sign-in attempts. Never editable, only
    superusers may prune it, so the trail stays trustworthy."""

    list_display = ('username', 'ip_address', 'success', 'failure_reason', 'locked_badge', 'locked_reason', 'attempted_at')
    list_filter = ('success', 'is_locked', 'attempted_at')
    search_fields = ('username', 'ip_address', 'failure_reason', 'locked_reason')
    readonly_fields = ('username', 'ip_address', 'user_agent', 'path', 'success', 'failure_reason', 'is_locked', 'locked_reason', 'attempted_at')
    ordering = ('-attempted_at',)
    date_hierarchy = 'attempted_at'
    list_per_page = 50
    empty_value_display = '—'

    def locked_badge(self, obj):
        return render_badge('Locked', 'danger') if obj.is_locked else '—'
    locked_badge.short_description = 'Locked'
    locked_badge.admin_order_field = 'is_locked'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(PasswordHistory)
class PasswordHistoryAdmin(admin.ModelAdmin):
    """Read-only record of past password hashes, kept only to enforce
    'no password reuse'. Never editable; deletion is superuser-only."""

    list_display = ('id', 'user_link', 'created_at')
    list_filter = ('created_at',)
    search_fields = ('user__username', 'user__email', 'user__first_name', 'user__last_name')
    readonly_fields = ('id', 'user', 'password', 'created_at')
    ordering = ('-created_at',)
    date_hierarchy = 'created_at'
    list_per_page = 50
    empty_value_display = '—'

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('user')

    def user_link(self, obj):
        url = reverse('admin:userManagement_user_change', args=[obj.user.id])
        return render_link(url, obj.user.get_full_name() or obj.user.username)
    user_link.short_description = 'User'
    user_link.admin_order_field = 'user__username'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(MFAToken)
class MFATokenAdmin(admin.ModelAdmin):
    """Read-only record of issued MFA codes."""

    list_display = ('id', 'user_link', 'code', 'used', 'valid_badge', 'created_at')
    list_filter = ('used', 'created_at')
    search_fields = ('user__username', 'user__email', 'code')
    readonly_fields = ('id', 'user', 'code', 'created_at', 'used')
    ordering = ('-created_at',)
    date_hierarchy = 'created_at'
    list_per_page = 50
    empty_value_display = '—'

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('user')

    def user_link(self, obj):
        url = reverse('admin:userManagement_user_change', args=[obj.user.id])
        return render_link(url, obj.user.get_full_name() or obj.user.username)
    user_link.short_description = 'User'
    user_link.admin_order_field = 'user__username'

    def valid_badge(self, obj):
        return render_badge('Valid', 'success') if obj.is_valid() else render_badge('Expired', 'danger')
    valid_badge.short_description = 'Status'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(MFAResendAttempt)
class MFAResendAttemptAdmin(admin.ModelAdmin):
    """Read-only record of MFA code resend attempts (rate-limit audit trail)."""

    list_display = ('id', 'user_link', 'attempt_number', 'created_at')
    list_filter = ('attempt_number', 'created_at')
    search_fields = ('user__username', 'user__email')
    readonly_fields = ('id', 'user', 'attempt_number', 'created_at')
    ordering = ('-created_at',)
    date_hierarchy = 'created_at'
    list_per_page = 50
    empty_value_display = '—'

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('user')

    def user_link(self, obj):
        url = reverse('admin:userManagement_user_change', args=[obj.user.id])
        return render_link(url, obj.user.get_full_name() or obj.user.username)
    user_link.short_description = 'User'
    user_link.admin_order_field = 'user__username'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser


@admin.register(TrustedDevice)
class TrustedDeviceAdmin(admin.ModelAdmin):
    """Devices a user has chosen to trust past MFA. Read-only except for
    the bulk 'revoke' action; deletion is superuser-only."""

    list_display = ('id', 'user_link', 'ip_address', 'valid_badge', 'created_at', 'expires_at', 'is_revoked')
    list_filter = ('is_revoked', 'created_at')
    search_fields = ('user__username', 'user__email', 'ip_address', 'user_agent')
    readonly_fields = ('id', 'user', 'token_hash', 'user_agent', 'ip_address', 'created_at', 'expires_at', 'is_revoked')
    ordering = ('-created_at',)
    date_hierarchy = 'created_at'
    actions = ['revoke_selected']
    list_per_page = 50
    empty_value_display = '—'

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('user')

    def user_link(self, obj):
        url = reverse('admin:userManagement_user_change', args=[obj.user.id])
        return render_link(url, obj.user.get_full_name() or obj.user.username)
    user_link.short_description = 'User'
    user_link.admin_order_field = 'user__username'

    def valid_badge(self, obj):
        return render_badge('Trusted', 'success') if obj.is_valid() else render_badge('Revoked/Expired', 'danger')
    valid_badge.short_description = 'Status'

    def revoke_selected(self, request, queryset):
        updated = 0
        for device in queryset.filter(is_revoked=False):
            device.is_revoked = True
            device.save(update_fields=['is_revoked'])
            TrustAuditLog.objects.create(
                user=device.user,
                event=TrustAuditLog.REVOKED_ALL,
                detail=f'device revoked by admin {request.user.username} (admin action)',
            )
            updated += 1
        self.message_user(request, f'{updated} trusted device(s) revoked.', messages.SUCCESS)
    revoke_selected.short_description = 'Revoke selected trusted devices'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return request.user.is_superuser
