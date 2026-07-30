import logging
from email.mime.image import MIMEImage
from pathlib import Path

from django.conf import settings
from django.contrib import admin, messages
from django.core.mail import EmailMultiAlternatives
from django.urls import reverse, path
from django.http import HttpResponseRedirect
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.html import format_html, strip_tags
from django import forms
from django.contrib.auth.forms import ReadOnlyPasswordHashField, SetPasswordForm
from django.contrib.auth.hashers import check_password
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from email.utils import formataddr, make_msgid

logger = logging.getLogger(__name__)

from .models import User, PasswordHistory
from .modelsComponents.app import App
from .modelsComponents.permission import Permission
from .modelsComponents.roles import Role, RolePermission
from .modelsComponents.userRole import UserRole
from .modelsComponents.Audit import LoginAttempt, MFAToken, MFAResendAttempt, TrustedDevice, TrustAuditLog


admin.site.site_header = 'VFM Suite Administration'
admin.site.site_title = 'VFM Suite Administration'
admin.site.index_title = 'Administration'
admin.site.site_url = '/'


class NoReuseSetPasswordForm(SetPasswordForm):
    """SetPasswordForm that rejects the user's last used password."""

    def clean(self):
        cleaned_data = super().clean()
        password = cleaned_data.get('new_password1')
        if password:
            last = PasswordHistory.objects.filter(user=self.user).first()
            if last and check_password(password, last.password):
                self.add_error('new_password1', forms.ValidationError(
                    "You cannot reuse the last password. Please choose a different one."
                ))
        return cleaned_data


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
    raw_id_fields = ('role',)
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
    raw_id_fields = ('permission',)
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


def _get_account_creation_from_email():
    sender_email = getattr(settings, 'DEFAULT_FROM_EMAIL', '') or getattr(settings, 'SERVER_EMAIL', '') or 'noreply@visionfund.org'
    sender_name = getattr(settings, 'EMAIL_SENDER_NAME', '') or 'VFM Suite'
    return formataddr((sender_name, sender_email)) if sender_name and sender_email else sender_email


def _get_account_creation_reply_to():
    reply_to = (getattr(settings, 'EMAIL_REPLY_TO', '') or '').strip()
    return [reply_to] if reply_to else None


def _build_account_creation_message(user, password):
    template = 'emails/userManagement/account_created.html'
    context = {
        'user_name': user.get_full_name() or user.username,
        'username': user.username,
        'temporary_password': password,
    }
    html_body = render_to_string(template, context)
    text_body = strip_tags(html_body)
    message = EmailMultiAlternatives(
        subject='Your VFM Suite account has been created',
        body=text_body,
        from_email=_get_account_creation_from_email(),
        to=[user.email],
        reply_to=_get_account_creation_reply_to(),
        headers={
            'Message-ID': make_msgid(domain=getattr(settings, 'EMAIL_MESSAGE_ID_DOMAIN', 'localhost') or 'localhost'),
            'X-VFM-Notification': 'user-creation',
            'Auto-Submitted': 'auto-generated',
        },
    )
    message.attach_alternative(html_body, 'text/html')

    for cid_name, relative_path in [
        ('vfm_logo', Path(settings.BASE_DIR) / 'staticfiles' / 'vfmBatchProcessing' / 'assets' / 'email' / 'logo.png'),
        ('vfm_wordvision', Path(settings.BASE_DIR) / 'staticfiles' / 'vfmBatchProcessing' / 'assets' / 'email' / 'visionfund_wordvision.png'),
    ]:
        if not relative_path.exists():
            continue
        with relative_path.open('rb') as image_file:
            mime_image = MIMEImage(image_file.read())
        mime_image.add_header('Content-ID', f'<{cid_name}>')
        mime_image.add_header('Content-Disposition', 'inline', filename=relative_path.name)
        message.attach(mime_image)

    return message


