# admin.py — vfmBatchProcessing
# Full professional implementation with corrected URL reversals

import io
import json
import re
import zipfile
from decimal import Decimal

from django.contrib import admin, messages
from django.contrib.admin import SimpleListFilter
from django.contrib.auth import get_user_model
from django.db.models import Count, Q
from django.http import HttpResponse, HttpResponseRedirect
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from . import models

User = get_user_model()

# ─────────────────────────────────────────────
# APP LABEL  (must match INSTALLED_APPS entry)
# ─────────────────────────────────────────────
# Django lowercases the app label for admin URL names.
# Our app is registered as 'vfmBatchProcessing', so the
# admin label becomes 'vfmbatchprocessing'.
APP_LABEL = "vfmbatchprocessing"


def _admin_url(model_name: str, pk, action: str = "change") -> str:
    """
    Build an admin change/delete URL safely.

    Uses the canonical ``APP_LABEL`` constant so that renaming or
    refactoring the app only requires touching one place.  Returns
    an empty string (rather than raising) if the URL cannot be
    resolved, which prevents the entire change-list from crashing
    when a single record's FK target hasn't been registered yet.
    """
    view_name = f"admin:{APP_LABEL}_{model_name}_{action}"
    try:
        return reverse(view_name, args=[pk])
    except NoReverseMatch:
        return ""


# ═══════════════════════════════════════════════════════════════
# HELPER UTILITIES
# ═══════════════════════════════════════════════════════════════

def safe_number(value, default: float = 0.0) -> float:
    """Convert *value* to float, stripping any non-numeric characters."""
    if value is None:
        return float(default)
    if isinstance(value, (int, float, Decimal)):
        try:
            return float(value)
        except (TypeError, ValueError):
            return float(default)
    cleaned = re.sub(r"[^\d.-]", "", str(value))
    try:
        return float(cleaned) if cleaned else float(default)
    except (TypeError, ValueError):
        return float(default)


def safe_int(value, default: int = 0) -> int:
    return int(safe_number(value, default))


def humanize_bytes(size_bytes: int) -> str:
    if size_bytes < 1_024:
        return f"{size_bytes} B"
    if size_bytes < 1_048_576:
        return f"{size_bytes / 1_024:.1f} KB"
    return f"{size_bytes / 1_048_576:.1f} MB"


# ═══════════════════════════════════════════════════════════════
# DESIGN TOKENS  (single source of truth for colours / badges)
# ═══════════════════════════════════════════════════════════════

STATUS_COLORS: dict[str, str] = {
    # Batch
    "draft":            "#6b7280",
    "pending_approval": "#d97706",
    "approved":         "#059669",
    "pending_retry":    "#f59e0b",
    "rejected":         "#dc2626",
    "processed":        "#2563eb",
    "completed":        "#059669",
    "failed":           "#dc2626",
    "cancelled":        "#9ca3af",
    "uploaded":         "#2563eb",
    "results_applied":  "#059669",
    "manual_review":    "#d97706",
    "created":          "#6b7280",
    # Transaction
    "pending":          "#6b7280",
    "processing":       "#2563eb",
    "completed":        "#059669",
    "failed":           "#dc2626",
    # Reconciliation
    "matched":          "#2563eb",
    "reconciled":       "#059669",
}

PAYMENT_TYPE_COLORS: dict[str, str] = {
    "salary":               "#059669",
    "staff_loan":           "#2563eb",
    "loan_disbursement":    "#2563eb",
    "group_loan":           "#7c3aed",
    "business_loan":        "#7c3aed",
    "supplier":             "#7c3aed",
    "commission":           "#0891b2",
    "refund":               "#dc2626",
    "savings_withdrawal":   "#d97706",
    "customer_settlement":  "#059669",
    "operational":          "#6b7280",
    "utility":              "#65a30d",
    "other":                "#6b7280",
}

ACTION_COLORS: dict[str, str] = {
    "create":           "#059669",
    "update":           "#0891b2",
    "submit":           "#2563eb",
    "approve":          "#059669",
    "approve_group":    "#059669",
    "approve_member":   "#059669",
    "reject":           "#dc2626",
    "process":          "#7c3aed",
    "cancel":           "#6b7280",
    "upload_document":  "#0891b2",
    "delete_document":  "#dc2626",
    "download_csv":     "#2563eb",
}


def pill(text: str, color: str, size: int = 11) -> str:
    """Small rounded badge with a tinted background."""
    return mark_safe(
        f'<span style="'
        f"background:{color}1a;"
        f"color:{color};"
        f"padding:2px 9px;"
        f"border-radius:12px;"
        f"font-size:{size}px;"
        f"font-weight:600;"
        f'letter-spacing:.02em;">'
        f"{text}</span>"
    )


def dot(color: str, text: str) -> str:
    """Coloured dot + label — good for boolean-ish statuses."""
    return mark_safe(
        f'<span style="display:inline-flex;align-items:center;gap:5px;">'
        f'<span style="width:7px;height:7px;border-radius:50%;'
        f'background:{color};flex-shrink:0;"></span>'
        f'<span style="color:#111827;">{text}</span>'
        f"</span>"
    )


def mwk(amount) -> str:
    """Format *amount* as a right-aligned MWK currency string."""
    return mark_safe(
        f'<span style="font-weight:600;font-variant-numeric:tabular-nums;">'
        f"MWK {safe_number(amount):,.2f}</span>"
    )


# ═══════════════════════════════════════════════════════════════
# CUSTOM LIST FILTERS
# ═══════════════════════════════════════════════════════════════

