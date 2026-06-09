# admin.py - Complete working version with all fixes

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
# HELPER FUNCTION FOR SAFE NUMBER FORMATTING
# ============================================================

def safe_number_format(value, default=0):
    """Safely convert a value to float for formatting, handling SafeString and other types"""
    if value is None:
        return float(default)
    
    # If it's a string (including SafeString), extract numeric value
    if isinstance(value, str):
        # Remove MWK, commas, and other non-numeric characters except decimal point and minus
        cleaned = re.sub(r'[^\d.-]', '', str(value))
        try:
            return float(cleaned) if cleaned else float(default)
        except (ValueError, TypeError):
            return float(default)
    
    # If it's a Decimal or other numeric type
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def safe_int_format(value, default=0):
    """Safely convert a value to int"""
    return int(safe_number_format(value, default))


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
        elif self.value() == 'fully_approved':
            return queryset.filter(approval_groups__is_approved=True).distinct()
        return queryset


class TransactionValidityFilter(SimpleListFilter):
    title = 'Validity Status'
    parameter_name = 'validity'
    
    def lookups(self, request, model_admin):
        return (
            ('all_valid', 'All Valid'),
            ('has_errors', 'Has Validation Errors'),
            ('mixed', 'Mixed Status'),
        )
    
    def queryset(self, request, queryset):
        if self.value() == 'all_valid':
            return queryset.filter(is_valid=True)
        elif self.value() == 'has_errors':
            return queryset.filter(is_valid=False)
        return queryset


# ============================================================
# CUSTOM ACTIONS
# ============================================================

@admin.action(description='Mark selected batches as submitted for approval')
def make_submitted(modeladmin, request, queryset):
    updated = queryset.filter(status=models.Batch.Status.DRAFT).update(
        status=models.Batch.Status.PENDING_APPROVAL,
        submitted_at=timezone.now()
    )
    modeladmin.message_user(request, f'{updated} batches submitted for approval.')


@admin.action(description='Approve selected batches')
def approve_batches(modeladmin, request, queryset):
    updated = queryset.filter(status=models.Batch.Status.PENDING_APPROVAL).update(
        status=models.Batch.Status.APPROVED
    )
    modeladmin.message_user(request, f'{updated} batches approved.')


@admin.action(description='Reject selected batches')
def reject_batches(modeladmin, request, queryset):
    updated = queryset.filter(status=models.Batch.Status.PENDING_APPROVAL).update(
        status=models.Batch.Status.REJECTED
    )
    modeladmin.message_user(request, f'{updated} batches rejected.')


@admin.action(description='Process selected batches')
def process_batches(modeladmin, request, queryset):
    updated = queryset.filter(status=models.Batch.Status.APPROVED).update(
        status=models.Batch.Status.PROCESSED,
        processed_at=timezone.now()
    )
    modeladmin.message_user(request, f'{updated} batches processed.')


@admin.action(description='Cancel selected batches')
def cancel_batches(modeladmin, request, queryset):
    updated = queryset.exclude(status=models.Batch.Status.PROCESSED).update(
        status=models.Batch.Status.CANCELLED
    )
    modeladmin.message_user(request, f'{updated} batches cancelled.')


