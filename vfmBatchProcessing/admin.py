# admin.py

from django.contrib import admin
from django.utils.html import format_html
from django.urls import reverse
from django.utils import timezone
from django.db.models import Count, Q
from django.contrib.admin import SimpleListFilter
from django.utils.safestring import mark_safe
import re
from decimal import Decimal

from django.contrib.auth import get_user_model
from . import models

User = get_user_model()


# ============================================================
# HELPER FUNCTIONS
# ============================================================

def safe_number_format(value, default=0):
    """Safely convert a value to float for formatting, handling SafeString and other types."""
    if value is None:
        return float(default)
    if isinstance(value, str):
        cleaned = re.sub(r'[^\d.-]', '', str(value))
        try:
            return float(cleaned) if cleaned else float(default)
        except (ValueError, TypeError):
            return float(default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def safe_int_format(value, default=0):
    """Safely convert a value to int."""
    return int(safe_number_format(value, default))


def format_file_size(size_bytes):
    """Return a human-readable file size string."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1048576:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / 1048576:.1f} MB"


# ============================================================
# CUSTOM FILTERS
# ============================================================

class ApprovalStatusFilter(SimpleListFilter):
    title = 'Approval Progress'
    parameter_name = 'approval_progress'

    def lookups(self, request, model_admin):
        return (
            ('pending', 'Pending Approval'),
            ('partial', 'Partial Approval'),
            ('fully_approved', 'Fully Approved'),
        )

    def queryset(self, request, queryset):
        if self.value() == 'pending':
            return queryset.filter(approval_groups__is_approved=False).distinct()
        if self.value() == 'fully_approved':
            return queryset.filter(approval_groups__is_approved=True).distinct()
        return queryset


class TransactionValidityFilter(SimpleListFilter):
    title = 'Validity Status'
    parameter_name = 'validity'

    def lookups(self, request, model_admin):
        return (
            ('all_valid', 'All Valid'),
            ('has_errors', 'Has Validation Errors'),
        )

    def queryset(self, request, queryset):
        if self.value() == 'all_valid':
            return queryset.filter(is_valid=True)
        if self.value() == 'has_errors':
            return queryset.filter(is_valid=False)
        return queryset


# ============================================================
# CUSTOM ACTIONS
# ============================================================

@admin.action(description='Submit selected batches for approval')
def make_submitted(modeladmin, request, queryset):
    updated = queryset.filter(status=models.Batch.Status.DRAFT).update(
        status=models.Batch.Status.PENDING_APPROVAL,
        submitted_at=timezone.now()
    )
    modeladmin.message_user(request, f'{updated} batch(es) submitted for approval.')


@admin.action(description='Approve selected batches')
def approve_batches(modeladmin, request, queryset):
    updated = queryset.filter(status=models.Batch.Status.PENDING_APPROVAL).update(
        status=models.Batch.Status.APPROVED
    )
    modeladmin.message_user(request, f'{updated} batch(es) approved.')


@admin.action(description='Reject selected batches')
def reject_batches(modeladmin, request, queryset):
    updated = queryset.filter(status=models.Batch.Status.PENDING_APPROVAL).update(
        status=models.Batch.Status.REJECTED
    )
    modeladmin.message_user(request, f'{updated} batch(es) rejected.')


@admin.action(description='Process selected batches')
def process_batches(modeladmin, request, queryset):
    updated = queryset.filter(status=models.Batch.Status.APPROVED).update(
        status=models.Batch.Status.PROCESSED,
        processed_at=timezone.now()
    )
    modeladmin.message_user(request, f'{updated} batch(es) processed.')


@admin.action(description='Cancel selected batches')
def cancel_batches(modeladmin, request, queryset):
    updated = queryset.exclude(status=models.Batch.Status.PROCESSED).update(
        status=models.Batch.Status.CANCELLED
    )
    modeladmin.message_user(request, f'{updated} batch(es) cancelled.')


@admin.action(description='Download CSV files for selected batches')
def download_csv_files(modeladmin, request, queryset):
    import zipfile
    import io
    from django.http import HttpResponse

    zip_buffer = io.BytesIO()
    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
        for batch in queryset:
            if batch.csv_content:
                zip_file.writestr(
                    f"{batch.reference_number}_{batch.original_filename}",
                    batch.csv_content
                )

    zip_buffer.seek(0)
    response = HttpResponse(zip_buffer, content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="batches_{timezone.now().date()}.zip"'
    return response


# ============================================================
# SHARED STYLE CONSTANTS
# ============================================================

STATUS_COLORS = {
    # Batch statuses
    'draft':            '#6b7280',
    'pending_approval': '#d97706',
    'approved':         '#059669',
    'rejected':         '#dc2626',
    'processed':        '#2563eb',
    'cancelled':        '#9ca3af',
    # Transaction statuses
    'pending':          '#6b7280',
    'processing':       '#2563eb',
    'completed':        '#059669',
    'failed':           '#dc2626',
    # Reconciliation
    'matched':          '#2563eb',
    'reconciled':       '#059669',
}

PAYMENT_TYPE_COLORS = {
    'salary':               '#059669',
    'staff_loan':           '#2563eb',
    'loan_disbursement':    '#2563eb',
    'group_loan':           '#7c3aed',
    'business_loan':        '#7c3aed',
    'supplier':             '#7c3aed',
    'commission':           '#0891b2',
    'refund':               '#dc2626',
    'savings_withdrawal':   '#d97706',
    'customer_settlement':  '#059669',
    'operational':          '#6b7280',
    'utility':              '#65a30d',
    'other':                '#6b7280',
}


def pill(text, color, size=11):
    """Render a small pill/badge with a tinted background."""
    return mark_safe(
        f'<span style="'
        f'background-color:{color}18;'
        f'color:{color};'
        f'padding:2px 9px;'
        f'border-radius:12px;'
        f'font-size:{size}px;'
        f'font-weight:500;'
        f'letter-spacing:0.02em;'
        f'">{text}</span>'
    )


def dot_label(color, text):
    """Render a coloured dot followed by plain text."""
    return mark_safe(
        f'<span style="display:inline-flex;align-items:center;gap:5px;">'
        f'<span style="'
        f'width:7px;height:7px;border-radius:50%;'
        f'background-color:{color};flex-shrink:0;'
        f'"></span>'
        f'<span style="color:#111827;">{text}</span>'
        f'</span>'
    )


# ============================================================
# INLINE ADMIN CLASSES
# ============================================================

class BatchTransactionInline(admin.TabularInline):
    model = models.BatchTransaction
    fields = ['row_number', 'source_account', 'beneficiary_account', 'amount', 'reference', 'is_valid', 'status']
    readonly_fields = ['row_number', 'source_account', 'beneficiary_account', 'amount', 'reference']
    extra = 0
    can_delete = False
    show_change_link = True
    classes = ['collapse']

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('batch')


class BatchApprovalMemberInline(admin.TabularInline):
    model = models.BatchApprovalMember
    fields = ['user', 'full_name', 'title', 'initials', 'has_approved', 'approved_at']
    readonly_fields = ['full_name', 'title', 'initials']
    extra = 1
    classes = ['collapse']

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'user':
            kwargs['queryset'] = User.objects.filter(is_active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class BatchApprovalGroupInline(admin.TabularInline):
    model = models.BatchApprovalGroup
    fields = ['group_order', 'group_name', 'required_approvals', 'is_approved']
    extra = 1
    show_change_link = True
    classes = ['collapse']


class BatchSupportingDocumentInline(admin.TabularInline):
    model = models.BatchSupportingDocument
    fields = ['label', 'original_filename', 'file_size_display', 'uploaded_at', 'storage_note']
    readonly_fields = ['uploaded_at', 'file_size_display', 'storage_note']
    extra = 1
    classes = ['collapse']

    def file_size_display(self, obj):
        return format_file_size(obj.file_size)
    file_size_display.short_description = 'Size'

    def storage_note(self, obj):
        if obj.document_data:
            return mark_safe('<span style="color:#2563eb;">Stored in database</span>')
        return '—'
    storage_note.short_description = 'Storage'


class BatchAuditLogInline(admin.TabularInline):
    model = models.BatchAuditLog
    fields = ['action', 'performed_by', 'performed_at', 'ip_address', 'details_summary']
    readonly_fields = ['action', 'performed_by', 'performed_at', 'ip_address', 'details_summary']
    extra = 0
    can_delete = False
    max_num = 0
    classes = ['collapse']

    def details_summary(self, obj):
        if obj.details:
            import json
            rendered = json.dumps(obj.details, indent=2)
            return mark_safe(
                f'<details>'
                f'<summary style="cursor:pointer;color:#2563eb;">View details</summary>'
                f'<pre style="font-size:11px;margin-top:4px;">{rendered}</pre>'
                f'</details>'
            )
        return '—'
    details_summary.short_description = 'Details'


# ============================================================
# BATCH ADMIN
# ============================================================

@admin.register(models.Batch)
class BatchAdmin(admin.ModelAdmin):
    list_display = [
        'reference_number',
        'name_display',
        'payment_type_display',
        'total_amount_display',
        'validation_summary',
        'status_display',
        'approval_progress_display',
        'created_at',
    ]
    list_filter = ['status', 'payment_type', 'created_at', ApprovalStatusFilter]
    search_fields = ['reference_number', 'name', 'description', 'created_by__username']
    readonly_fields = [
        'reference_number', 'created_at', 'updated_at', 'submitted_at',
        'processed_at', 'file_hash', 'file_info_display',
        'total_amount_display', 'file_size_display',
    ]
    inlines = [
        BatchTransactionInline,
        BatchApprovalGroupInline,
        BatchSupportingDocumentInline,
        BatchAuditLogInline,
    ]
    actions = [
        make_submitted, approve_batches, reject_batches,
        process_batches, cancel_batches, download_csv_files,
    ]

    fieldsets = (
        ('Basic Information', {
            'fields': ('name', 'reference_number', 'payment_type', 'description'),
            'classes': ('wide',),
        }),
        ('File', {
            'fields': ('original_filename', 'file_size_display', 'file_hash', 'file_info_display'),
            'classes': ('collapse',),
        }),
        ('Statistics', {
            'fields': (
                'total_amount_display', 'total_transactions',
                'valid_transactions', 'invalid_transactions',
            ),
            'classes': ('wide',),
        }),
        ('Lifecycle', {
            'fields': ('status', 'created_by', 'created_at', 'submitted_at', 'processed_at', 'updated_at'),
            'classes': ('wide',),
        }),
    )

    def get_queryset(self, request):
        return (
            super().get_queryset(request)
            .select_related('created_by')
            .prefetch_related('approval_groups', 'transactions')
        )

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        obj.save()

    # --- List display methods ---

    def name_display(self, obj):
        return mark_safe(
            f'<span style="font-weight:600;color:#111827;">{obj.name[:60]}</span>'
        )
    name_display.short_description = 'Name'

    def payment_type_display(self, obj):
        color = PAYMENT_TYPE_COLORS.get(obj.payment_type, '#6b7280')
        return pill(obj.get_payment_type_display(), color)
    payment_type_display.short_description = 'Payment Type'

    def total_amount_display(self, obj):
        amount = safe_number_format(obj.total_amount, 0)
        return mark_safe(
            f'<span style="font-weight:600;font-variant-numeric:tabular-nums;">'
            f'MWK {amount:,.2f}'
            f'</span>'
        )
    total_amount_display.short_description = 'Total Amount'
    total_amount_display.admin_order_field = 'total_amount'

    def validation_summary(self, obj):
        total = safe_int_format(obj.total_transactions, 0)
        valid = safe_int_format(obj.valid_transactions, 0)
        pct = (valid / total * 100) if total > 0 else 0
        color = '#059669' if pct == 100 else '#d97706' if pct >= 80 else '#dc2626'
        return mark_safe(
            f'<span style="color:{color};font-weight:500;">{valid}</span>'
            f'<span style="color:#6b7280;"> / {total}</span>'
            f'<br>'
            f'<span style="font-size:10px;color:#9ca3af;">{pct:.0f}% valid</span>'
        )
    validation_summary.short_description = 'Transactions'

    def status_display(self, obj):
        color = STATUS_COLORS.get(obj.status, '#6b7280')
        return pill(obj.get_status_display(), color)
    status_display.short_description = 'Status'
    status_display.admin_order_field = 'status'

    def approval_progress_display(self, obj):
        progress = obj.approval_progress
        if not progress:
            return mark_safe('<span style="color:#9ca3af;font-size:11px;">No groups</span>')
        try:
            pct = safe_number_format(progress.get('percentage', 0))
            completed = safe_int_format(progress.get('completed_groups', 0))
            total = safe_int_format(progress.get('total_groups', 0))
        except (TypeError, ValueError):
            return mark_safe('<span style="color:#dc2626;font-size:11px;">Error</span>')

        color = '#dc2626' if pct < 30 else '#d97706' if pct < 70 else '#059669'
        bar = (
            f'<div style="'
            f'width:80px;height:5px;background:#e5e7eb;'
            f'border-radius:4px;overflow:hidden;margin-bottom:3px;">'
            f'<div style="width:{pct:.0f}%;height:100%;background:{color};"></div>'
            f'</div>'
            f'<span style="font-size:10px;color:#6b7280;">{completed} of {total} groups</span>'
        )
        return mark_safe(bar)
    approval_progress_display.short_description = 'Approvals'

    # --- Detail display methods ---

    def file_size_display(self, obj):
        return format_file_size(obj.file_size)
    file_size_display.short_description = 'File Size'

    def file_info_display(self, obj):
        if obj.original_filename:
            hash_display = (obj.file_hash[:20] + '…') if obj.file_hash else 'N/A'
            return mark_safe(
                f'<table style="font-size:13px;border-collapse:collapse;">'
                f'<tr><td style="padding:2px 12px 2px 0;color:#6b7280;">Filename</td>'
                f'<td>{obj.original_filename}</td></tr>'
                f'<tr><td style="padding:2px 12px 2px 0;color:#6b7280;">Hash (SHA-256)</td>'
                f'<td><code style="font-size:12px;">{hash_display}</code></td></tr>'
                f'</table>'
            )
        return 'No file uploaded'
    file_info_display.short_description = 'File Details'


# ============================================================
# BATCH TRANSACTION ADMIN
# ============================================================

@admin.register(models.BatchTransaction)
class BatchTransactionAdmin(admin.ModelAdmin):
    list_display = [
        'batch_link', 'row_number', 'source_account', 'beneficiary_account',
        'amount_display', 'reference', 'validity_display', 'status_display',
        'reconciliation_display',
    ]
    list_filter = ['is_valid', 'status', 'reconciliation_status', TransactionValidityFilter]
    search_fields = ['source_account', 'beneficiary_account', 'reference', 'batch__reference_number']
    readonly_fields = ['created_at', 'updated_at', 'validation_errors_display']
    list_select_related = ['batch']

    fieldsets = (
        ('Transaction', {
            'fields': ('batch', 'row_number', 'source_account', 'beneficiary_account', 'amount', 'reference'),
        }),
        ('Additional', {
            'fields': ('beneficiary_name', 'narration'),
            'classes': ('collapse',),
        }),
        ('Validation', {
            'fields': ('is_valid', 'validation_errors_display', 'validated_by', 'validated_at'),
            'classes': ('wide',),
        }),
        ('Processing', {
            'fields': ('status', 'processing_message', 'processed_by', 'processed_at'),
            'classes': ('collapse',),
        }),
        ('Reconciliation', {
            'fields': ('external_reference', 'reconciliation_status'),
            'classes': ('collapse',),
        }),
        ('Timestamps', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',),
        }),
    )

    def batch_link(self, obj):
        url = reverse('admin:batchProcessing_batch_change', args=[obj.batch.pk])
        return format_html('<a href="{}">{}</a>', url, obj.batch.reference_number)
    batch_link.short_description = 'Batch'

    def amount_display(self, obj):
        amount = safe_number_format(obj.amount, 0)
        return mark_safe(
            f'<span style="font-weight:600;font-variant-numeric:tabular-nums;">'
            f'MWK {amount:,.2f}'
            f'</span>'
        )
    amount_display.short_description = 'Amount'
    amount_display.admin_order_field = 'amount'

    def validity_display(self, obj):
        if obj.is_valid:
            return dot_label('#059669', 'Valid')
        error_count = len(obj.validation_errors) if obj.validation_errors else 0
        error_msg = '; '.join(obj.validation_errors) if obj.validation_errors else 'Unknown errors'
        return mark_safe(
            f'<span title="{error_msg}">'
            + dot_label('#dc2626', f'Invalid ({error_count})')
            + '</span>'
        )
    validity_display.short_description = 'Validity'
    validity_display.admin_order_field = 'is_valid'

    def status_display(self, obj):
        color = STATUS_COLORS.get(obj.status, '#6b7280')
        return pill(obj.get_status_display(), color, size=10)
    status_display.short_description = 'Status'

    def reconciliation_display(self, obj):
        color = STATUS_COLORS.get(obj.reconciliation_status, '#6b7280')
        return pill(obj.get_reconciliation_status_display(), color, size=10)
    reconciliation_display.short_description = 'Reconciliation'

    def validation_errors_display(self, obj):
        if obj.validation_errors:
            items = ''.join(
                f'<li style="color:#dc2626;margin-bottom:2px;">{e}</li>'
                for e in obj.validation_errors
            )
            return mark_safe(f'<ul style="margin:0;padding-left:18px;">{items}</ul>')
        return dot_label('#059669', 'No validation errors')
    validation_errors_display.short_description = 'Validation Errors'


# ============================================================
# BATCH APPROVAL GROUP ADMIN
# ============================================================

@admin.register(models.BatchApprovalGroup)
class BatchApprovalGroupAdmin(admin.ModelAdmin):
    list_display = [
        'batch_link', 'group_order', 'group_name', 'required_approvals',
        'approvals_count_display', 'status_display',
    ]
    list_filter = ['is_approved']
    search_fields = ['group_name', 'batch__reference_number']
    list_select_related = ['batch']

    def batch_link(self, obj):
        url = reverse('admin:vfmbatchprocessing_batch_change', args=[obj.batch.pk])
        return format_html('<a href="{}">{}</a>', url, obj.batch.reference_number)
    batch_link.short_description = 'Batch'

    def approvals_count_display(self, obj):
        return mark_safe(
            f'<span style="font-weight:600;">{obj.approvals_count}</span>'
            f'<span style="color:#6b7280;"> / {obj.required_approvals}</span>'
        )
    approvals_count_display.short_description = 'Approvals'

    def status_display(self, obj):
        if obj.is_approved:
            return dot_label('#059669', 'Approved')
        return dot_label('#d97706', 'Pending')
    status_display.short_description = 'Status'


# ============================================================
# BATCH APPROVAL MEMBER ADMIN
# ============================================================

@admin.register(models.BatchApprovalMember)
class BatchApprovalMemberAdmin(admin.ModelAdmin):
    list_display = [
        'group_link', 'full_name', 'title', 'initials',
        'status_display', 'approved_at_display', 'delegation_display',
    ]
    list_filter = ['has_approved']
    search_fields = ['user__username', 'user__first_name', 'user__last_name', 'approval_group__group_name']
    list_select_related = ['approval_group', 'user', 'delegated_to']
    readonly_fields = ['full_name', 'title', 'initials', 'created_at']

    def group_link(self, obj):
        url = reverse('admin:batchProcessing_batchapprovalgroup_change', args=[obj.approval_group.pk])
        return format_html('<a href="{}">{}</a>', url, obj.approval_group.group_name)
    group_link.short_description = 'Group'

    def status_display(self, obj):
        if obj.has_approved:
            return dot_label('#059669', 'Approved')
        return dot_label('#d97706', 'Pending')
    status_display.short_description = 'Status'

    def approved_at_display(self, obj):
        if obj.approved_at:
            return obj.approved_at.strftime('%Y-%m-%d %H:%M')
        return '—'
    approved_at_display.short_description = 'Approved At'

    def delegation_display(self, obj):
        if obj.delegated_to:
            name = obj.delegated_to.get_full_name() or obj.delegated_to.username
            return mark_safe(
                f'<span style="color:#7c3aed;">Delegated to {name}</span>'
            )
        return '—'
    delegation_display.short_description = 'Delegation'


# ============================================================
# BATCH SUPPORTING DOCUMENT ADMIN
# ============================================================

@admin.register(models.BatchSupportingDocument)
class BatchSupportingDocumentAdmin(admin.ModelAdmin):
    list_display = [
        'batch_link', 'label', 'filename_truncated',
        'file_size_display', 'uploaded_by', 'uploaded_at_display', 'storage_note',
    ]
    list_filter = ['file_type', 'uploaded_at']
    search_fields = ['label', 'original_filename', 'batch__reference_number']
    list_select_related = ['batch', 'uploaded_by']
    readonly_fields = ['uploaded_at', 'file_hash', 'file_size_display']

    fieldsets = (
        ('Document', {
            'fields': ('batch', 'label', 'original_filename', 'file_type'),
        }),
        ('File Details', {
            'fields': ('file_size_display', 'file_hash'),
            'classes': ('collapse',),
        }),
        ('Audit', {
            'fields': ('uploaded_by', 'uploaded_at'),
            'classes': ('collapse',),
        }),
    )

    def batch_link(self, obj):
        url = reverse('admin:batchProcessing_batch_change', args=[obj.batch.pk])
        return format_html('<a href="{}">{}</a>', url, obj.batch.reference_number)
    batch_link.short_description = 'Batch'

    def filename_truncated(self, obj):
        name = obj.original_filename
        return (name[:52] + '…') if len(name) > 52 else name
    filename_truncated.short_description = 'Filename'

    def file_size_display(self, obj):
        return format_file_size(obj.file_size)
    file_size_display.short_description = 'Size'

    def uploaded_at_display(self, obj):
        return obj.uploaded_at.strftime('%Y-%m-%d %H:%M')
    uploaded_at_display.short_description = 'Uploaded'

    def storage_note(self, obj):
        if obj.document_data:
            return mark_safe('<span style="color:#2563eb;">Stored in database</span>')
        return '—'
    storage_note.short_description = 'Storage'


# ============================================================
# BATCH AUDIT LOG ADMIN
# ============================================================

@admin.register(models.BatchAuditLog)
class BatchAuditLogAdmin(admin.ModelAdmin):
    list_display = [
        'batch_link', 'action_display', 'performed_by',
        'performed_at_display', 'ip_address', 'request_id_short',
    ]
    list_filter = ['action', 'performed_at', 'is_reviewed']
    search_fields = ['batch__reference_number', 'performed_by__username', 'ip_address', 'request_id']
    readonly_fields = [
        'action', 'performed_by', 'performed_at', 'ip_address',
        'user_agent', 'details', 'request_id', 'review_status_display',
    ]
    list_select_related = ['batch', 'performed_by']

    fieldsets = (
        ('Audit Record', {
            'fields': ('batch', 'action', 'performed_by', 'performed_at'),
        }),
        ('Request Details', {
            'fields': ('ip_address', 'user_agent', 'request_id'),
            'classes': ('collapse',),
        }),
        ('State Changes', {
            'fields': ('details', 'previous_state', 'new_state'),
            'classes': ('wide',),
        }),
        ('Review', {
            'fields': ('review_status_display', 'reviewed_by', 'reviewed_at', 'review_comments'),
            'classes': ('collapse',),
        }),
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('batch', 'performed_by')

    def batch_link(self, obj):
        url = reverse('admin:batchProcessing_batch_change', args=[obj.batch.pk])
        return format_html('<a href="{}">{}</a>', url, obj.batch.reference_number)
    batch_link.short_description = 'Batch'

    def action_display(self, obj):
        action_colors = {
            'create':           '#059669',
            'submit':           '#2563eb',
            'approve':          '#059669',
            'approve_group':    '#059669',
            'approve_member':   '#059669',
            'reject':           '#dc2626',
            'process':          '#7c3aed',
            'cancel':           '#6b7280',
            'upload_document':  '#0891b2',
            'delete_document':  '#dc2626',
        }
        color = action_colors.get(obj.action, '#6b7280')
        return pill(obj.get_action_display(), color)
    action_display.short_description = 'Action'

    def performed_at_display(self, obj):
        return obj.performed_at.strftime('%Y-%m-%d %H:%M:%S')
    performed_at_display.short_description = 'Time'

    def request_id_short(self, obj):
        return str(obj.request_id)[:8] + '…'
    request_id_short.short_description = 'Request ID'

    def review_status_display(self, obj):
        if obj.is_reviewed:
            reviewer = obj.reviewed_by.get_full_name() if obj.reviewed_by else 'Unknown'
            reviewed_time = obj.reviewed_at.strftime('%Y-%m-%d %H:%M') if obj.reviewed_at else 'N/A'
            return dot_label('#059669', f'Reviewed by {reviewer} on {reviewed_time}')
        return dot_label('#d97706', 'Pending review')
    review_status_display.short_description = 'Review Status'


# ============================================================
# BATCH COMMENT ADMIN
# ============================================================

@admin.register(models.BatchComment)
class BatchCommentAdmin(admin.ModelAdmin):
    list_display = [
        'batch_link', 'user', 'comment_preview',
        'created_at_display', 'status_display', 'reply_count',
    ]
    list_filter = ['is_deleted', 'created_at']
    search_fields = ['comment', 'batch__reference_number', 'user__username']
    list_select_related = ['batch', 'user', 'parent']
    readonly_fields = ['created_at', 'updated_at', 'edited_at']

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _reply_count=Count('replies', filter=Q(replies__is_deleted=False))
        )

    def batch_link(self, obj):
        url = reverse('admin:batchProcessing_batch_change', args=[obj.batch.pk])
        return format_html('<a href="{}">{}</a>', url, obj.batch.reference_number)
    batch_link.short_description = 'Batch'

    def comment_preview(self, obj):
        text = obj.comment[:100] + ('…' if len(obj.comment) > 100 else '')
        if obj.is_deleted:
            return mark_safe(
                f'<span style="color:#9ca3af;text-decoration:line-through;">[Deleted] {text}</span>'
            )
        return text
    comment_preview.short_description = 'Comment'

    def created_at_display(self, obj):
        return obj.created_at.strftime('%Y-%m-%d %H:%M')
    created_at_display.short_description = 'Created'

    def status_display(self, obj):
        if obj.is_deleted:
            return dot_label('#dc2626', 'Deleted')
        return dot_label('#059669', 'Active')
    status_display.short_description = 'Status'

    def reply_count(self, obj):
        count = getattr(obj, '_reply_count', 0)
        return count if count > 0 else '—'
    reply_count.short_description = 'Replies'
    reply_count.admin_order_field = '_reply_count'


# ============================================================
# BATCH APPROVER ADMIN
# ============================================================

@admin.register(models.BatchApprover)
class BatchApproverAdmin(admin.ModelAdmin):
    list_display = ['user', 'full_name', 'email', 'status_display', 'created_at']
    list_filter = ['is_active', 'created_at']
    search_fields = ['user__username', 'user__first_name', 'user__last_name', 'user__email']
    list_select_related = ['user']
    readonly_fields = ['created_at']

    fieldsets = (
        ('Approver', {
            'fields': ('user', 'is_active'),
        }),
        ('Audit', {
            'fields': ('created_by', 'created_at'),
            'classes': ('collapse',),
        }),
    )

    def full_name(self, obj):
        return obj.user.get_full_name() or '—'
    full_name.short_description = 'Full Name'

    def email(self, obj):
        return obj.user.email
    email.short_description = 'Email'

    def status_display(self, obj):
        if obj.is_active:
            return dot_label('#059669', 'Active')
        return dot_label('#9ca3af', 'Inactive')
    status_display.short_description = 'Status'

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        obj.save()

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('user')