class ApprovalStatusFilter(SimpleListFilter):
    title = "Approval progress"
    parameter_name = "approval_progress"

    def lookups(self, request, model_admin):
        return [
            ("pending",       "Pending approval"),
            ("partial",       "Partially approved"),
            ("fully_approved","Fully approved"),
        ]

    def queryset(self, request, queryset):
        if self.value() == "pending":
            return queryset.filter(
                approval_groups__is_approved=False
            ).distinct()
        if self.value() == "fully_approved":
            return (
                queryset
                .annotate(
                    _total_grp=Count("approval_groups", distinct=True),
                    _done_grp=Count(
                        "approval_groups",
                        filter=Q(approval_groups__is_approved=True),
                        distinct=True,
                    ),
                )
                .filter(_total_grp__gt=0, _total_grp=models.F("_done_grp"))
            )
        return queryset


class TransactionValidityFilter(SimpleListFilter):
    title = "Validity"
    parameter_name = "validity"

    def lookups(self, request, model_admin):
        return [("all_valid", "All valid"), ("has_errors", "Has errors")]

    def queryset(self, request, queryset):
        if self.value() == "all_valid":
            return queryset.filter(is_valid=True)
        if self.value() == "has_errors":
            return queryset.filter(is_valid=False)
        return queryset


# ═══════════════════════════════════════════════════════════════
# BULK ACTIONS
# ═══════════════════════════════════════════════════════════════

@admin.action(description="Submit selected batches for approval")
def action_submit(modeladmin, request, queryset):
    n = queryset.filter(status=models.Batch.Status.DRAFT).update(
        status=models.Batch.Status.PENDING_APPROVAL,
        submitted_at=timezone.now(),
    )
    modeladmin.message_user(request, f"{n} batch(es) submitted for approval.")


@admin.action(description="Approve selected batches")
def action_approve(modeladmin, request, queryset):
    n = queryset.filter(status=models.Batch.Status.PENDING_APPROVAL).update(
        status=models.Batch.Status.APPROVED
    )
    modeladmin.message_user(request, f"{n} batch(es) approved.")


@admin.action(description="Reject selected batches")
def action_reject(modeladmin, request, queryset):
    n = queryset.filter(status=models.Batch.Status.PENDING_APPROVAL).update(
        status=models.Batch.Status.REJECTED
    )
    modeladmin.message_user(request, f"{n} batch(es) rejected.")


@admin.action(description="Process selected batches")
def action_process(modeladmin, request, queryset):
    n = queryset.filter(status=models.Batch.Status.APPROVED).update(
        status=models.Batch.Status.PROCESSED,
        processed_at=timezone.now(),
    )
    modeladmin.message_user(request, f"{n} batch(es) processed.")


@admin.action(description="Cancel selected batches")
def action_cancel(modeladmin, request, queryset):
    n = queryset.exclude(status=models.Batch.Status.PROCESSED).update(
        status=models.Batch.Status.CANCELLED
    )
    modeladmin.message_user(request, f"{n} batch(es) cancelled.")


@admin.action(description="Delete selected batches and all related batch records")
def delete_batch_tree(batch):
    batch.comments.all().delete()
    batch.audit_logs.all().delete()
    batch.supporting_documents.all().delete()
    batch.t24_submissions.all().delete()
    batch.approval_groups.all().delete()
    batch.transactions.all().delete()
    batch.delete()


def action_force_delete_batches(modeladmin, request, queryset):
    count = queryset.count()
    for batch in queryset:
        delete_batch_tree(batch)
    modeladmin.message_user(request, f"{count} batch(es) and their related records were deleted.")


@admin.action(description="Download CSV files for selected batches (.zip)")
def action_download_csv(modeladmin, request, queryset):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for batch in queryset:
            if batch.csv_content:
                fname = f"{batch.reference_number}_{batch.original_filename or 'data.csv'}"
                zf.writestr(fname, bytes(batch.csv_content))
    buf.seek(0)
    response = HttpResponse(buf, content_type="application/zip")
    response["Content-Disposition"] = (
        f'attachment; filename="batches_{timezone.now().date()}.zip"'
    )
    return response


# ═══════════════════════════════════════════════════════════════
# INLINE CLASSES
# ═══════════════════════════════════════════════════════════════

class BatchTransactionInline(admin.TabularInline):
    model = models.BatchTransaction
    fields = [
        "row_number", "source_account", "credited_account",
        "amount", "reference", "is_valid", "status",
    ]
    readonly_fields = [
        "row_number", "source_account", "credited_account",
        "amount", "reference",
    ]
    extra = 0
    can_delete = False
    show_change_link = True
    classes = ["collapse"]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("batch")


class BatchApprovalGroupInline(admin.TabularInline):
    model = models.BatchApprovalGroup
    fields = ["group_order", "group_name", "required_approvals", "is_approved"]
    extra = 1
    show_change_link = True
    classes = ["collapse"]