@admin.action(description='Download CSV for selected batches')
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
        if db_field.name == "user":
            kwargs["queryset"] = User.objects.filter(is_active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class BatchApprovalGroupInline(admin.TabularInline):
    model = models.BatchApprovalGroup
    fields = ['group_order', 'group_name', 'required_approvals', 'is_approved']
    extra = 1
    show_change_link = True
    classes = ['collapse']


class BatchSupportingDocumentInline(admin.TabularInline):
    model = models.BatchSupportingDocument
    fields = ['label', 'original_filename', 'file_size_display', 'uploaded_at', 'download_link']
    readonly_fields = ['uploaded_at', 'file_size_display', 'download_link']
    extra = 1
    classes = ['collapse']
    
    def file_size_display(self, obj):
        if obj.file_size < 1024:
            return f"{obj.file_size} B"
        elif obj.file_size < 1048576:
            return f"{obj.file_size / 1024:.1f} KB"
        else:
            return f"{obj.file_size / 1048576:.1f} MB"
    file_size_display.short_description = 'File Size'
    
    def download_link(self, obj):
        if obj.document_data:
            return format_html('<span style="color: #2563eb;">Stored in DB</span>')
        return '-'
    download_link.short_description = 'Action'


class BatchAuditLogInline(admin.TabularInline):
    model = models.BatchAuditLog
    fields = ['action', 'performed_by', 'performed_at', 'ip_address', 'action_details']
    readonly_fields = ['action', 'performed_by', 'performed_at', 'ip_address', 'action_details']
    extra = 0
    can_delete = False
    max_num = 0
    classes = ['collapse']
    
    def action_details(self, obj):
        if obj.details:
            details_html = '<details><summary>View Details</summary><pre style="font-size: 11px;">'
            import json
            details_html += json.dumps(obj.details, indent=2)
            details_html += '</pre></details>'
            return format_html(details_html)
        return '-'
    action_details.short_description = 'Details'


# ============================================================
# MODEL ADMIN CLASSES
# ============================================================

@admin.register(models.Batch)
class BatchAdmin(admin.ModelAdmin):
    list_display = [
        'reference_number', 'name_badge', 'payment_type_badge', 
        'total_amount_display', 'stats_badge', 'status_badge', 
        'progress_indicator', 'created_at'
    ]
    list_filter = ['status', 'payment_type', 'created_at', ApprovalStatusFilter]
    search_fields = ['reference_number', 'name', 'description', 'created_by__username']
    readonly_fields = [
        'reference_number', 'created_at', 'updated_at', 'submitted_at', 
        'processed_at', 'file_hash', 'file_info_display'
    ]
    inlines = [
        BatchTransactionInline, BatchApprovalGroupInline, 
        BatchSupportingDocumentInline, BatchAuditLogInline
    ]
    actions = [
        make_submitted, approve_batches, reject_batches, 
        process_batches, cancel_batches, download_csv_files
    ]
    
    fieldsets = (
        ('Basic Information', {
            'fields': ('name', 'reference_number', 'payment_type', 'description'),
            'classes': ('wide',)
        }),
        ('File Information', {
            'fields': ('original_filename', 'file_size_display', 'file_hash', 'file_info_display'),
            'classes': ('collapse',)
        }),
        ('Statistics', {
            'fields': (
                'total_amount_display', 'total_transactions', 
                'valid_transactions', 'invalid_transactions'
            ),
            'classes': ('wide',)
        }),
        ('Timeline', {
            'fields': ('status', 'created_by', 'created_at', 'submitted_at', 'processed_at', 'updated_at'),
            'classes': ('wide',)
        }),
    )
    
    def get_queryset(self, request):
        return super().get_queryset(request).select_related('created_by').prefetch_related('approval_groups', 'transactions')
    
    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        obj.save()
    
    def delete_queryset(self, request, queryset):
        queryset.delete()
    
    # Display methods - ALL FIXED with safe_number_format
    def name_badge(self, obj):
        return mark_safe(
            f'<strong style="color: #2563eb;">{obj.name[:50]}</strong><br>'
            f'<span style="font-size: 10px; color: #6b7280;">{obj.reference_number}</span>'
        )
    name_badge.short_description = 'Batch'
    
    def payment_type_badge(self, obj):
        colors = {
            'salary': '#10b981', 'staff_loan': '#3b82f6', 'loan_disbursement': '#3b82f6',
            'group_loan': '#8b5cf6', 'business_loan': '#8b5cf6', 'supplier': '#8b5cf6',
            'commission': '#06b6d4', 'refund': '#ef4444', 'savings_withdrawal': '#f59e0b',
            'customer_settlement': '#10b981', 'operational': '#6b7280', 'utility': '#84cc16',
            'other': '#6b7280'
        }
        color = colors.get(obj.payment_type, '#6b7280')
        return mark_safe(
            f'<span style="background-color: {color}20; color: {color}; padding: 2px 8px; border-radius: 12px; font-size: 11px; font-weight: 500;">{obj.get_payment_type_display()}</span>'
        )
    payment_type_badge.short_description = 'Payment Type'
    
    def total_amount_display(self, obj):
        """Safely display total amount with proper formatting"""
        amount = safe_number_format(obj.total_amount, 0)
        return mark_safe(f'<strong style="font-size: 14px; color: #1f2937;">MWK {amount:,.2f}</strong>')
    total_amount_display.short_description = 'Total Amount'
    total_amount_display.admin_order_field = 'total_amount'
    
    def file_size_display(self, obj):
        if obj.file_size < 1024:
            return f"{obj.file_size} B"
        elif obj.file_size < 1048576:
            return f"{obj.file_size / 1024:.1f} KB"
        else:
            return f"{obj.file_size / 1048576:.1f} MB"
    file_size_display.short_description = 'File Size'
    
    def file_info_display(self, obj):
        if obj.original_filename:
            return mark_safe(
                f'<div><strong>File:</strong> {obj.original_filename}</div>'
                f'<div><strong>Hash:</strong> <code>{obj.file_hash[:16] + "..." if obj.file_hash else "N/A"}</code></div>'
            )
        return 'No file uploaded'
    file_info_display.short_description = 'File Details'
    
    def stats_badge(self, obj):
        """FIXED: Display validation statistics with safe number conversion"""
        total = safe_int_format(obj.total_transactions, 0)
        valid = safe_int_format(obj.valid_transactions, 0)
        valid_percent = (valid / total * 100) if total > 0 else 0
        
        color = '#10b981' if valid_percent == 100 else '#f59e0b' if valid_percent >= 80 else '#ef4444'
        return mark_safe(
            f'<div><span style="color: {color};">✓ {valid}</span> / {total} valid</div>'
            f'<div style="font-size: 10px; color: #6b7280;">{valid_percent:.0f}% valid</div>'
        )
    stats_badge.short_description = 'Validation'
    
    def status_badge(self, obj):
        colors = {
            'draft': '#6b7280', 'pending_approval': '#f59e0b',
            'approved': '#10b981', 'rejected': '#ef4444',
            'processed': '#3b82f6', 'cancelled': '#9ca3af'
        }
        color = colors.get(obj.status, '#6b7280')
        icons = {
            'draft': '📝', 'pending_approval': '⏳', 'approved': '✅',
            'rejected': '❌', 'processed': '🚀', 'cancelled': '🚫'
        }
        return mark_safe(
            f'<span style="background-color: {color}20; color: {color}; padding: 2px 8px; border-radius: 12px; font-size: 11px; font-weight: 500;">{icons.get(obj.status, "📄")} {obj.get_status_display()}</span>'
        )
    status_badge.short_description = 'Status'
    
    def progress_indicator(self, obj):
        """Display approval progress as progress bar"""
        progress = obj.approval_progress
        if not progress:
            return mark_safe('<span style="color: #9ca3af;">No approval groups</span>')
        
        try:
            percentage = safe_number_format(progress.get('percentage', 0))
            completed = safe_int_format(progress.get('completed_groups', 0))
            total = safe_int_format(progress.get('total_groups', 0))
        except (TypeError, ValueError):
            return mark_safe('<span style="color: #ef4444;">Error</span>')
        
        color = '#ef4444' if percentage < 30 else '#f59e0b' if percentage < 70 else '#10b981'
        return mark_safe(
            f'<div style="width: 100px;">'
            f'<div style="background-color: #e5e7eb; border-radius: 10px; overflow: hidden;">'
            f'<div style="background-color: {color}; width: {percentage}%; height: 6px;"></div>'
            f'</div>'
            f'<span style="font-size: 10px;">{completed}/{total} groups</span>'
            f'</div>'
        )
    progress_indicator.short_description = 'Approval Progress'


@admin.register(models.BatchTransaction)
class BatchTransactionAdmin(admin.ModelAdmin):
    list_display = [
        'batch_link', 'row_number', 'source_account', 'beneficiary_account', 
        'amount_display', 'reference', 'validity_badge', 'status_badge', 'reconciliation_badge'
    ]
    list_filter = ['is_valid', 'status', 'reconciliation_status', TransactionValidityFilter]
    search_fields = ['source_account', 'beneficiary_account', 'reference', 'batch__reference_number']
    readonly_fields = ['created_at', 'updated_at', 'validation_errors_display']
    list_select_related = ['batch']
    
    fieldsets = (
        ('Transaction Details', {
            'fields': ('batch', 'row_number', 'source_account', 'beneficiary_account', 'amount', 'reference')
        }),
        ('Additional Information', {
            'fields': ('beneficiary_name', 'narration'),
            'classes': ('collapse',)
        }),
        ('Validation', {
            'fields': ('is_valid', 'validation_errors_display', 'validated_by', 'validated_at'),
            'classes': ('wide',)
        }),
        ('Processing', {
            'fields': ('status', 'processing_message', 'processed_by', 'processed_at'),
            'classes': ('collapse',)
        }),
        ('Reconciliation', {
            'fields': ('external_reference', 'reconciliation_status'),
            'classes': ('collapse',)
        }),
        ('Timestamps', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',)
        }),
    )
    
    def batch_link(self, obj):
        url = reverse('admin:batchProcessing_batch_change', args=[obj.batch.pk])
        return mark_safe(f'<a href="{url}">{obj.batch.reference_number}</a>')
    batch_link.short_description = 'Batch'
    
    def amount_display(self, obj):
        """Safely display amount with proper formatting"""
        amount = safe_number_format(obj.amount, 0)
        return mark_safe(f'<strong>MWK {amount:,.2f}</strong>')
    amount_display.short_description = 'Amount'
    
    def validity_badge(self, obj):
        if obj.is_valid:
            return mark_safe('<span style="color: #10b981;">✓ Valid</span>')
        error_count = len(obj.validation_errors) if obj.validation_errors else 0
        error_msg = '; '.join(obj.validation_errors) if obj.validation_errors else 'Unknown errors'
        return mark_safe(f'<span style="color: #ef4444;" title="{error_msg}">✗ Invalid ({error_count})</span>')
    validity_badge.short_description = 'Validity'
    
    def status_badge(self, obj):
        colors = {
            'pending': '#6b7280', 'processing': '#3b82f6',
            'completed': '#10b981', 'failed': '#ef4444',
        }
        color = colors.get(obj.status, '#6b7280')
        return mark_safe(
            f'<span style="background-color: {color}20; color: {color}; padding: 2px 8px; border-radius: 12px; font-size: 10px;">{obj.get_status_display()}</span>'
        )
    status_badge.short_description = 'Status'
    
    def reconciliation_badge(self, obj):
        colors = {
            'pending': '#6b7280', 'matched': '#3b82f6',
            'reconciled': '#10b981', 'failed': '#ef4444'
        }
        color = colors.get(obj.reconciliation_status, '#6b7280')
        return mark_safe(
            f'<span style="background-color: {color}20; color: {color}; padding: 2px 6px; border-radius: 10px; font-size: 9px;">{obj.get_reconciliation_status_display()}</span>'
        )
    reconciliation_badge.short_description = 'Recon.'
    
    def validation_errors_display(self, obj):
        if obj.validation_errors:
            errors_html = '<ul style="margin: 0; padding-left: 20px;">'
            for error in obj.validation_errors:
                errors_html += f'<li style="color: #ef4444;">{error}</li>'
            errors_html += '</ul>'
            return mark_safe(errors_html)
        return mark_safe('<span style="color: #10b981;">✓ No validation errors</span>')
    validation_errors_display.short_description = 'Validation Errors'