class UserCreationForm(forms.ModelForm):
    password1 = forms.CharField(label='Password', widget=forms.PasswordInput)
    password2 = forms.CharField(label='Password confirmation', widget=forms.PasswordInput)

    class Meta:
        model = User
        fields = ('username', 'email', 'first_name', 'last_name', 'phone')

    def clean_password2(self):
        pw1 = self.cleaned_data.get('password1')
        pw2 = self.cleaned_data.get('password2')
        if pw1 and pw2 and pw1 != pw2:
            raise forms.ValidationError("Passwords don't match")
        return pw2

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data['password1'])
        user.must_change_password = True
        if commit:
            user.save()
            self.save_m2m()
            if user.email:
                try:
                    message = _build_account_creation_message(user, self.cleaned_data['password1'])
                    message.send()
                except Exception:
                    logger.exception('Failed to send credentials email to user=%s', getattr(user, 'id', None))
        return user


class UserChangeForm(forms.ModelForm):
    password = ReadOnlyPasswordHashField()

    class Meta:
        model = User
        fields = ('username', 'email', 'first_name', 'last_name', 'phone', 'is_active', 'is_staff', 'is_locked', 'is_superuser', 'groups', 'user_permissions', 'apps')

    def clean_password(self):
        return self.initial.get('password')


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    form = UserChangeForm
    add_form = UserCreationForm
    list_display = ('username', 'full_name_display', 'email', 'phone', 'is_active', 'is_staff', 'is_locked', 'date_joined')
    list_filter = ('is_active', 'is_staff', 'is_locked', 'date_joined')
    search_fields = ('username', 'email', 'first_name', 'last_name', 'phone')
    ordering = ('last_name', 'first_name')
    readonly_fields = ('id', 'date_joined', 'last_login', 'set_password_button')
    filter_horizontal = ('groups', 'user_permissions', 'apps')
    inlines = [UserRoleInline]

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

    def set_password_button(self, obj):
        if not obj:
            return ''
        url = reverse('admin:user_set_password', args=[obj.id])
        return format_html('<a class="button" href="{}">Set password</a>', url)
    set_password_button.short_description = 'Set Password'

    def save_model(self, request, obj, form, change):
        is_new_user = not change and obj.pk is None
        # Detect account being locked so we can revoke trusted devices
        being_locked = False
        if change and obj.pk:
            original = User.objects.filter(pk=obj.pk).values('is_locked').first()
            if original and not original['is_locked'] and obj.is_locked:
                being_locked = True

        super().save_model(request, obj, form, change)

        if being_locked:
            TrustedDevice.revoke_all_for_user(obj, reason='admin locked account')
            TrustAuditLog.objects.create(
                user=obj,
                event=TrustAuditLog.REVOKED_ALL,
                detail=f'account locked by admin {request.user.username}',
            )
            logger.info('Trusted devices revoked: admin locked user=%s', obj.pk)

        # Send welcome email for brand-new users created via the admin
        if is_new_user and getattr(obj, 'email', None):
            password = (getattr(form, 'cleaned_data', {}) or {}).get('password1') or ''
            if password:
                try:
                    message = _build_account_creation_message(obj, password)
                    message.send()
                except Exception:
                    logger.exception('Failed to send credentials email to user=%s', getattr(obj, 'id', None))
        user = self.get_object(request, object_id)
        if not user:
            self.message_user(request, 'User not found.', level=messages.ERROR)
            return HttpResponseRedirect(reverse('admin:userManagement_user_changelist'))

        if request.method == 'POST':
            form = NoReuseSetPasswordForm(user, request.POST)
            if form.is_valid():
                try:
                    # Record current password to history before overwriting it
                    try:
                        PasswordHistory.objects.create(user=user, password=user.password)
                    except Exception:
                        pass  # table may not exist yet if migration is pending
                    form.save()
                    user.must_change_password = True
                    user.is_locked = False
                    user.save(update_fields=['must_change_password', 'is_locked'])
                    # Revoke all trusted devices when an admin resets the password
                    TrustedDevice.revoke_all_for_user(user, reason='admin password reset')
                    TrustAuditLog.objects.create(
                        user=user,
                        event=TrustAuditLog.REVOKED_ALL,
                        detail=f'password reset by admin {request.user.username}',
                    )
                    self.message_user(request, 'Password set successfully. The user will be required to change it on next login.', level=messages.SUCCESS)
                    return HttpResponseRedirect(reverse('admin:userManagement_user_change', args=[object_id]))
                except Exception as e:
                    self.message_user(request, f'Failed to set password: {e}', level=messages.ERROR)
        else:
            form = NoReuseSetPasswordForm(user)

        context = dict(
            self.admin_site.each_context(request),
            title='Set password',
            form=form,
            user=user,
            opts=self.model._meta,
        )
        from django.shortcuts import render

        return render(request, 'admin/user_set_password.html', context)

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
    readonly_fields = ('id', 'created_at', 'updated_at')
    ordering = ('order', 'name')

    def role_count(self, obj):
        return obj.roles.count()
    role_count.short_description = 'Roles'