class BatchApprovalMemberInline(admin.TabularInline):
    model = models.BatchApprovalMember
    fields = ["user", "has_approved", "approved_at", "comments"]
    readonly_fields = ["approved_at"]
    extra = 1
    classes = ["collapse"]

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "user":
            kwargs["queryset"] = User.objects.filter(is_active=True).order_by(
                "first_name", "last_name"
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class BatchT24ResultRecordInline(admin.TabularInline):
    model = models.BatchT24ResultRecord
    fields = [
        "row_number", "status_display", "ft_id", "debit_acct_no",
        "credit_acct_no", "debit_amount", "credit_currency", "credit_customer",
    ]
    readonly_fields = fields
    extra = 0
    can_delete = False
    show_change_link = True
    classes = ["collapse"]
    verbose_name = "T24 result record"
    verbose_name_plural = "T24 result records"

    @admin.display(description="Status", ordering="status")
    def status_display(self, obj):
        return pill(obj.status.title(), STATUS_COLORS.get(obj.status, "#6b7280"))


class BatchSupportingDocumentInline(admin.TabularInline):
    model = models.BatchSupportingDocument
    fields = ["label", "original_filename", "file_size_display", "uploaded_at", "storage_note"]
    readonly_fields = ["uploaded_at", "file_size_display", "storage_note"]
    extra = 1
    classes = ["collapse"]

    @admin.display(description="Size")
    def file_size_display(self, obj):
        return humanize_bytes(obj.file_size)

    @admin.display(description="Storage")
    def storage_note(self, obj):
        if obj.document_data:
            return mark_safe('<span style="color:#2563eb;">DB</span>')
        return "—"


class BatchAuditLogInline(admin.TabularInline):
    model = models.BatchAuditLog
    fields = ["action", "performed_by", "performed_at", "ip_address", "details_summary"]
    readonly_fields = ["action", "performed_by", "performed_at", "ip_address", "details_summary"]
    extra = 0
    can_delete = False
    max_num = 0
    classes = ["collapse"]

    @admin.display(description="Details")
    def details_summary(self, obj):
        if not obj.details:
            return "—"
        rendered = json.dumps(obj.details, indent=2)
        return mark_safe(
            f"<details><summary style='cursor:pointer;color:#2563eb;'>View</summary>"
            f"<pre style='font-size:11px;margin-top:4px;'>{rendered}</pre></details>"
        )


# ═══════════════════════════════════════════════════════════════
# BATCH ADMIN
# ═══════════════════════════════════════════════════════════════

class AllowBatchTestDeleteMixin:
    """Temporarily allow staff to delete batch-related records from admin for testing."""

    def has_delete_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_staff


@admin.register(models.Batch)
class BatchAdmin(admin.ModelAdmin):
    list_display = [
        "reference_number",
        "name_display",
        "payment_type_display",
        "total_amount_display",
        "validation_summary",
        "status_display",
        "approval_progress_display",
        "created_at",
    ]
    list_filter = ["status", "payment_type", "created_at", ApprovalStatusFilter]
    search_fields = ["reference_number", "name", "description", "created_by__username"]
    readonly_fields = [
        "reference_number", "created_at", "updated_at", "submitted_at",
        "processed_at", "file_hash", "file_info_display",
        "total_amount_display", "file_size_display",
    ]
    inlines = [
        BatchTransactionInline,
        BatchApprovalGroupInline,
        BatchSupportingDocumentInline,
        BatchT24ResultRecordInline,
        BatchAuditLogInline,
    ]
    actions = [
        action_submit, action_approve, action_reject,
        action_process, action_cancel, action_download_csv,
        action_force_delete_batches,
    ]
    fieldsets = (
        ("Basic information", {
            "fields": ("name", "reference_number", "payment_type", "description"),
            "classes": ("wide",),
        }),
        ("File", {
            "fields": ("original_filename", "file_size_display", "file_hash", "file_info_display"),
            "classes": ("collapse",),
        }),
        ("Statistics", {
            "fields": (
                "total_amount_display", "total_transactions",
                "valid_transactions", "invalid_transactions",
            ),
            "classes": ("wide",),
        }),
        ("Lifecycle", {
            "fields": (
                "status", "created_by", "created_at",
                "submitted_at", "processed_at", "updated_at",
            ),
            "classes": ("wide",),
        }),
    )

    def get_queryset(self, request):
        return (
            super().get_queryset(request)
            .select_related("created_by")
            .prefetch_related("approval_groups", "transactions")
        )

    def has_delete_permission(self, request, obj=None):
        return request.user.is_active and request.user.is_staff

    def delete_model(self, request, obj):
        delete_batch_tree(obj)

    def delete_queryset(self, request, queryset):
        for batch in queryset:
            delete_batch_tree(batch)

    def response_delete(self, request, obj_display, obj_id):
        self.message_user(request, f"Batch {obj_display} was deleted with related records.", messages.SUCCESS)
        return HttpResponseRedirect("../../")

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        obj.save()

    # ── list columns ──────────────────────────────────────────

    @admin.display(description="Name", ordering="name")
    def name_display(self, obj):
        name = obj.name[:60]
        return mark_safe(f'<span style="font-weight:600;color:#111827;">{name}</span>')

    @admin.display(description="Payment type", ordering="payment_type")
    def payment_type_display(self, obj):
        color = PAYMENT_TYPE_COLORS.get(obj.payment_type, "#6b7280")
        return pill(obj.get_payment_type_display(), color)

    @admin.display(description="Total amount", ordering="total_amount")
    def total_amount_display(self, obj):
        return mwk(obj.total_amount)

    @admin.display(description="Transactions")
    def validation_summary(self, obj):
        total = safe_int(obj.total_transactions)
        valid = safe_int(obj.valid_transactions)
        pct   = (valid / total * 100) if total else 0
        color = "#059669" if pct == 100 else "#d97706" if pct >= 80 else "#dc2626"
        return mark_safe(
            f'<span style="color:{color};font-weight:500;">{valid}</span>'
            f'<span style="color:#6b7280;"> / {total}</span><br>'
            f'<span style="font-size:10px;color:#9ca3af;">{pct:.0f}% valid</span>'
        )

    @admin.display(description="Status", ordering="status")
    def status_display(self, obj):
        return pill(obj.get_status_display(), STATUS_COLORS.get(obj.status, "#6b7280"))

    @admin.display(description="Approvals")
    def approval_progress_display(self, obj):
        progress = obj.approval_progress
        if not progress:
            return mark_safe('<span style="color:#9ca3af;font-size:11px;">No groups</span>')
        pct       = safe_number(progress.get("percentage", 0))
        completed = safe_int(progress.get("completed_groups", 0))
        total     = safe_int(progress.get("total_groups", 0))
        color = "#dc2626" if pct < 30 else "#d97706" if pct < 100 else "#059669"
        return mark_safe(
            f'<div style="width:80px;height:5px;background:#e5e7eb;'
            f'border-radius:4px;overflow:hidden;margin-bottom:3px;">'
            f'<div style="width:{pct:.0f}%;height:100%;background:{color};"></div></div>'
            f'<span style="font-size:10px;color:#6b7280;">{completed} of {total} groups</span>'
        )

    # ── detail fields ─────────────────────────────────────────

    @admin.display(description="File size")
    def file_size_display(self, obj):
        return humanize_bytes(obj.file_size)

    @admin.display(description="File details")
    def file_info_display(self, obj):
        if not obj.original_filename:
            return "No file uploaded"
        hash_display = (obj.file_hash[:20] + "…") if obj.file_hash else "N/A"
        return mark_safe(
            f'<table style="font-size:13px;border-collapse:collapse;">'
            f'<tr><td style="padding:2px 12px 2px 0;color:#6b7280;">Filename</td>'
            f"<td>{obj.original_filename}</td></tr>"
            f'<tr><td style="padding:2px 12px 2px 0;color:#6b7280;">SHA-256</td>'
            f'<td><code style="font-size:12px;">{hash_display}</code></td></tr>'
            f"</table>"
        )


# ═══════════════════════════════════════════════════════════════
# BATCH TRANSACTION ADMIN
# ═══════════════════════════════════════════════════════════════

@admin.register(models.BatchTransaction)
class BatchTransactionAdmin(AllowBatchTestDeleteMixin, admin.ModelAdmin):
    list_display = [
        "batch_link", "row_number", "source_account", "credited_account",
        "amount_display", "reference", "validity_display",
        "status_display", "reconciliation_display",
    ]
    list_filter = ["is_valid", "status", "reconciliation_status", TransactionValidityFilter]
    search_fields = [
        "source_account", "credited_account", "reference",
        "batch__reference_number",
    ]
    readonly_fields = ["created_at", "updated_at", "validation_errors_display"]
    list_select_related = ["batch"]
    fieldsets = (
        ("Transaction", {
            "fields": (
                "batch", "row_number", "source_account",
                "credited_account", "amount", "reference",
            ),
        }),
        ("Additional details", {
            "fields": ("beneficiary_name", "narration"),
            "classes": ("collapse",),
        }),
        ("Validation", {
            "fields": (
                "is_valid", "validation_errors_display",
                "validated_by", "validated_at",
            ),
            "classes": ("wide",),
        }),
        ("Processing", {
            "fields": ("status", "processing_message", "processed_by", "processed_at"),
            "classes": ("collapse",),
        }),
        ("Reconciliation", {
            "fields": ("external_reference", "reconciliation_status"),
            "classes": ("collapse",),
        }),
        ("Timestamps", {
            "fields": ("created_at", "updated_at"),
            "classes": ("collapse",),
        }),
    )

    @admin.display(description="Batch")
    def batch_link(self, obj):
        url = _admin_url("batch", obj.batch_id)
        if url:
            return format_html('<a href="{}">{}</a>', url, obj.batch.reference_number)
        return obj.batch.reference_number

    @admin.display(description="Amount", ordering="amount")
    def amount_display(self, obj):
        return mwk(obj.amount)

    @admin.display(description="Validity", ordering="is_valid")
    def validity_display(self, obj):
        if obj.is_valid:
            return dot("#059669", "Valid")
        errors = obj.validation_errors or []
        tooltip = "; ".join(errors) if errors else "Unknown errors"
        return mark_safe(
            f'<span title="{tooltip}">'
            + dot("#dc2626", f"Invalid ({len(errors)})")
            + "</span>"
        )

    @admin.display(description="Status")
    def status_display(self, obj):
        return pill(obj.get_status_display(), STATUS_COLORS.get(obj.status, "#6b7280"), size=10)

    @admin.display(description="Reconciliation")
    def reconciliation_display(self, obj):
        return pill(
            obj.get_reconciliation_status_display(),
            STATUS_COLORS.get(obj.reconciliation_status, "#6b7280"),
            size=10,
        )

    @admin.display(description="Validation errors")
    def validation_errors_display(self, obj):
        if obj.validation_errors:
            items = "".join(
                f'<li style="color:#dc2626;margin-bottom:2px;">{e}</li>'
                for e in obj.validation_errors
            )
            return mark_safe(f'<ul style="margin:0;padding-left:18px;">{items}</ul>')
        return dot("#059669", "No errors")


# ═══════════════════════════════════════════════════════════════
# BATCH APPROVAL GROUP ADMIN
# ═══════════════════════════════════════════════════════════════

@admin.register(models.BatchApprovalGroup)
class BatchApprovalGroupAdmin(AllowBatchTestDeleteMixin, admin.ModelAdmin):
    list_display = [
        "batch_link", "group_order", "group_name",
        "required_approvals", "approvals_count_display", "status_display",
    ]
    list_filter  = ["is_approved"]
    search_fields = ["group_name", "batch__reference_number"]
    list_select_related = ["batch"]
    inlines = [BatchApprovalMemberInline]

    @admin.display(description="Batch")
    def batch_link(self, obj):
        url = _admin_url("batch", obj.batch_id)
        if url:
            return format_html('<a href="{}">{}</a>', url, obj.batch.reference_number)
        return obj.batch.reference_number

    @admin.display(description="Approvals")
    def approvals_count_display(self, obj):
        return mark_safe(
            f'<span style="font-weight:600;">{obj.approvals_count}</span>'
            f'<span style="color:#6b7280;"> / {obj.required_approvals}</span>'
        )

    @admin.display(description="Status")
    def status_display(self, obj):
        return dot("#059669", "Approved") if obj.is_approved else dot("#d97706", "Pending")


# ═══════════════════════════════════════════════════════════════
# BATCH APPROVAL MEMBER ADMIN
# ═══════════════════════════════════════════════════════════════

@admin.register(models.BatchApprovalMember)
class BatchApprovalMemberAdmin(AllowBatchTestDeleteMixin, admin.ModelAdmin):
    list_display = [
        "group_link",           # ← safe helper; no hard-coded URL string
        "member_name",
        "member_title",
        "member_initials",
        "status_display",
        "approved_at_display",
        "delegation_display",
    ]
    list_filter   = ["has_approved"]
    search_fields = [
        "user__username", "user__first_name", "user__last_name",
        "approval_group__group_name",
    ]
    list_select_related = ["approval_group", "user", "delegated_to"]
    readonly_fields = [
        "member_name", "member_title", "member_initials", "created_at",
    ]
    fieldsets = (
        ("Member", {
            "fields": (
                "approval_group", "user",
                "member_name", "member_title", "member_initials",
            ),
        }),
        ("Approval", {
            "fields": ("has_approved", "approved_at", "comments"),
        }),
        ("Delegation", {
            "fields": ("delegated_to", "delegated_at", "delegated_by"),
            "classes": ("collapse",),
        }),
        ("Audit", {
            "fields": ("created_at",),
            "classes": ("collapse",),
        }),
    )

    # ── safe group link ───────────────────────────────────────

    @admin.display(description="Group")
    def group_link(self, obj):
        """
        Link back to the approval-group change page.

        Uses _admin_url() so that a missing URL registration returns
        plain text instead of raising NoReverseMatch and crashing the
        entire change-list page.
        """
        url = _admin_url("batchapprovalgroup", obj.approval_group_id)
        label = obj.approval_group.group_name
        if url:
            return format_html('<a href="{}">{}</a>', url, label)
        return label

    # ── proxied model properties ──────────────────────────────

    @admin.display(description="Full name")
    def member_name(self, obj):
        return obj.full_name or "—"

    @admin.display(description="Title")
    def member_title(self, obj):
        return obj.title or "—"

    @admin.display(description="Initials")
    def member_initials(self, obj):
        return obj.initials or "—"

    # ── list badges ───────────────────────────────────────────

    @admin.display(description="Status")
    def status_display(self, obj):
        return dot("#059669", "Approved") if obj.has_approved else dot("#d97706", "Pending")

    @admin.display(description="Approved at")
    def approved_at_display(self, obj):
        return obj.approved_at.strftime("%Y-%m-%d %H:%M") if obj.approved_at else "—"

    @admin.display(description="Delegation")
    def delegation_display(self, obj):
        if obj.delegated_to:
            name = obj.delegated_to.get_full_name() or obj.delegated_to.username
            return mark_safe(f'<span style="color:#7c3aed;">→ {name}</span>')
        return "—"


# ═══════════════════════════════════════════════════════════════
# BATCH SUPPORTING DOCUMENT ADMIN
# ═══════════════════════════════════════════════════════════════

@admin.register(models.BatchSupportingDocument)
class BatchSupportingDocumentAdmin(AllowBatchTestDeleteMixin, admin.ModelAdmin):
    list_display = [
        "batch_link", "label", "filename_truncated",
        "file_size_display", "uploaded_by", "uploaded_at_display", "storage_note",
    ]
    list_filter   = ["file_type", "uploaded_at"]
    search_fields = ["label", "original_filename", "batch__reference_number"]
    list_select_related = ["batch", "uploaded_by"]
    readonly_fields = ["uploaded_at", "file_hash", "file_size_display"]
    fieldsets = (
        ("Document", {
            "fields": ("batch", "label", "original_filename", "file_type"),
        }),
        ("File details", {
            "fields": ("file_size_display", "file_hash"),
            "classes": ("collapse",),
        }),
        ("Audit", {
            "fields": ("uploaded_by", "uploaded_at"),
            "classes": ("collapse",),
        }),
    )

    @admin.display(description="Batch")
    def batch_link(self, obj):
        url = _admin_url("batch", obj.batch_id)
        if url:
            return format_html('<a href="{}">{}</a>', url, obj.batch.reference_number)
        return obj.batch.reference_number

    @admin.display(description="Filename")
    def filename_truncated(self, obj):
        n = obj.original_filename
        return (n[:52] + "…") if len(n) > 52 else n

    @admin.display(description="Size")
    def file_size_display(self, obj):
        return humanize_bytes(obj.file_size)

    @admin.display(description="Uploaded")
    def uploaded_at_display(self, obj):
        return obj.uploaded_at.strftime("%Y-%m-%d %H:%M")

    @admin.display(description="Storage")
    def storage_note(self, obj):
        if obj.document_data:
            return mark_safe('<span style="color:#2563eb;">Stored in DB</span>')
        return "—"


# ═══════════════════════════════════════════════════════════════
# BATCH AUDIT LOG ADMIN  (read-only)
# ═══════════════════════════════════════════════════════════════

@admin.register(models.BatchAuditLog)
class BatchAuditLogAdmin(AllowBatchTestDeleteMixin, admin.ModelAdmin):
    list_display = [
        "batch_link", "action_display", "performed_by",
        "performed_at_display", "ip_address", "request_id_short",
    ]
    list_filter   = ["action", "performed_at", "is_reviewed"]
    search_fields = [
        "batch__reference_number", "performed_by__username",
        "ip_address",
    ]
    readonly_fields = [
        "action", "performed_by", "performed_at", "ip_address",
        "user_agent", "details", "request_id", "review_status_display",
        "previous_state", "new_state",
    ]
    list_select_related = ["batch", "performed_by"]
    fieldsets = (
        ("Record", {
            "fields": ("batch", "action", "performed_by", "performed_at"),
        }),
        ("Request", {
            "fields": ("ip_address", "user_agent", "request_id"),
            "classes": ("collapse",),
        }),
        ("State changes", {
            "fields": ("details", "previous_state", "new_state"),
            "classes": ("wide",),
        }),
        ("Review", {
            "fields": (
                "review_status_display", "is_reviewed",
                "reviewed_by", "reviewed_at", "review_comments",
            ),
            "classes": ("collapse",),
        }),
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        # Allow editing review fields only
        return True

    def get_readonly_fields(self, request, obj=None):
        # Everything except review fields is always read-only
        review_editable = {"is_reviewed", "reviewed_by", "reviewed_at", "review_comments"}
        base = [
            f.name for f in models.BatchAuditLog._meta.get_fields()
            if hasattr(f, "column") and f.name not in review_editable
        ]
        # add computed display fields
        base += ["review_status_display"]
        return base

    @admin.display(description="Batch")
    def batch_link(self, obj):
        url = _admin_url("batch", obj.batch_id)
        if url:
            return format_html('<a href="{}">{}</a>', url, obj.batch.reference_number)
        return obj.batch.reference_number

    @admin.display(description="Action")
    def action_display(self, obj):
        color = ACTION_COLORS.get(obj.action, "#6b7280")
        return pill(obj.get_action_display(), color)

    @admin.display(description="Time", ordering="performed_at")
    def performed_at_display(self, obj):
        return obj.performed_at.strftime("%Y-%m-%d %H:%M:%S")

    @admin.display(description="Request ID")
    def request_id_short(self, obj):
        return str(obj.request_id)[:8] + "…"

    @admin.display(description="Review status")
    def review_status_display(self, obj):
        if obj.is_reviewed:
            reviewer = (obj.reviewed_by.get_full_name() if obj.reviewed_by else "Unknown")
            ts = obj.reviewed_at.strftime("%Y-%m-%d %H:%M") if obj.reviewed_at else "N/A"
            return dot("#059669", f"Reviewed by {reviewer} on {ts}")
        return dot("#d97706", "Pending review")


# ═══════════════════════════════════════════════════════════════
# BATCH COMMENT ADMIN
# ═══════════════════════════════════════════════════════════════

@admin.register(models.BatchComment)
class BatchCommentAdmin(AllowBatchTestDeleteMixin, admin.ModelAdmin):
    list_display = [
        "batch_link", "user", "comment_preview",
        "created_at_display", "status_display", "reply_count",
    ]
    list_filter   = ["is_deleted", "created_at"]
    search_fields = ["comment", "batch__reference_number", "user__username"]
    list_select_related = ["batch", "user", "parent"]
    readonly_fields = ["created_at", "updated_at", "edited_at"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _reply_count=Count(
                "replies", filter=Q(replies__is_deleted=False)
            )
        )

    @admin.display(description="Batch")
    def batch_link(self, obj):
        url = _admin_url("batch", obj.batch_id)
        if url:
            return format_html('<a href="{}">{}</a>', url, obj.batch.reference_number)
        return obj.batch.reference_number

    @admin.display(description="Comment")
    def comment_preview(self, obj):
        text = obj.comment[:100] + ("…" if len(obj.comment) > 100 else "")
        if obj.is_deleted:
            return mark_safe(
                f'<span style="color:#9ca3af;text-decoration:line-through;">'
                f"[Deleted] {text}</span>"
            )
        return text

    @admin.display(description="Created", ordering="created_at")
    def created_at_display(self, obj):
        return obj.created_at.strftime("%Y-%m-%d %H:%M")

    @admin.display(description="Status")
    def status_display(self, obj):
        return dot("#dc2626", "Deleted") if obj.is_deleted else dot("#059669", "Active")

    @admin.display(description="Replies", ordering="_reply_count")
    def reply_count(self, obj):
        count = getattr(obj, "_reply_count", 0)
        return count or "—"


# ═══════════════════════════════════════════════════════════════
# BATCH APPROVER ADMIN
# ═══════════════════════════════════════════════════════════════

@admin.register(models.BatchApprover)
class BatchApproverAdmin(admin.ModelAdmin):
    list_display  = ["user", "full_name_display", "email_display", "status_display", "created_at"]
    list_filter   = ["is_active", "created_at"]
    search_fields = [
        "user__username", "user__first_name",
        "user__last_name", "user__email",
    ]
    list_select_related = ["user"]
    readonly_fields = ["created_at"]
    fieldsets = (
        ("Approver", {
            "fields": ("user", "is_active"),
        }),
        ("Audit", {
            "fields": ("created_by", "created_at"),
            "classes": ("collapse",),
        }),
    )

    @admin.display(description="Full name")
    def full_name_display(self, obj):
        return obj.user.get_full_name() or "—"

    @admin.display(description="Email")
    def email_display(self, obj):
        return obj.user.email or "—"

    @admin.display(description="Status")
    def status_display(self, obj):
        return dot("#059669", "Active") if obj.is_active else dot("#9ca3af", "Inactive")

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user
        obj.save()

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("user")

@admin.register(models.BatchT24Submission)
class BatchT24SubmissionAdmin(AllowBatchTestDeleteMixin, admin.ModelAdmin):
    list_display = [
        "batch_link", "csv_filename", "status_display", "transaction_count",
        "uploaded_at", "completed_at", "csv_hash_short", "results_file_size_display",
    ]
    list_filter = ["status", "uploaded_at", "completed_at", "created_at"]
    search_fields = [
        "batch__reference_number", "csv_filename", "remote_path",
        "csv_sha256", "error_message",
    ]
    list_select_related = ["batch"]
    readonly_fields = [
        "id", "batch", "csv_filename", "remote_path", "csv_sha256",
        "csv_message_display", "transaction_count", "status", "uploaded_at",
        "results_received_at", "completed_at", "last_checked_at",
        "error_message", "results_filename", "results_sha256", "results_file_size_display", "results_content_display", "created_at", "updated_at",
    ]
    fieldsets = (
        ("Submission", {
            "fields": ("id", "batch", "status", "csv_filename", "remote_path", "transaction_count"),
        }),
        ("CSV audit payload", {
            "fields": ("csv_sha256", "csv_message_display"),
            "classes": ("wide",),
        }),
        ("T24 result", {
            "fields": ("results_filename", "results_sha256", "results_file_size_display", "results_content_display", "error_message"),
            "classes": ("wide",),
        }),
        ("Timeline", {
            "fields": (
                "uploaded_at", "results_received_at", "completed_at",
                "last_checked_at", "created_at", "updated_at",
            ),
            "classes": ("collapse",),
        }),
    )

    def has_add_permission(self, request):
        return False

    @admin.display(description="Batch")
    def batch_link(self, obj):
        url = _admin_url("batch", obj.batch_id)
        if url:
            return format_html('<a href="{}">{}</a>', url, obj.batch.reference_number)
        return obj.batch.reference_number

    @admin.display(description="Status", ordering="status")
    def status_display(self, obj):
        return pill(obj.get_status_display(), STATUS_COLORS.get(obj.status, "#6b7280"))

    @admin.display(description="SHA-256")
    def csv_hash_short(self, obj):
        return obj.csv_sha256[:12] + "…" if obj.csv_sha256 else "—"

    @admin.display(description="CSV payload submitted")
    def csv_message_display(self, obj):
        return mark_safe(
            "<pre style='white-space:pre-wrap;font-size:11px;line-height:1.4;"
            "background:#f9fafb;border:1px solid #e5e7eb;border-radius:6px;"
            f"padding:10px;max-height:420px;overflow:auto;'>{obj.csv_message}</pre>"
        ) if obj.csv_message else "—"

    @admin.display(description="Result file size")
    def results_file_size_display(self, obj):
        if obj.results_file_data:
            size = len(obj.results_file_data)
            if size >= 1024 * 1024:
                return f"{size / (1024 * 1024):.1f} MB"
            if size >= 1024:
                return f"{size / 1024:.1f} KB"
            return f"{size} bytes"
        return "—"

    @admin.display(description="T24 results content")
    def results_content_display(self, obj):
        return mark_safe(
            "<pre style='white-space:pre-wrap;font-size:11px;line-height:1.4;"
            "background:#f9fafb;border:1px solid #e5e7eb;border-radius:6px;"
            f"padding:10px;max-height:420px;overflow:auto;'>{obj.results_content}</pre>"
        ) if obj.results_content else "—"


@admin.register(models.BatchT24ResultRecord)
class BatchT24ResultRecordAdmin(AllowBatchTestDeleteMixin, admin.ModelAdmin):
    list_display = [
        "batch_link", "row_number", "status_display", "ft_id",
        "debit_acct_no", "credit_acct_no", "debit_amount",
        "credit_currency", "credit_customer", "result_file_name", "created_at",
    ]
    list_filter = ["status", "success", "result_file_name", "credit_currency", "debit_currency", "created_at"]
    search_fields = [
        "batch__reference_number", "result_file_name", "ft_id",
        "debit_acct_no", "credit_acct_no", "debit_their_ref",
        "credit_their_ref", "credit_customer", "cr_full_name",
        "dr_full_name", "error_message", "raw_line",
    ]
    list_select_related = ["batch", "submission", "source_transaction"]
    list_per_page = 50
    date_hierarchy = "created_at"
    readonly_fields = [
        "id", "batch", "submission", "source_transaction", "result_file_name",
        "row_number", "raw_line_display", "ft_id", "status", "success",
        "error_message_display", "extra_fields_display", "created_at",
        "transaction_type", "debit_acct_no", "currency_mkt_dr", "debit_currency",
        "debit_amount", "debit_value_date", "debit_their_ref", "credit_their_ref",
        "credit_acct_no", "currency_mkt_cr", "credit_currency", "credit_amount",
        "credit_value_date", "processing_date", "ordering_bank", "charge_com_display",
        "commission_code", "charge_code", "profit_centre_dept", "return_to_dept",
        "fed_funds", "position_type", "dr_full_name", "dr_work_bal", "cr_full_name",
        "cr_work_bal", "acct_type", "amount_debited", "amount_credited",
        "credit_comp_code", "debit_comp_code", "loc_amt_debited", "loc_amt_credited",
        "cust_group_level", "credit_customer", "dr_advice_reqd_y_n", "cr_advice_reqd_y_n",
        "tot_rec_comm", "tot_rec_comm_lcl", "tot_rec_chg", "tot_rec_chg_lcl",
        "rate_fixing", "tot_rec_chg_crccy", "tot_snd_chg_crccy", "auth_date",
        "stmt_nos", "stmt_nos_2", "curr_no", "inputter", "date_time",
        "authoriser", "co_code", "dept_code",
    ]
    fieldsets = (
        ("Result identity", {
            "fields": (
                "id", "batch", "submission", "source_transaction", "result_file_name",
                "row_number", "ft_id", "status", "success", "created_at",
            ),
        }),
        ("Debit / credit details", {
            "fields": (
                "transaction_type", "debit_acct_no", "debit_currency", "debit_amount",
                "debit_value_date", "debit_their_ref", "credit_acct_no", "credit_currency",
                "credit_amount", "credit_value_date", "credit_their_ref", "credit_customer",
                "dr_full_name", "cr_full_name", "acct_type",
            ),
            "classes": ("wide",),
        }),
        ("T24 processing fields", {
            "fields": (
                "processing_date", "ordering_bank", "charge_com_display", "commission_code",
                "charge_code", "profit_centre_dept", "return_to_dept", "fed_funds",
                "position_type", "dr_work_bal", "cr_work_bal", "amount_debited",
                "amount_credited", "credit_comp_code", "debit_comp_code", "loc_amt_debited",
                "loc_amt_credited", "cust_group_level", "dr_advice_reqd_y_n",
                "cr_advice_reqd_y_n", "tot_rec_comm", "tot_rec_comm_lcl", "tot_rec_chg",
                "tot_rec_chg_lcl", "rate_fixing", "tot_rec_chg_crccy", "tot_snd_chg_crccy",
                "auth_date", "stmt_nos", "stmt_nos_2", "curr_no", "inputter",
                "date_time", "authoriser", "co_code", "dept_code",
            ),
            "classes": ("collapse",),
        }),
        ("Raw / error details", {
            "fields": ("error_message_display", "extra_fields_display", "raw_line_display"),
            "classes": ("wide",),
        }),
    )

    def has_add_permission(self, request):
        return False

    @admin.display(description="Batch", ordering="batch__reference_number")
    def batch_link(self, obj):
        url = _admin_url("batch", obj.batch_id)
        if url:
            return format_html('<a href="{}">{}</a>', url, obj.batch.reference_number)
        return obj.batch.reference_number

    @admin.display(description="Status", ordering="status")
    def status_display(self, obj):
        return pill(obj.status.title(), STATUS_COLORS.get(obj.status, "#6b7280"))

    @admin.display(description="Error message")
    def error_message_display(self, obj):
        return mark_safe(
            "<pre style='white-space:pre-wrap;font-size:11px;line-height:1.4;"
            "background:#fef2f2;border:1px solid #fecaca;border-radius:6px;"
            f"padding:10px;max-height:220px;overflow:auto;'>{obj.error_message}</pre>"
        ) if obj.error_message else "—"

    @admin.display(description="Extra / repeated fields")
    def extra_fields_display(self, obj):
        if not obj.extra_fields:
            return "—"
        return mark_safe(
            "<pre style='white-space:pre-wrap;font-size:11px;line-height:1.4;"
            "background:#f9fafb;border:1px solid #e5e7eb;border-radius:6px;"
            f"padding:10px;max-height:260px;overflow:auto;'>{json.dumps(obj.extra_fields, indent=2)}</pre>"
        )

    @admin.display(description="Raw result line")
    def raw_line_display(self, obj):
        return mark_safe(
            "<pre style='white-space:pre-wrap;font-size:11px;line-height:1.4;"
            "background:#f9fafb;border:1px solid #e5e7eb;border-radius:6px;"
            f"padding:10px;max-height:260px;overflow:auto;'>{obj.raw_line}</pre>"
        ) if obj.raw_line else "—"


@admin.register(models.GroupNotificationEmail)
class GroupNotificationEmailAdmin(admin.ModelAdmin):
    list_display = ["address", "types_display", "created_at", "updated_at"]
    list_filter  = ["created_at"]
    search_fields = ["address"]
    readonly_fields = ["id", "created_at", "updated_at"]
    fieldsets = (
        ("Email", {
            "fields": ("id", "address", "types"),
        }),
        ("Timestamps", {
            "fields": ("created_at", "updated_at"),
            "classes": ("collapse",),
        }),
    )

    @admin.display(description="Notify on")
    def types_display(self, obj):
        labels = {"created": ("#2563eb", "New batch created"), "completed": ("#059669", "Batch completed")}
        badges = "".join(
            pill(label, color)
            for t in (obj.types or [])
            for color, label in [labels.get(t, ("#6b7280", t))]
        )
        return mark_safe(badges) if badges else mark_safe('<span style="color:#9ca3af;">—</span>')


@admin.register(models.BatchNotification)
class BatchNotificationAdmin(AllowBatchTestDeleteMixin, admin.ModelAdmin):
    list_display = ["title", "user_link", "batch_link", "notification_type_display", "read_display", "created_at"]
    list_filter = ["notification_type", "is_read", "created_at", "read_at"]
    search_fields = ["title", "message", "user__username", "user__email", "batch__reference_number"]
    list_select_related = ["user", "batch"]
    readonly_fields = ["id", "user", "batch", "notification_type", "title", "message", "url", "is_read", "created_at", "read_at"]
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    @admin.display(description="User", ordering="user__username")
    def user_link(self, obj):
        return obj.user.get_full_name() or obj.user.username

    @admin.display(description="Batch", ordering="batch__reference_number")
    def batch_link(self, obj):
        if not obj.batch_id:
            return "—"
        url = _admin_url("batch", obj.batch_id)
        if url:
            return format_html('<a href="{}">{}</a>', url, obj.batch.reference_number)
        return obj.batch.reference_number

    @admin.display(description="Type", ordering="notification_type")
    def notification_type_display(self, obj):
        color = ACTION_COLORS.get(obj.notification_type, STATUS_COLORS.get(obj.notification_type, "#6b7280"))
        return pill(obj.get_notification_type_display(), color)

    @admin.display(description="Read", boolean=True, ordering="is_read")
    def read_display(self, obj):
        return obj.is_read