@admin.register(models.BatchApprovalGroup)
class BatchApprovalGroupAdmin(admin.ModelAdmin):
    list_display = [
        'batch_link', 'group_order', 'group_name_badge', 
        'required_approvals', 'approvals_count_display', 'status_badge'
    ]
    list_filter = ['is_approved']
    search_fields = ['group_name', 'batch__reference_number']
    list_select_related = ['batch']
    
    def batch_link(self, obj):
        url = reverse('admin:batchProcessing_batch_change', args=[obj.batch.pk])
        return mark_safe(f'<a href="{url}">{obj.batch.reference_number}</a>')
    batch_link.short_description = 'Batch'
    
    def group_name_badge(self, obj):
        return mark_safe(f'<strong>Group {obj.group_order}</strong><br><span style="font-size: 10px;">{obj.group_name}</span>')
    group_name_badge.short_description = 'Group'
    
    def approvals_count_display(self, obj):
        return mark_safe(f'<span style="font-weight: bold;">{obj.approvals_count}</span> / {obj.required_approvals} approvals')
    approvals_count_display.short_description = 'Approvals'
    
    def status_badge(self, obj):
        if obj.is_approved:
            return mark_safe('<span style="color: #10b981;">✓ Approved</span>')
        return mark_safe('<span style="color: #f59e0b;">⏳ Pending</span>')
    status_badge.short_description = 'Status'