@admin.register(Permission)
class PermissionAdmin(admin.ModelAdmin):
    list_display = ('id', 'code', 'name', 'category_badge', 'role_count', 'created_at_formatted')
    list_filter = ('category', 'created_at')
    search_fields = ('code', 'name', 'description', 'category')
    readonly_fields = ('id', 'created_at')
    ordering = ('-created_at', 'category', 'code')
    date_hierarchy = 'created_at'

    def category_badge(self, obj):
        colors = {
            'read': '#0dcaf0',
            'write': '#198754',
            'delete': '#dc3545',
            'admin': '#6f42c1',
            'system': '#fd7e14',
        }
        color = colors.get((obj.category or '').lower(), '#6c757d')
        return format_html(
            '<span style="background-color: {}; color: white; padding: 3px 8px; border-radius: 3px; font-weight: bold;">{}</span>',
            color,
            obj.category,
        )
    category_badge.short_description = 'Category'

    def role_count(self, obj):
        return format_html('<strong>{}</strong> role(s)', obj.roles.count())
    role_count.short_description = 'Used By'

    def created_at_formatted(self, obj):
        return format_html('{}', obj.created_at.strftime('%b %d, %Y'))
    created_at_formatted.short_description = 'Created'


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'slug', 'status_badge', 'permission_count_display', 'user_count_display', 'created_at_formatted', 'updated_at_formatted')
    list_filter = ('is_active', 'created_at', 'updated_at')
    search_fields = ('name', 'slug', 'description')
    prepopulated_fields = {'slug': ('name',)}
    readonly_fields = ('id', 'created_at', 'updated_at')
    ordering = ('-updated_at', 'name')
    date_hierarchy = 'created_at'
    inlines = [RolePermissionInline]
    actions = ['activate_roles', 'deactivate_roles']
    filter_horizontal = ('apps',)

    def status_badge(self, obj):
        if obj.is_active:
            return format_html('<span style="background-color: #198754; color: white; padding: 4px 10px; border-radius: 3px; font-weight: bold;">Active</span>')
        return format_html('<span style="background-color: #dc3545; color: white; padding: 4px 10px; border-radius: 3px; font-weight: bold;">Inactive</span>')
    status_badge.short_description = 'Status'

    def permission_count_display(self, obj):
        return format_html('<strong>{}</strong> permission(s)', obj.permissions.count())
    permission_count_display.short_description = 'Permissions'

    def user_count_display(self, obj):
        return format_html('<strong>{}</strong> user(s)', obj.users.count())
    user_count_display.short_description = 'Users'

    def created_at_formatted(self, obj):
        return format_html('{}', obj.created_at.strftime('%b %d, %Y'))
    created_at_formatted.short_description = 'Created'

    def updated_at_formatted(self, obj):
        return format_html('{}', obj.updated_at.strftime('%b %d, %Y'))
    updated_at_formatted.short_description = 'Updated'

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
    raw_id_fields = ('role', 'permission')
    readonly_fields = ('id', 'assigned_at')
    ordering = ('-assigned_at',)
    date_hierarchy = 'assigned_at'

    def role_link(self, obj):
        url = reverse('admin:userManagement_role_change', args=[obj.role.id])
        return format_html('<a href="{}">{}</a>', url, obj.role.name)
    role_link.short_description = 'Role'

    def permission_link(self, obj):
        url = reverse('admin:userManagement_permission_change', args=[obj.permission.id])
        return format_html('<code><a href="{}">{}</a></code>', url, obj.permission.code)
    permission_link.short_description = 'Permission'

    def assigned_by_link(self, obj):
        if obj.assigned_by:
            url = reverse('admin:userManagement_user_change', args=[obj.assigned_by.id])
            return format_html('<a href="{}">{}</a>', url, obj.assigned_by.get_full_name() or obj.assigned_by.username)
        return format_html('<em>System</em>')
    assigned_by_link.short_description = 'Assigned By'

    def assigned_at_formatted(self, obj):
        return format_html('{}', obj.assigned_at.strftime('%b %d, %Y %H:%M'))
    assigned_at_formatted.short_description = 'Assigned At'


