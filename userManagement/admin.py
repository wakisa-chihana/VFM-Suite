from django.contrib import admin, messages
from django.contrib.auth.models import Group
from django.db.models import Count, Q
from django.utils import timezone
from django.utils.html import format_html
from django.urls import reverse
from django.utils.safestring import mark_safe

from .models import User
from .modelsComponents.app import App
from .modelsComponents.permission import Permission
from .modelsComponents.roles import Role, RolePermission
from .modelsComponents.userRole import UserRole


# =========================================================
# CUSTOM FILTERS
# =========================================================

class ActivePermissionFilter(admin.SimpleListFilter):
    title = 'Permission Status'
    parameter_name = 'active'

    def lookups(self, request, model_admin):
        return (
            ('active', 'Active'),
            ('all', 'All'),
        )

    def queryset(self, request, queryset):
        if self.value() == 'active':
            return queryset
        return queryset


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
        elif self.value() == 'active':
            return queryset.filter(Q(expires_at__gte=now) | Q(expires_at__isnull=True))
        elif self.value() == 'expiring_soon':
            future = now + timezone.timedelta(days=30)
            return queryset.filter(expires_at__range=[now, future])
        return queryset


# =========================================================
# PERMISSION ADMIN - Professional Configuration
# =========================================================


@admin.register(App)
class AppAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'slug', 'url_name', 'is_active', 'order', 'role_count', 'created_at')
    list_filter = ('is_active', 'created_at')
    search_fields = ('name', 'slug', 'description', 'url_name')
    prepopulated_fields = {'slug': ('name',)}
    readonly_fields = ('id', 'created_at', 'updated_at')
    ordering = ('order', 'name')
    list_per_page = 50

    fieldsets = (
        ('Basic Information', {
            'fields': ('id', 'name', 'slug', 'description')
        }),
        ('Presentation', {
            'fields': ('icon', 'url_name', 'color_from', 'color_to')
        }),
        ('Display', {
            'fields': ('is_active', 'order')
        }),
        ('Timestamps', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )

    def role_count(self, obj):
        return obj.roles.count()
    role_count.short_description = 'Roles'

@admin.register(Permission)
class PermissionAdmin(admin.ModelAdmin):
    list_display = ('id', 'code_link', 'name', 'category_badge', 'description_short', 'role_count', 'created_at_formatted')
    list_filter = ('category', 'created_at')
    search_fields = ('code', 'name', 'description', 'category')
    readonly_fields = ('id', 'created_at', 'permission_preview')
    list_per_page = 50
    ordering = ('-created_at', 'category', 'code')
    date_hierarchy = 'created_at'
    
    fieldsets = (
        ('Core Information', {
            'fields': ('id', 'code', 'name'),
            'description': 'Unique identifier and human-readable name for this permission'
        }),
        ('Classification', {
            'fields': ('category',),
        }),
        ('Details', {
            'fields': ('description',),
        }),
        ('Metadata', {
            'fields': ('created_at',),
            'classes': ('collapse',)
        }),
    )

    def code_link(self, obj):
        return format_html(
            '<strong style="color: #E66239;">{}</strong>',
            obj.code
        )
    code_link.short_description = 'Code'
    code_link.admin_order_field = 'code'

    def category_badge(self, obj):
        colors = {
            'read': '#0dcaf0',
            'write': '#198754',
            'delete': '#dc3545',
            'admin': '#6f42c1',
            'system': '#fd7e14'
        }
        color = colors.get(obj.category.lower(), '#6c757d')
        return format_html(
            '<span style="background-color: {}; color: white; padding: 3px 8px; border-radius: 3px; font-weight: bold;">{}</span>',
            color, obj.category
        )
    category_badge.short_description = 'Category'
    category_badge.admin_order_field = 'category'

    def description_short(self, obj):
        if obj.description:
            return obj.description[:50] + '...' if len(obj.description) > 50 else obj.description
        return '-'
    description_short.short_description = 'Description'

    def role_count(self, obj):
        count = obj.roles.count()
        return format_html('<strong>{}</strong> role(s)', count)
    role_count.short_description = 'Used By'

    def created_at_formatted(self, obj):
        return obj.created_at.strftime('%b %d, %Y')
    created_at_formatted.short_description = 'Created'
    created_at_formatted.admin_order_field = 'created_at'

    def permission_preview(self, obj):
        return format_html(
            '<div style="background: #f8f9fa; padding: 10px; border-radius: 4px;">'
            '<strong>Code:</strong> <code>{}</code><br>'
            '<strong>Category:</strong> {}<br>'
            '<strong>Description:</strong> {}<br>'
            '<strong>Used in:</strong> {} role(s)'
            '</div>',
            obj.code, obj.category, obj.description or '<em>None</em>', obj.roles.count()
        )
    permission_preview.short_description = 'Permission Preview'


# =========================================================
# ROLE PERMISSION INLINE - Advanced
# =========================================================

class RolePermissionInline(admin.TabularInline):
    model = RolePermission
    extra = 1
    raw_id_fields = ('permission',)
    readonly_fields = ('id', 'assigned_at', 'assigned_by_link')
    fields = ('permission', 'assigned_by_link', 'assigned_at')
    ordering = ('-assigned_at',)
    can_delete = True

    def assigned_by_link(self, obj):
        if obj.assigned_by:
            return format_html(
                '<strong>{}</strong> <span style="color: #6c757d;">({})</span>',
                obj.assigned_by.get_full_name() or obj.assigned_by.username,
                obj.assigned_by.email
            )
        return format_html('<em>System</em>')
    assigned_by_link.short_description = 'Assigned By'


# =========================================================
# ROLE ADMIN - Professional Configuration
# =========================================================

@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'slug', 'status_badge', 'description_short', 'permission_count_display', 'user_count_display', 'created_at_formatted', 'updated_at_formatted')
    list_filter = ('is_active', 'created_at', 'updated_at')
    search_fields = ('name', 'slug', 'description')
    prepopulated_fields = {'slug': ('name',)}
    readonly_fields = ('id', 'created_at', 'updated_at', 'role_statistics')
    list_per_page = 50
    ordering = ('-updated_at', 'name')
    date_hierarchy = 'created_at'
    inlines = [RolePermissionInline]
    actions = ['activate_roles', 'deactivate_roles']
    filter_horizontal = ('apps',)

    fieldsets = (
        ('Basic Information', {
            'fields': ('id', 'name', 'slug'),
            'description': 'Core role information and unique identifier'
        }),
        ('Details', {
            'fields': ('description', 'is_active', 'apps'),
        }),
        ('Statistics', {
            'fields': ('role_statistics',),
            'classes': ('collapse',)
        }),
        ('Timestamps', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )

    def description_short(self, obj):
        if obj.description:
            return obj.description[:50] + '...' if len(obj.description) > 50 else obj.description
        return '-'
    description_short.short_description = 'Description'

    def updated_at_formatted(self, obj):
        return obj.updated_at.strftime('%b %d, %Y')
    updated_at_formatted.short_description = 'Updated'
    updated_at_formatted.admin_order_field = 'updated_at'

    def status_badge(self, obj):
        if obj.is_active:
            return format_html(
                '<span style="background-color: #198754; color: white; padding: 4px 10px; border-radius: 3px; font-weight: bold;">Active</span>'
            )
        return format_html(
            '<span style="background-color: #dc3545; color: white; padding: 4px 10px; border-radius: 3px; font-weight: bold;">Inactive</span>'
        )
    status_badge.short_description = 'Status'

    def permission_count_display(self, obj):
        count = obj.permissions.count()
        return format_html('<strong>{}</strong> permission(s)', count)
    permission_count_display.short_description = 'Permissions'

    def user_count_display(self, obj):
        count = obj.users.count()
        return format_html('<strong>{}</strong> user(s)', count)
    user_count_display.short_description = 'Users'

    def created_at_formatted(self, obj):
        return obj.created_at.strftime('%b %d, %Y')
    created_at_formatted.short_description = 'Created'
    created_at_formatted.admin_order_field = 'created_at'

    def role_statistics(self, obj):
        perm_count = obj.permissions.count()
        user_count = obj.users.count()
        return format_html(
            '<div style="background: #f8f9fa; padding: 15px; border-radius: 4px;">'
            '<table style="width: 100%;">'
            '<tr><td><strong>Total Permissions:</strong></td><td style="text-align: right;"><strong>{}</strong></td></tr>'
            '<tr><td><strong>Assigned Users:</strong></td><td style="text-align: right;"><strong>{}</strong></td></tr>'
            '<tr><td><strong>Status:</strong></td><td style="text-align: right;"><strong>{}</strong></td></tr>'
            '</table></div>',
            perm_count, user_count, 'Active' if obj.is_active else 'Inactive'
        )
    role_statistics.short_description = 'Role Statistics'

    def activate_roles(self, request, queryset):
        updated = queryset.update(is_active=True)
        self.message_user(request, f'{updated} role(s) activated successfully.', messages.SUCCESS)
    activate_roles.short_description = 'Activate selected roles'

    def deactivate_roles(self, request, queryset):
        updated = queryset.update(is_active=False)
        self.message_user(request, f'{updated} role(s) deactivated successfully.', messages.WARNING)
    deactivate_roles.short_description = 'Deactivate selected roles'

    def save_formset(self, request, form, formset, change):
        """
        Automatically set 'assigned_by' to the currently logged-in user
        for new permission assignments in the inline RolePermissionInline form.
        """
        if formset.model == RolePermission:
            for form_instance in formset.forms:
                if form_instance.cleaned_data and not form_instance.cleaned_data.get('assigned_by'):
                    form_instance.instance.assigned_by = request.user
        super().save_formset(request, form, formset, change)


# =========================================================
# ROLE PERMISSION ADMIN - Professional Configuration
# =========================================================

@admin.register(RolePermission)
class RolePermissionAdmin(admin.ModelAdmin):
    list_display = ('id', 'role_link', 'permission_link', 'permission_name', 'permission_category', 'assigned_by_link', 'assigned_at_formatted')
    list_filter = ('role', 'assigned_at')
    search_fields = ('role__name', 'permission__code', 'permission__name', 'assigned_by__username')
    raw_id_fields = ('role', 'permission')
    readonly_fields = ('id', 'assigned_at', 'assigned_by_display', 'relationship_preview')
    list_per_page = 100
    ordering = ('-assigned_at',)
    date_hierarchy = 'assigned_at'

    fieldsets = (
        ('Relationship', {
            'fields': ('id', 'role', 'permission'),
            'description': 'Define which permission belongs to which role'
        }),
        ('Audit Trail', {
            'fields': ('assigned_by_display', 'assigned_at'),
        }),
        ('Preview', {
            'fields': ('relationship_preview',),
            'classes': ('collapse',)
        }),
    )

    def role_link(self, obj):
        url = reverse('admin:userManagement_role_change', args=[obj.role.id])
        return format_html('<strong><a href="{}">{}</a></strong>', url, obj.role.name)
    role_link.short_description = 'Role'
    role_link.admin_order_field = 'role__name'

    def permission_link(self, obj):
        url = reverse('admin:userManagement_permission_change', args=[obj.permission.id])
        return format_html('<code><a href="{}">{}</a></code>', url, obj.permission.code)
    permission_link.short_description = 'Permission'
    permission_link.admin_order_field = 'permission__code'

    def permission_name(self, obj):
        return obj.permission.name
    permission_name.short_description = 'Permission Name'

    def permission_category(self, obj):
        colors = {
            'read': '#0dcaf0',
            'write': '#198754',
            'delete': '#dc3545',
            'admin': '#6f42c1',
            'system': '#fd7e14'
        }
        color = colors.get(obj.permission.category.lower(), '#6c757d')
        return format_html(
            '<span style="background-color: {}; color: white; padding: 3px 8px; border-radius: 3px; font-weight: bold;">{}</span>',
            color, obj.permission.category
        )
    permission_category.short_description = 'Category'

    def assigned_by_link(self, obj):
        if obj.assigned_by:
            url = reverse('admin:userManagement_user_change', args=[obj.assigned_by.id])
            return format_html('<a href="{}">{}</a>', url, obj.assigned_by.get_full_name())
        return '<em>System</em>'
    assigned_by_link.short_description = 'Assigned By'

    def assigned_by_display(self, obj):
        """Display the user who assigned this permission in a readonly format."""
        if obj.assigned_by:
            return format_html(
                '<strong>{}</strong> <span style="color: #6c757d;">({})</span>',
                obj.assigned_by.get_full_name() or obj.assigned_by.username,
                obj.assigned_by.email
            )
        return format_html('<em style="color: #6c757d;">System</em>')
    assigned_by_display.short_description = 'Assigned by'

    def assigned_at_formatted(self, obj):
        return obj.assigned_at.strftime('%b %d, %Y %H:%M')
    assigned_at_formatted.short_description = 'Assigned At'
    assigned_at_formatted.admin_order_field = 'assigned_at'

    def relationship_preview(self, obj):
        return format_html(
            '<div style="background: #f8f9fa; padding: 10px; border-radius: 4px;">'
            '<strong>Role:</strong> {}<br>'
            '<strong>Permission Code:</strong> <code>{}</code><br>'
            '<strong>Permission Name:</strong> {}<br>'
            '<strong>Assigned At:</strong> {}<br>'
            '<strong>Assigned By:</strong> {}'
            '</div>',
            obj.role.name,
            obj.permission.code,
            obj.permission.name,
            obj.assigned_at.strftime('%b %d, %Y %H:%M'),
            obj.assigned_by.get_full_name() if obj.assigned_by else '<em>System</em>'
        )
    relationship_preview.short_description = 'Relationship Details'

    def save_model(self, request, obj, form, change):
        """
        Automatically set 'assigned_by' to the currently logged-in user
        when creating a new role permission assignment (add operation).
        """
        if not change and not obj.assigned_by:
            # This is a new object (add, not change) and assigned_by is not set
            obj.assigned_by = request.user
        super().save_model(request, obj, form, change)


# =========================================================
# USER ROLE INLINE - Advanced
# =========================================================

class UserRoleInline(admin.TabularInline):
    model = UserRole
    fk_name = 'user'
    extra = 1
    raw_id_fields = ('role',)
    readonly_fields = ('id', 'assigned_at', 'status_display', 'assigned_by_inline')
    fields = ('role', 'assigned_by_inline', 'assigned_at', 'expires_at', 'status_display')
    ordering = ('-assigned_at',)
    can_delete = True

    def assigned_by_inline(self, obj):
        """Display the user who assigned this role (read-only in inline)."""
        if obj and obj.assigned_by:
            return format_html(
                '<strong>{}</strong>',
                obj.assigned_by.get_full_name() or obj.assigned_by.username
            )
        return format_html('<em>System</em>')
    assigned_by_inline.short_description = 'Assigned by'

    def status_display(self, obj):
        if obj.is_active:
            return format_html(
                '<span style="color: #198754; font-weight: bold;">Active</span>'
            )
        return format_html(
            '<span style="color: #dc3545; font-weight: bold;">Expired</span>'
        )
    status_display.short_description = 'Status'


# =========================================================
# USER ROLE ADMIN - Professional Configuration
# =========================================================

@admin.register(UserRole)
class UserRoleAdmin(admin.ModelAdmin):
    list_display = ('id', 'user_link', 'user_email', 'role_link', 'assigned_by_link', 'status_badge', 'assigned_at_formatted', 'expires_at_display')
    list_filter = ('role', 'assigned_at', ExpiringRoleFilter)
    search_fields = ('user__username', 'user__email', 'user__first_name', 'user__last_name', 'role__name')
    raw_id_fields = ('user', 'role')
    readonly_fields = ('id', 'assigned_at', 'assigned_by', 'assignment_details', 'assigned_by_display')
    list_per_page = 50
    ordering = ('-assigned_at',)
    date_hierarchy = 'assigned_at'

    fieldsets = (
        ('Assignment', {
            'fields': ('id', 'user', 'role'),
            'description': 'Assign a role to a user'
        }),
        ('Duration', {
            'fields': ('expires_at',),
            'description': 'Leave empty for permanent assignment'
        }),
        ('Audit Information', {
            'fields': ('assigned_by_display', 'assigned_at'),
        }),
        ('Details', {
            'fields': ('assignment_details',),
            'classes': ('collapse',)
        }),
    )

    def user_link(self, obj):
        url = reverse('admin:userManagement_user_change', args=[obj.user.id])
        return format_html('<strong><a href="{}">{}</a></strong>', url, obj.user.get_full_name() or obj.user.username)
    user_link.short_description = 'User'
    user_link.admin_order_field = 'user__username'

    def user_email(self, obj):
        return obj.user.email
    user_email.short_description = 'Email'

    def role_link(self, obj):
        url = reverse('admin:userManagement_role_change', args=[obj.role.id])
        return format_html('<a href="{}">{}</a>', url, obj.role.name)
    role_link.short_description = 'Role'
    role_link.admin_order_field = 'role__name'

    def assigned_by_link(self, obj):
        if obj.assigned_by:
            url = reverse('admin:userManagement_user_change', args=[obj.assigned_by.id])
            return format_html('<a href="{}">{}</a>', url, obj.assigned_by.get_full_name())
        return '<em>System</em>'
    assigned_by_link.short_description = 'Assigned By'

    def assigned_by_display(self, obj):
        """Display the user who assigned this role in a readonly format."""
        if obj.assigned_by:
            return format_html(
                '<strong>{}</strong> <span style="color: #6c757d;">({})</span>',
                obj.assigned_by.get_full_name() or obj.assigned_by.username,
                obj.assigned_by.email
            )
        return format_html('<em style="color: #6c757d;">System</em>')
    assigned_by_display.short_description = 'Assigned by'

    def status_badge(self, obj):
        if obj.is_active:
            return format_html(
                '<span style="background-color: #198754; color: white; padding: 4px 10px; border-radius: 3px; font-weight: bold;">Active</span>'
            )
        return format_html(
            '<span style="background-color: #dc3545; color: white; padding: 4px 10px; border-radius: 3px; font-weight: bold;">Expired</span>'
        )
    status_badge.short_description = 'Status'

    def assigned_at_formatted(self, obj):
        return obj.assigned_at.strftime('%b %d, %Y %H:%M')
    assigned_at_formatted.short_description = 'Assigned At'
    assigned_at_formatted.admin_order_field = 'assigned_at'

    def expires_at_display(self, obj):
        if obj.expires_at:
            if obj.is_active:
                days_left = (obj.expires_at - timezone.now()).days
                return format_html('<strong>{}</strong> ({} days)', obj.expires_at.strftime('%b %d, %Y'), days_left)
            else:
                return format_html('<span style="color: #dc3545;">Expired: {}</span>', obj.expires_at.strftime('%b %d, %Y'))
        return '<em>Permanent</em>'
    expires_at_display.short_description = 'Expires'

    def assignment_details(self, obj):
        status_text = 'Active' if obj.is_active else 'Expired'
        return format_html(
            '<div style="background: #f8f9fa; padding: 10px; border-radius: 4px;">'
            '<strong>User:</strong> {}<br>'
            '<strong>Role:</strong> {}<br>'
            '<strong>Assigned At:</strong> {}<br>'
            '<strong>Assigned By:</strong> {}<br>'
            '<strong>Expires At:</strong> {}<br>'
            '<strong>Status:</strong> {}'
            '</div>',
            obj.user.get_full_name() or obj.user.username,
            obj.role.name,
            obj.assigned_at.strftime('%b %d, %Y %H:%M'),
            obj.assigned_by.get_full_name() if obj.assigned_by else '<em>System</em>',
            obj.expires_at.strftime('%b %d, %Y') if obj.expires_at else '<em>Permanent</em>',
            status_text
        )
    assignment_details.short_description = 'Assignment Details'

    def save_model(self, request, obj, form, change):
        """
        Automatically set 'assigned_by' to the currently logged-in user
        when creating a new user role assignment (add operation).
        """
        if not change and not obj.assigned_by:
            # This is a new object (add, not change) and assigned_by is not set
            obj.assigned_by = request.user
        super().save_model(request, obj, form, change)


# =========================================================
# USER ADMIN - Professional Configuration
# =========================================================

@admin.register(User)
class UserAdmin(admin.ModelAdmin):
    list_display = ('id', 'username_display', 'full_name_display', 'email_display', 'phone', 'staff_badge', 'status_badge', 'role_count_display', 'date_joined_formatted', 'last_login_display')
    list_filter = ('is_active', 'is_staff', 'is_superuser', 'date_joined', 'last_login')
    search_fields = ('username', 'email', 'first_name', 'last_name', 'phone')
    filter_horizontal = ('apps',)
    raw_id_fields = ('groups', 'user_permissions')
    readonly_fields = ('id', 'date_joined', 'last_login', 'user_statistics', 'roles_display')
    list_per_page = 50
    ordering = ('-date_joined', 'username')
    date_hierarchy = 'date_joined'
    inlines = [UserRoleInline]
    actions = ['activate_users', 'deactivate_users', 'make_staff', 'remove_staff']

    fieldsets = (
        ('Authentication', {
            'fields': ('id', 'username', 'email', 'password'),
            'description': 'Login credentials'
        }),
        ('Personal Information', {
            'fields': ('first_name', 'last_name', 'phone'),
        }),
        ('Permissions & Status', {
            'fields': ('is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions', 'apps'),
        }),
        ('Roles & Statistics', {
            'fields': ('roles_display', 'user_statistics'),
            'classes': ('collapse',)
        }),
        ('Important Dates', {
            'fields': ('date_joined', 'last_login'),
            'classes': ('collapse',)
        }),
    )

    def username_display(self, obj):
        return format_html('<strong>{}</strong>', obj.username)
    username_display.short_description = 'Username'
    username_display.admin_order_field = 'username'

    def full_name_display(self, obj):
        full_name = obj.get_full_name()
        return full_name if full_name else '<em>No name</em>'
    full_name_display.short_description = 'Full Name'

    def email_display(self, obj):
        return format_html('<a href="mailto:{}">{}</a>', obj.email, obj.email)
    email_display.short_description = 'Email'
    email_display.admin_order_field = 'email'

    def staff_badge(self, obj):
        if obj.is_superuser:
            return format_html(
                '<span style="background-color: #6f42c1; color: white; padding: 4px 10px; border-radius: 3px; font-weight: bold;">Superuser</span>'
            )
        elif obj.is_staff:
            return format_html(
                '<span style="background-color: #0dcaf0; color: white; padding: 4px 10px; border-radius: 3px; font-weight: bold;">Staff</span>'
            )
        return '—'
    staff_badge.short_description = 'Role'

    def status_badge(self, obj):
        if obj.is_active:
            return format_html(
                '<span style="background-color: #198754; color: white; padding: 4px 10px; border-radius: 3px; font-weight: bold;">Active</span>'
            )
        return format_html(
            '<span style="background-color: #dc3545; color: white; padding: 4px 10px; border-radius: 3px; font-weight: bold;">Inactive</span>'
        )
    status_badge.short_description = 'Status'
    status_badge.admin_order_field = 'is_active'

    def role_count_display(self, obj):
        count = obj.roles.count()
        return format_html('<strong>{}</strong> role(s)', count)
    role_count_display.short_description = 'Roles'

    def date_joined_formatted(self, obj):
        return obj.date_joined.strftime('%b %d, %Y')
    date_joined_formatted.short_description = 'Joined'
    date_joined_formatted.admin_order_field = 'date_joined'

    def last_login_display(self, obj):
        if obj.last_login:
            return obj.last_login.strftime('%b %d, %Y %H:%M')
        return '<em>Never</em>'
    last_login_display.short_description = 'Last Login'
    last_login_display.admin_order_field = 'last_login'

    def roles_display(self, obj):
        roles = obj.roles.all()
        if not roles:
            return '<em>No roles assigned</em>'
        role_list = ''.join([
            f'<li style="margin: 5px 0;"><strong>{role.name}</strong> <span style="color: #6c757d;">({role.description})</span></li>'
            for role in roles
        ])
        return format_html('<ul style="margin: 0; padding-left: 20px;">{}</ul>', mark_safe(role_list))
    roles_display.short_description = 'Assigned Roles'

    def user_statistics(self, obj):
        role_count = obj.roles.count()
        group_count = obj.groups.count()
        return format_html(
            '<div style="background: #f8f9fa; padding: 15px; border-radius: 4px;">'
            '<table style="width: 100%; text-align: left;">'
            '<tr><td><strong>Assigned Roles:</strong></td><td style="text-align: right;"><strong>{}</strong></td></tr>'
            '<tr><td><strong>Groups:</strong></td><td style="text-align: right;"><strong>{}</strong></td></tr>'
            '<tr><td><strong>Account Status:</strong></td><td style="text-align: right;"><strong>{}</strong></td></tr>'
            '<tr><td><strong>Member Since:</strong></td><td style="text-align: right;"><strong>{}</strong></td></tr>'
            '</table></div>',
            role_count, group_count, 'Active' if obj.is_active else 'Inactive',
            obj.date_joined.strftime('%b %d, %Y')
        )
    user_statistics.short_description = 'User Statistics'

    def activate_users(self, request, queryset):
        updated = queryset.update(is_active=True)
        self.message_user(request, f'{updated} user(s) activated.', messages.SUCCESS)
    activate_users.short_description = 'Activate selected users'

    def deactivate_users(self, request, queryset):
        updated = queryset.update(is_active=False)
        self.message_user(request, f'{updated} user(s) deactivated.', messages.WARNING)
    deactivate_users.short_description = 'Deactivate selected users'

    def make_staff(self, request, queryset):
        updated = queryset.update(is_staff=True)
        self.message_user(request, f'{updated} user(s) promoted to staff.', messages.SUCCESS)
    make_staff.short_description = 'Make staff'

    def remove_staff(self, request, queryset):
        updated = queryset.update(is_staff=False)
        self.message_user(request, f'{updated} user(s) removed from staff.', messages.WARNING)
    remove_staff.short_description = 'Remove staff'

    def save_formset(self, request, form, formset, change):
        """
        Automatically set 'assigned_by' to the currently logged-in user
        for new role assignments in the inline UserRoleInline form.
        """
        if formset.model == UserRole:
            for form_instance in formset.forms:
                if form_instance.cleaned_data and not form_instance.cleaned_data.get('assigned_by'):
                    form_instance.instance.assigned_by = request.user
        super().save_formset(request, form, formset, change)