@admin.register(models.BatchApprovalMember)
class BatchApprovalMemberAdmin(admin.ModelAdmin):
    list_display = [
        'group_link', 'full_name', 'title', 'initials', 
        'status_badge', 'approved_at_display', 'delegation_info'
    ]
    list_filter = ['has_approved']
    search_fields = ['user__username', 'user__first_name', 'user__last_name', 'approval_group__group_name']
    list_select_related = ['approval_group', 'user', 'delegated_to']
    readonly_fields = ['full_name', 'title', 'initials', 'created_at']
    
    def group_link(self, obj):
        url = reverse('admin:batchProcessing_batchapprovalgroup_change', args=[obj.approval_group.pk])
        return mark_safe(f'<a href="{url}">{obj.approval_group.group_name}</a>')
    group_link.short_description = 'Group'
    
    def status_badge(self, obj):
        if obj.has_approved:
            approved_time = obj.approved_at.strftime('%Y-%m-%d %H:%M') if obj.approved_at else ''
            return mark_safe(f'<span style="color: #10b981;">✓ Approved</span><br><span style="font-size: 9px;">{approved_time}</span>')
        return mark_safe('<span style="color: #f59e0b;">⏳ Pending</span>')
    status_badge.short_description = 'Status'
    
    def approved_at_display(self, obj):
        if obj.approved_at:
            return obj.approved_at.strftime('%Y-%m-%d %H:%M')
        return '-'
    approved_at_display.short_description = 'Approved At'
    
    def delegation_info(self, obj):
        if obj.delegated_to:
            return mark_safe(f'<span style="color: #8b5cf6;">→ Delegated to {obj.delegated_to.get_full_name() or obj.delegated_to.username}</span>')
        return '-'
    delegation_info.short_description = 'Delegation'