@admin.register(UserRole)
class UserRoleAdmin(admin.ModelAdmin):
    list_display = ('id', 'user_link', 'role_link', 'assigned_by_link', 'status_badge', 'assigned_at_formatted', 'expires_at_display')
    list_filter = ('role', 'assigned_at', ExpiringRoleFilter)
    search_fields = ('user__username', 'user__email', 'user__first_name', 'user__last_name', 'role__name')
    raw_id_fields = ('user', 'role', 'assigned_by')
    readonly_fields = ('id', 'assigned_at')
    ordering = ('-assigned_at',)
    date_hierarchy = 'assigned_at'

    def save_model(self, request, obj, form, change):
        # When creating via the standalone UserRole admin, set assigned_by to the current user if missing
        if not change and not obj.assigned_by:
            obj.assigned_by = request.user
        super().save_model(request, obj, form, change)

    def user_link(self, obj):
        url = reverse('admin:userManagement_user_change', args=[obj.user.id])
        return format_html('<strong><a href="{}">{}</a></strong>', url, obj.user.get_full_name() or obj.user.username)
    user_link.short_description = 'User'

    def role_link(self, obj):
        url = reverse('admin:userManagement_role_change', args=[obj.role.id])
        return format_html('<a href="{}">{}</a>', url, obj.role.name)
    role_link.short_description = 'Role'

    def assigned_by_link(self, obj):
        if obj.assigned_by:
            url = reverse('admin:userManagement_user_change', args=[obj.assigned_by.id])
            return format_html('<a href="{}">{}</a>', url, obj.assigned_by.get_full_name() or obj.assigned_by.username)
        return format_html('<em>System</em>')
    assigned_by_link.short_description = 'Assigned By'

    def status_badge(self, obj):
        if obj.expires_at and obj.expires_at < timezone.now():
            return format_html('<span style="background-color: #dc3545; color: white; padding: 4px 10px; border-radius: 3px; font-weight: bold;">Expired</span>')
        return format_html('<span style="background-color: #198754; color: white; padding: 4px 10px; border-radius: 3px; font-weight: bold;">Active</span>')
    status_badge.short_description = 'Status'

    def assigned_at_formatted(self, obj):
        return format_html('{}', obj.assigned_at.strftime('%b %d, %Y %H:%M'))
    assigned_at_formatted.short_description = 'Assigned At'

    def expires_at_display(self, obj):
        if obj.expires_at:
            return format_html('{}', obj.expires_at.strftime('%b %d, %Y'))
        return format_html('<em>Permanent</em>')
    expires_at_display.short_description = 'Expires'


@admin.register(LoginAttempt)
class LoginAttemptAdmin(admin.ModelAdmin):
    list_display = ('username', 'ip_address', 'success', 'failure_reason', 'locked_badge', 'locked_reason', 'attempted_at')
    list_filter = ('success', 'is_locked', 'attempted_at')
    search_fields = ('username', 'ip_address', 'failure_reason', 'locked_reason')
    readonly_fields = ('username', 'ip_address', 'user_agent', 'path', 'success', 'failure_reason', 'is_locked', 'locked_reason', 'attempted_at')
    ordering = ('-attempted_at',)
    date_hierarchy = 'attempted_at'

    def locked_badge(self, obj):
        if obj.is_locked:
            return format_html('<span style="background-color: #dc3545; color: white; padding: 3px 8px; border-radius: 3px; font-weight: bold;">Locked</span>')
        return format_html('<span style="color: #6c757d;">—</span>')
    locked_badge.short_description = 'Locked'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(PasswordHistory)