@admin.register(models.BatchSupportingDocument)
class BatchSupportingDocumentAdmin(admin.ModelAdmin):
    list_display = [
        'batch_link', 'label_badge', 'original_filename_trunc', 
        'file_size_display', 'uploaded_by', 'uploaded_at_display', 'download_link'
    ]
    list_filter = ['file_type', 'uploaded_at']
    search_fields = ['label', 'original_filename', 'batch__reference_number']
    list_select_related = ['batch', 'uploaded_by']
    readonly_fields = ['uploaded_at', 'file_hash', 'file_size_display']
    
    fieldsets = (
        ('Document Information', {
            'fields': ('batch', 'label', 'original_filename', 'file_type')
        }),
        ('File Details', {
            'fields': ('file_size_display', 'file_hash'),
            'classes': ('collapse',)
        }),
        ('Audit', {
            'fields': ('uploaded_by', 'uploaded_at'),
            'classes': ('collapse',)
        }),
    )
    
    def batch_link(self, obj):
        url = reverse('admin:batchProcessing_batch_change', args=[obj.batch.pk])
        return mark_safe(f'<a href="{url}">{obj.batch.reference_number}</a>')
    batch_link.short_description = 'Batch'
    
    def label_badge(self, obj):
        return mark_safe(f'<strong>{obj.label}</strong>')
    label_badge.short_description = 'Label'
    
    def original_filename_trunc(self, obj):
        return obj.original_filename[:50] + '...' if len(obj.original_filename) > 50 else obj.original_filename
    original_filename_trunc.short_description = 'Filename'
    
    def file_size_display(self, obj):
        if obj.file_size < 1024:
            return f"{obj.file_size} B"
        elif obj.file_size < 1048576:
            return f"{obj.file_size / 1024:.1f} KB"
        else:
            return f"{obj.file_size / 1048576:.1f} MB"
    file_size_display.short_description = 'File Size'
    
    def uploaded_at_display(self, obj):
        return obj.uploaded_at.strftime('%Y-%m-%d %H:%M')
    uploaded_at_display.short_description = 'Uploaded'
    
    def download_link(self, obj):
        if obj.document_data:
            return mark_safe('<span style="color: #2563eb;">Stored in DB</span>')
        return '-'
    download_link.short_description = 'Download'