class PasswordHistoryAdmin(admin.ModelAdmin):
    list_display = ('id', 'user_link', 'created_at')
    list_filter = ('created_at',)
    search_fields = ('user__username', 'user__email', 'user__first_name', 'user__last_name')
    readonly_fields = ('id', 'user', 'password', 'created_at')
    ordering = ('-created_at',)
    date_hierarchy = 'created_at'

    def user_link(self, obj):
        url = reverse('admin:userManagement_user_change', args=[obj.user.id])
        return format_html('<a href="{}">{}</a>', url, obj.user.get_full_name() or obj.user.username)
    user_link.short_description = 'User'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(MFAToken)
class MFATokenAdmin(admin.ModelAdmin):
    list_display = ('id', 'user_link', 'code', 'used', 'valid_badge', 'created_at')
    list_filter = ('used', 'created_at')
    search_fields = ('user__username', 'user__email', 'code')
    readonly_fields = ('id', 'user', 'code', 'created_at', 'used')
    ordering = ('-created_at',)
    date_hierarchy = 'created_at'

    def user_link(self, obj):
        url = reverse('admin:userManagement_user_change', args=[obj.user.id])
        return format_html('<a href="{}">{}</a>', url, obj.user.get_full_name() or obj.user.username)
    user_link.short_description = 'User'

    def valid_badge(self, obj):
        if obj.is_valid():
            return format_html('<span style="background-color:#198754;color:white;padding:3px 8px;border-radius:3px;font-weight:bold;">Valid</span>')
        return format_html('<span style="background-color:#dc3545;color:white;padding:3px 8px;border-radius:3px;font-weight:bold;">Expired</span>')
    valid_badge.short_description = 'Status'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(MFAResendAttempt)
class MFAResendAttemptAdmin(admin.ModelAdmin):
    list_display = ('id', 'user_link', 'attempt_number', 'created_at')
    list_filter = ('attempt_number', 'created_at')
    search_fields = ('user__username', 'user__email')
    readonly_fields = ('id', 'user', 'attempt_number', 'created_at')
    ordering = ('-created_at',)
    date_hierarchy = 'created_at'

    def user_link(self, obj):
        url = reverse('admin:userManagement_user_change', args=[obj.user.id])
        return format_html('<a href="{}">{}</a>', url, obj.user.get_full_name() or obj.user.username)
    user_link.short_description = 'User'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(TrustedDevice)
class TrustedDeviceAdmin(admin.ModelAdmin):
    list_display = ('id', 'user_link', 'ip_address', 'valid_badge', 'created_at', 'expires_at', 'is_revoked')
    list_filter = ('is_revoked', 'created_at')
    search_fields = ('user__username', 'user__email', 'ip_address', 'user_agent')
    readonly_fields = ('id', 'user', 'token_hash', 'user_agent', 'ip_address', 'created_at', 'expires_at', 'is_revoked')
    ordering = ('-created_at',)
    date_hierarchy = 'created_at'
    actions = ['revoke_selected']

    def user_link(self, obj):
        url = reverse('admin:userManagement_user_change', args=[obj.user.id])
        return format_html('<a href="{}">{}</a>', url, obj.user.get_full_name() or obj.user.username)
    user_link.short_description = 'User'

    def valid_badge(self, obj):
        if obj.is_valid():
            return format_html('<span style="background-color:#198754;color:white;padding:3px 8px;border-radius:3px;font-weight:bold;">Trusted</span>')
        return format_html('<span style="background-color:#dc3545;color:white;padding:3px 8px;border-radius:3px;font-weight:bold;">Revoked/Expired</span>')
    valid_badge.short_description = 'Status'

    def revoke_selected(self, request, queryset):
        updated = queryset.filter(is_revoked=False).update(is_revoked=True)
        self.message_user(request, f'{updated} trusted device(s) revoked.', messages.SUCCESS)
    revoke_selected.short_description = 'Revoke selected trusted devices'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