@admin.register(models.BatchAuditLog)
class BatchAuditLogAdmin(admin.ModelAdmin):
    list_display = [
        'batch_link', 'action_badge', 'performed_by', 
        'performed_at_display', 'ip_address', 'request_id_short'
    ]
    list_filter = ['action', 'performed_at', 'is_reviewed']
    search_fields = ['batch__reference_number', 'performed_by__username', 'ip_address', 'request_id']
    readonly_fields = [
        'action', 'performed_by', 'performed_at', 'ip_address', 
        'user_agent', 'details', 'request_id', 'is_reviewed_display'
    ]
    list_select_related = ['batch', 'performed_by']
    
    fieldsets = (
        ('Audit Information', {
            'fields': ('batch', 'action', 'performed_by', 'performed_at')
        }),
        ('Technical Details', {
            'fields': ('ip_address', 'user_agent', 'request_id'),
            'classes': ('collapse',)
        }),
        ('Changes', {
            'fields': ('details', 'previous_state', 'new_state'),
            'classes': ('wide',)
        }),
        ('Review Status', {
            'fields': ('is_reviewed_display', 'reviewed_by', 'reviewed_at', 'review_comments'),
            'classes': ('collapse',)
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
        return mark_safe(f'<a href="{url}">{obj.batch.reference_number}</a>')
    batch_link.short_description = 'Batch'
    
    def action_badge(self, obj):
        colors = {
            'create': '#10b981', 'submit': '#3b82f6', 'approve': '#10b981',
            'reject': '#ef4444', 'process': '#8b5cf6', 'cancel': '#6b7280',
            'upload_document': '#06b6d4', 'delete_document': '#ef4444',
            'approve_group': '#10b981', 'approve_member': '#10b981'
        }
        color = colors.get(obj.action, '#6b7280')
        return mark_safe(
            f'<span style="background-color: {color}20; color: {color}; padding: 2px 8px; border-radius: 12px; font-size: 11px;">{obj.get_action_display()}</span>'
        )
    action_badge.short_description = 'Action'
    
    def performed_at_display(self, obj):
        return obj.performed_at.strftime('%Y-%m-%d %H:%M:%S')
    performed_at_display.short_description = 'Time'
    
    def request_id_short(self, obj):
        return str(obj.request_id)[:8] + '...'
    request_id_short.short_description = 'Request ID'
    
    def is_reviewed_display(self, obj):
        if obj.is_reviewed:
            reviewer = obj.reviewed_by.get_full_name() if obj.reviewed_by else 'Unknown'
            reviewed_time = obj.reviewed_at.strftime('%Y-%m-%d %H:%M') if obj.reviewed_at else 'N/A'
            return mark_safe(f'<span style="color: #10b981;">✓ Reviewed by {reviewer} on {reviewed_time}</span>')
        return mark_safe('<span style="color: #f59e0b;">⏳ Pending Review</span>')
    is_reviewed_display.short_description = 'Review Status'


@admin.register(models.BatchComment)
class BatchCommentAdmin(admin.ModelAdmin):
    list_display = [
        'batch_link', 'user', 'comment_preview', 
        'created_at_display', 'is_deleted_badge', 'reply_count'
    ]
    list_filter = ['is_deleted', 'created_at']
    search_fields = ['comment', 'batch__reference_number', 'user__username']
    list_select_related = ['batch', 'user', 'parent']
    readonly_fields = ['created_at', 'updated_at', 'edited_at']
    
    def batch_link(self, obj):
        url = reverse('admin:batchProcessing_batch_change', args=[obj.batch.pk])
        return mark_safe(f'<a href="{url}">{obj.batch.reference_number}</a>')
    batch_link.short_description = 'Batch'
    
    def comment_preview(self, obj):
        comment_text = obj.comment[:100]
        if len(obj.comment) > 100:
            comment_text += '...'
        if obj.is_deleted:
            return mark_safe(f'<span style="color: #9ca3af; text-decoration: line-through;">[Deleted] {comment_text}</span>')
        return mark_safe(comment_text)
    comment_preview.short_description = 'Comment'
    
    def created_at_display(self, obj):
        return obj.created_at.strftime('%Y-%m-%d %H:%M')
    created_at_display.short_description = 'Created'
    
    def is_deleted_badge(self, obj):
        if obj.is_deleted:
            return mark_safe('<span style="color: #ef4444;">✓ Deleted</span>')
        return mark_safe('<span style="color: #10b981;">Active</span>')
    is_deleted_badge.short_description = 'Status'
    
    def reply_count(self, obj):
        count = obj.replies.filter(is_deleted=False).count()
        return count if count > 0 else '-'
    reply_count.short_description = 'Replies'
    
    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            reply_count=Count('replies', filter=Q(replies__is_deleted=False))
        )


@admin.register(models.BatchApprover)
class BatchApproverAdmin(admin.ModelAdmin):
    list_display = ['user', 'full_name', 'email', 'is_active', 'created_at']
    list_filter = ['is_active', 'created_at']
    search_fields = ['user__username', 'user__first_name', 'user__last_name', 'user__email']
    list_select_related = ['user']
    readonly_fields = ['created_at']
    
    fieldsets = (
        ('Approver Information', {
            'fields': ('user', 'is_active')
        }),
        ('Audit', {
            'fields': ('created_by', 'created_at'),
            'classes': ('collapse',)
        }),
    )
    
    def full_name(self, obj):
        return obj.user.get_full_name()
    full_name.short_description = 'Full Name'
    
    def email(self, obj):
        return obj.user.email
    email.short_description = 'Email'
    
    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        obj.save()
    
    def get_queryset(self, request):
        return super().get_queryset(request).select_related('user')