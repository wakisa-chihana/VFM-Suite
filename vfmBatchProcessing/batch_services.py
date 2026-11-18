"""Database-driven batch draft operations."""

import csv
import hashlib
import io
import zlib
import re
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

from django.contrib.auth import get_user_model
from django.utils import timezone
from django.db import IntegrityError, connection, transaction
from django.db.models import IntegerField, OuterRef, Prefetch, Q, Subquery, Sum, Count, Value

from .models import (
    Batch,
    BatchApprovalGroup,
    BatchApprovalMember,
    BatchApprover,
    BatchAuditLog,
    BatchSupportingDocument,
    BatchT24ResultRecord,
    BatchTransaction,
)
from .utils import BatchCSVParser
from .notifications import notify_assigned_approvers, notify_suspicious_duplicate_batch

try:
    from .tasks import send_batch_submission_notifications
except Exception:  # pragma: no cover - allows management commands to run if Celery is not installed yet.
    send_batch_submission_notifications = None


ACCOUNT_PATTERN = re.compile(r"^[A-Za-z0-9]+$")
ACCOUNT_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z .'-]*$")
BATCH_BASE_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9 -]*$")
GENERATED_BATCH_NAME_PATTERN = re.compile(r"^(?P<base>.+)_(?P<date>\d{8})_(?P<number>\d{4})$")
GENERATED_UNTITLED_BATCH_PREFIX = 'Untitled_Batch_'
T24_FILE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9._-]+(?:\.csv)?$")
DEFAULT_APPROVER_GROUP_NAME = 'All Active Approvers'
DEFAULT_REQUIRED_APPROVALS = 2

User = get_user_model()

import logging
logger = logging.getLogger(__name__)


class DraftConflictError(ValueError):
    """Raised when a draft save is based on a stale browser revision."""



def _parse_t24_amount(value) -> Decimal:
    cleaned = str(value or '').replace(',', '').strip()
    if not cleaned:
        return Decimal('0.00')
    if cleaned.endswith('-'):
        cleaned = f'-{cleaned[:-1]}'
    try:
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return Decimal('0.00')


def _successful_t24_record_amount(record: BatchT24ResultRecord) -> Decimal:
    """Return a result amount using the existing display/accounting priority."""
    return (
        _parse_t24_amount(record.credit_amount)
        or _parse_t24_amount(record.amount_credited)
        or _parse_t24_amount(record.loc_amt_credited)
        or _parse_t24_amount(record.debit_amount)
        or (record.source_transaction.amount if record.source_transaction_id else Decimal('0.00'))
    )


def get_successful_t24_result_amount(batch: Batch) -> Decimal:
    """Total the amounts from successful T24 result rows for completed batches."""
    # List serialization exposes this amount in three compatible fields.  Keep
    # the calculation identical, but never scan a completed batch's result
    # rows more than once during the same request.
    if hasattr(batch, '_successful_t24_result_amount'):
        return batch._successful_t24_result_amount

    if batch.status != Batch.Status.COMPLETED:
        total = batch.total_amount or Decimal('0.00')
        batch._successful_t24_result_amount = total
        return total

    total = Decimal('0.00')
    records = getattr(batch, '_successful_t24_result_records', None)
    if records is None:
        records = batch.t24_result_records.filter(success=True).only(
            'batch_id', 'credit_amount', 'amount_credited', 'loc_amt_credited',
            'debit_amount', 'source_transaction_id', 'source_transaction__amount',
        ).select_related('source_transaction')
    for record in records:
        total += _successful_t24_record_amount(record)
    batch._successful_t24_result_amount = total
    return total


def get_total_successful_t24_result_amount() -> Decimal:
    """Stream the completed-batch total in one query instead of one query per batch."""
    total = Decimal('0.00')
    records = BatchT24ResultRecord.objects.filter(
        batch__status=Batch.Status.COMPLETED,
        success=True,
    ).only(
        'credit_amount', 'amount_credited', 'loc_amt_credited', 'debit_amount',
        'source_transaction_id', 'source_transaction__amount',
    ).select_related('source_transaction')
    for record in records.iterator(chunk_size=2000):
        total += _successful_t24_record_amount(record)
    return total


def get_client_meta(request) -> Dict[str, Optional[str]]:
    if not request:
        return {
            'ip_address': '',
            'user_agent': '',
        }
    return {
        'ip_address': request.META.get('REMOTE_ADDR', ''),
        'user_agent': request.META.get('HTTP_USER_AGENT', '')[:500],
    }


def _default_approver_user_ids() -> List[Any]:
    """Return active roster members who should be attached to new batches."""
    return list(
        BatchApprover.objects.filter(is_active=True, is_reviewer=False)
        .order_by('user__first_name', 'user__last_name', 'user__username')
        .values_list('user_id', flat=True)
    )


def _default_required_approvals(approver_count: int) -> int:
    return min(DEFAULT_REQUIRED_APPROVALS, approver_count)


def _default_approver_group_name(approver_user_ids: List[Any]) -> str:
    """Build the automatic group's label from each approver's live role.

    The old fixed label (``All Active Approvers``) described a roster, not the
    actual approval authority.  A role-based label lets a creator immediately
    see who is expected to approve, while the membership itself remains tied to
    the roster records rather than a client-provided value.
    """
    if not approver_user_ids:
        return 'No active approver roles'

    from userManagement.modelsComponents.userRole import UserRole

    active_assignments = (
        UserRole.objects
        .filter(user_id__in=approver_user_ids, role__is_active=True)
        .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
        .select_related('role', 'user')
        .order_by('user_id', '-assigned_at')
    )
    role_by_user_id = {}
    for assignment in active_assignments:
        # Match the roster API: when a user has more than one active role, use
        # their most recently assigned active role.
        role_by_user_id.setdefault(assignment.user_id, assignment.role.name)

    user_names = dict(
        User.objects.filter(pk__in=approver_user_ids).values_list(
            'pk', 'username'
        )
    )
    labels = []
    for user_id in approver_user_ids:
        role_name = role_by_user_id.get(user_id)
        if role_name:
            labels.append(role_name)
        else:
            # Never silently revert to the misleading catch-all label.  This
            # also makes a role configuration gap visible to administrators.
            labels.append(f"Unassigned role ({user_names.get(user_id, user_id)})")

    return ' + '.join(dict.fromkeys(labels))


@transaction.atomic
def attach_default_approvers(batch: Batch, user) -> None:
    """Create or reconcile the automatic group with the eligible approver roster."""
    approver_user_ids = _default_approver_user_ids()
    eligible_user_ids = set(approver_user_ids)
    group_name = _default_approver_group_name(approver_user_ids)
    approval_group = (
        batch.approval_groups.select_for_update()
        .filter(is_automatic_roster=True)
        .order_by('group_order')
        .first()
    )

    # Mark existing automatic groups created before ``is_automatic_roster``
    # was introduced, so their roster continues to be reconciled safely.
    if approval_group is None:
        approval_group = (
            batch.approval_groups.select_for_update()
            .filter(group_name=DEFAULT_APPROVER_GROUP_NAME)
            .order_by('group_order')
            .first()
        )

    if approval_group:
        existing_user_ids = set(approval_group.members.values_list('user_id', flat=True))
        stale_user_ids = existing_user_ids - eligible_user_ids
        if stale_user_ids:
            approval_group.members.filter(user_id__in=stale_user_ids).delete()

        missing_user_ids = eligible_user_ids - existing_user_ids
        if missing_user_ids:
            BatchApprovalMember.objects.bulk_create([
                BatchApprovalMember(approval_group=approval_group, user_id=user_id)
                for user_id in approver_user_ids
                if user_id in missing_user_ids
            ])

        if not eligible_user_ids:
            approval_group.delete()
            return

        required_approvals = _default_required_approvals(len(approver_user_ids))
        update_fields = []
        if approval_group.group_name != group_name:
            approval_group.group_name = group_name
            update_fields.append('group_name')
        if not approval_group.is_automatic_roster:
            approval_group.is_automatic_roster = True
            update_fields.append('is_automatic_roster')
        if approval_group.required_approvals != required_approvals:
            approval_group.required_approvals = required_approvals
            update_fields.append('required_approvals')
        if update_fields:
            approval_group.save(update_fields=update_fields)
        return

    # Keep legacy, manually configured groups intact. A draft with no group
    # receives the automatic roster on its next open or save.
    if batch.approval_groups.exists() or not approver_user_ids:
        return

    approval_group = BatchApprovalGroup.objects.create(
        batch=batch,
        group_order=1,
        group_name=group_name,
        is_automatic_roster=True,
        required_approvals=_default_required_approvals(len(approver_user_ids)),
        created_by=user,
    )
    BatchApprovalMember.objects.bulk_create([
        BatchApprovalMember(approval_group=approval_group, user_id=user_id)
        for user_id in approver_user_ids
    ])


@transaction.atomic
def create_draft_batch(user, *, request=None) -> Batch:
    batch_name = generate_unique_batch_name('Untitled Batch')
    batch = Batch.objects.create(
        name=batch_name,
        payment_type='',
        created_by=user,
        status=Batch.Status.DRAFT,
    )
    attach_default_approvers(batch, user)
    meta = get_client_meta(request)
    BatchAuditLog.log_action(
        batch=batch,
        action=BatchAuditLog.Action.CREATE,
        performed_by=user,
        ip_address=meta.get('ip_address'),
        user_agent=meta.get('user_agent'),
        details={'status': batch.status, 'draft': True},
    )
    return batch


def is_empty_generated_draft(batch: Batch) -> bool:
    """Return True for system-created draft shells with no user-entered content."""
    if batch.status != Batch.Status.DRAFT:
        return False
    if batch.payment_type or (batch.description or '').strip():
        return False
    if not _is_generated_untitled_batch_name(batch.name or ''):
        return False
    if batch.transactions.exists() or batch.supporting_documents.exists():
        return False

    groups = list(batch.approval_groups.prefetch_related('members'))
    if not groups:
        return True
    if len(groups) != 1:
        return False

    return groups[0].is_automatic_roster or groups[0].group_name == DEFAULT_APPROVER_GROUP_NAME


def get_reusable_empty_draft(user) -> Optional[Batch]:
    """Find the newest empty draft shell for this user so New Batch does not create duplicates."""
    for batch in Batch.objects.filter(created_by=user, status=Batch.Status.DRAFT).order_by('-created_at')[:25]:
        if is_empty_generated_draft(batch):
            return batch
    return None


def get_or_create_reusable_draft_batch(user, *, request=None) -> Batch:
    reusable = get_reusable_empty_draft(user)
    if reusable:
        attach_default_approvers(reusable, user)
        return reusable
    return create_draft_batch(user, request=request)


def draft_payload_has_meaningful_content(data: Dict[str, Any]) -> bool:
    """Detect whether a save payload contains user-entered draft content worth persisting."""
    batch_name = _normalise_batch_base_name(data.get('batch_name') or data.get('name') or '')
    if batch_name and batch_name.lower() not in {'untitled batch', 'untitled_batch'}:
        return True
    if (data.get('payment_type') or '').strip():
        return True
    if (data.get('description') or '').strip():
        return True
    if data.get('transactions'):
        return True
    if data.get('approval_groups'):
        return True
    return False


def get_editable_batch(batch_id, user, *, for_update: bool = False) -> Batch:
    qs = Batch.objects.filter(
        id=batch_id,
        created_by=user,
        status=Batch.Status.DRAFT,
    )
    if for_update:
        qs = qs.select_for_update()
    batch = qs.first()
    if batch is None:
        raise Batch.DoesNotExist
    return batch


def get_deletable_batch(batch_id, user, *, for_update: bool = False) -> Batch:
    qs = Batch.objects.filter(
        id=batch_id,
        created_by=user,
        status__in=[Batch.Status.DRAFT, Batch.Status.PENDING_APPROVAL],
    )
    if for_update:
        qs = qs.select_for_update()
    batch = qs.first()
    if batch is None:
        raise Batch.DoesNotExist
    return batch


def get_batch_list_queryset(user, *, is_approver: bool):
    # Approval titles are shown in the list popover.  Prefetch the role grants
    # with the page's members so serializing a page never performs one role
    # query per authorizer.
    from userManagement.modelsComponents.userRole import UserRole

    member_roles_prefetch = Prefetch(
        'user__user_roles',
        queryset=UserRole.objects.select_related('role').order_by('user_id', 'role__name'),
        to_attr='_batch_list_user_roles',
    )
    member_prefetch = Prefetch(
        'members',
        queryset=BatchApprovalMember.objects.select_related('user').prefetch_related(member_roles_prefetch),
    )
    approval_prefetch = Prefetch(
        'approval_groups',
        queryset=BatchApprovalGroup.objects.prefetch_related(member_prefetch).order_by('group_order'),
    )
    successful_result_prefetch = Prefetch(
        't24_result_records',
        queryset=BatchT24ResultRecord.objects.filter(
            success=True,
            batch__status=Batch.Status.COMPLETED,
        ).only(
            'batch_id', 'credit_amount', 'amount_credited', 'loc_amt_credited',
            'debit_amount', 'source_transaction__amount',
        ).select_related('source_transaction'),
        to_attr='_successful_t24_result_records',
    )

    # The batch transactions page should surface all batches, including ones created by other users.
    # Fetch only the columns that power the list.  In particular, do not pull
    # uploaded CSV/document blobs into every paginated list response.
    qs = Batch.objects.only(
        'id', 'name', 'reference_number', 'payment_type', 'total_amount',
        'total_transactions', 'valid_transactions', 'invalid_transactions',
        'status', 'created_at', 'updated_at', 'processed_at', 'created_by',
        'updated_by',
        'rejection_reason', 'rejection_type',
        'created_by__id', 'created_by__username', 'created_by__first_name',
        'created_by__last_name',
        'updated_by__id', 'updated_by__username', 'updated_by__first_name',
        'updated_by__last_name',
    )

    # The old annotations were not consumed by the serializer and forced joins
    # across all transactions and approval members before pagination.  The
    # prefetches below run only for the page of batches being returned.
    return qs.select_related('created_by', 'updated_by').prefetch_related(
        approval_prefetch,
        successful_result_prefetch,
    )


def annotate_batch_creation_number(queryset):
    batches_up_to_current = (
        Batch.objects.filter(
            Q(created_at__lt=OuterRef('created_at'))
            | Q(created_at=OuterRef('created_at'), pk__lte=OuterRef('pk'))
        )
        .order_by()
        .annotate(_constant=Value(1, output_field=IntegerField()))
        .values('_constant')
        .annotate(batch_number=Count('pk'))
        .values('batch_number')
    )
    return queryset.annotate(
        batch_number=Subquery(batches_up_to_current, output_field=IntegerField())
    )


def get_batch_creation_number(batch: Batch) -> int:
    batch_number = getattr(batch, 'batch_number', None)
    if batch_number is not None:
        return batch_number
    return Batch.objects.filter(
        Q(created_at__lt=batch.created_at)
        | Q(created_at=batch.created_at, pk__lte=batch.pk)
    ).count()


def apply_batch_list_filters(qs, params: Dict[str, str]):
    search = (params.get('search') or '').strip()
    if search:
        qs = qs.filter(
            Q(name__icontains=search)
            | Q(reference_number__icontains=search)
            | Q(description__icontains=search)
        )

    status = (params.get('status') or '').strip()
    if status:
        qs = qs.filter(status=status)

    payment_type = (params.get('payment_type') or '').strip()
    if payment_type:
        qs = qs.filter(payment_type=payment_type)

    date_range = (params.get('date_range') or '').strip()
    if date_range == 'today':
        # A date transform prevents use of the created-at index.  A half-open
        # range has the same meaning and remains index-friendly.
        today = timezone.localdate()
        start_of_day = timezone.make_aware(
            datetime.combine(today, datetime.min.time())
        )
        qs = qs.filter(created_at__gte=start_of_day, created_at__lt=start_of_day + timedelta(days=1))
    elif date_range == 'week':
        qs = qs.filter(created_at__gte=timezone.now() - timedelta(days=7))
    elif date_range == 'month':
        qs = qs.filter(created_at__gte=timezone.now() - timedelta(days=30))

    sort_field = params.get('sort', 'created_at')
    sort_order = params.get('order', 'desc')
    allowed_sorts = {
        'created_at', 'updated_at', 'name', 'total_amount',
        'status', 'reference_number', 'total_transactions',
    }
    if sort_field not in allowed_sorts:
        sort_field = 'created_at'
    order_prefix = '-' if sort_order != 'asc' else ''
    return qs.order_by(f'{order_prefix}{sort_field}')


def _batch_list_member_title(member: BatchApprovalMember) -> str:
    """Use the list prefetch for member titles, retaining the model fallback."""
    roles = getattr(member.user, '_batch_list_user_roles', None)
    if roles is None:
        return member.title or ''

    now = timezone.now()
    active_roles = [
        role_assignment for role_assignment in roles
        if role_assignment.expires_at is None or role_assignment.expires_at > now
    ]
    if active_roles:
        latest = max(active_roles, key=lambda role_assignment: role_assignment.assigned_at)
        return latest.role.name if latest.role else ''

    # This is equivalent to the model property's ``user.roles.first()``
    # fallback because the prefetch is ordered by role name.
    return roles[0].role.name if roles and roles[0].role else ''


def serialize_approval_groups(batch: Batch) -> List[Dict[str, Any]]:
    groups = []
    for group in batch.approval_groups.all():
        members = []
        group_members = list(group.members.all())
        for member in group_members:
            name = member.user.get_full_name() or member.user.username
            parts = name.split()
            initials = ''.join(p[0] for p in parts if p)[:2].upper()
            members.append({
                'user_id': member.user_id,
                'name': name,
                'email': member.user.email,
                'title': _batch_list_member_title(member),
                'initials': initials,
                'has_approved': member.has_approved,
            })
        groups.append({
            'id': str(group.id),
            'order': group.group_order,
            'name': group.group_name,
            'required_approvals': group.required_approvals,
            'members': members,
            'approvals_count': sum(member.has_approved for member in group_members),
            'is_approved': group.is_approved,
        })
    return groups


def serialize_supporting_documents(batch: Batch) -> List[Dict[str, Any]]:
    return [
        {
            'id': str(doc.id),
            'name': doc.original_filename,
            'label': doc.label,
            'size': doc.file_size,
            'ext': doc.file_type,
            'uploaded_at': doc.uploaded_at.isoformat(),
        }
        for doc in batch.supporting_documents.all()
    ]


def serialize_batch_draft(batch: Batch) -> Dict[str, Any]:
    payment_label = ''
    if batch.payment_type:
        payment_label = dict(Batch.PaymentType.choices).get(batch.payment_type, batch.payment_type)

    return {
        'batch_id': str(batch.id),
        'reference_number': batch.reference_number,
        'batch_name': batch.name,
        'payment_type': batch.payment_type,
        'payment_type_label': payment_label,
        'total_amount': str(batch.total_amount),
        'description': batch.description,
        'status': batch.status,
        'csv_filename': batch.original_filename or '',
        'has_csv': bool(batch.csv_content),
        'statistics': {
            'total_transactions': batch.total_transactions,
            'total_amount': str(batch.total_amount),
            'valid_transactions': batch.valid_transactions,
            'invalid_transactions': batch.invalid_transactions,
        },
        'transactions': [
            {
                'row_number': txn.row_number,
                'source_account': txn.source_account,
                'credited_account': txn.credited_account,
                'credited_account_name': txn.beneficiary_name,
                'beneficiary_name': txn.beneficiary_name,
                'amount': str(txn.amount),
                'reference': txn.reference,
                'is_valid': txn.is_valid,
                'validation_errors': txn.validation_errors,
            }
            for txn in batch.transactions.order_by('row_number').all()
        ],
        'approval_groups': serialize_approval_groups(batch),
        'supporting_documents': serialize_supporting_documents(batch),
        'updated_at': batch.updated_at.isoformat(),
    }


def serialize_batch_list_item(batch: Batch, *, requesting_user=None) -> Dict[str, Any]:
    payment_label = ''
    if batch.payment_type:
        payment_label = dict(Batch.PaymentType.choices).get(batch.payment_type, batch.payment_type)

    approval_groups = []
    # Full authorizer list — all members across all groups, each tagged with their group_id
    # No slice cap here; the frontend slices for display but needs the full list for the popover
    all_authorizers = []

    for group in batch.approval_groups.all():
        members = []
        group_members = list(group.members.all())
        approvals_count = sum(member.has_approved for member in group_members)
        for member in group_members:
            name = member.user.get_full_name() or member.user.username
            parts = name.split()
            initials = ''.join(p[0] for p in parts if p)[:2].upper()
            member_data = {
                'initials': initials,
                'name': name,
                'title': _batch_list_member_title(member),
                'has_approved': member.has_approved,
            }
            members.append(member_data)
            all_authorizers.append({
                **member_data,
                'group_id': str(group.id),   # ← ties this member to their group
            })
        approval_groups.append({
            'id': str(group.id),
            'group_name': group.group_name,
            'required_approvals': group.required_approvals,
            'approvals_count': approvals_count,
            'is_approved': group.is_approved,
            'members': members,
        })

    created_by = batch.created_by
    updated_by = batch.updated_by or created_by
    is_owner = requesting_user is None or (created_by.pk == requesting_user.pk)
    is_editable = is_owner and batch.status == Batch.Status.DRAFT
    is_deletable = is_owner and batch.status in (
        Batch.Status.DRAFT,
        Batch.Status.PENDING_APPROVAL,
    )
    successful_amount = get_successful_t24_result_amount(batch)
    return {
        'id': str(batch.id),
        'batch_number': get_batch_creation_number(batch),
        'name': batch.name,
        'reference_number': batch.reference_number,
        'payment_type': payment_label or batch.payment_type,
        'payment_type_value': batch.payment_type,
        'total_transactions': batch.total_transactions,
        'valid_transactions': batch.valid_transactions,
        'invalid_transactions': batch.invalid_transactions,
        'total_amount': float(successful_amount),
        'batch_total_amount': float(batch.total_amount),
        'completed_amount': float(successful_amount),
        'completed_success_amount': float(successful_amount),
        'is_completed_batch': batch.status == Batch.Status.COMPLETED,
        'status': batch.status,
        'approval_groups': approval_groups,
        'authorizers': all_authorizers,
        'created_at': batch.created_at.isoformat(),
        'updated_at': batch.updated_at.isoformat(),
        'processed_at': batch.processed_at.isoformat() if batch.processed_at else None,
        'created_by_name': created_by.get_full_name() or created_by.username,
        'updated_by_name': updated_by.get_full_name() or updated_by.username,
        'details_url': f'/vfmBatchProcessing/transactions/batch/{batch.id}/details/',
        'edit_url': f'/vfmBatchProcessing/transactions/batch/{batch.id}/edit/',
        'is_editable': is_editable,
        'is_deletable': is_deletable,
        'rejection_reason': batch.rejection_reason,
        'rejection_type': batch.rejection_type,
    }


def sync_approval_groups(batch: Batch, approval_groups: List[Dict], user) -> None:
    batch.approval_groups.all().delete()
    valid_groups = [
        g for g in approval_groups
        if (g.get('name') or '').strip() or (g.get('members') or [])
    ]
    for index, group_data in enumerate(valid_groups):
        group_name = (group_data.get('name') or '').strip() or f'Group {index + 1}'
        approval_group = BatchApprovalGroup.objects.create(
            batch=batch,
            group_order=index + 1,
            group_name=group_name,
            required_approvals=max(1, min(10, int(group_data.get('required_approvals', 1)))),
            created_by=user,
        )
        seen_users = set()
        for member_data in group_data.get('members', []):
            user_id = str(member_data.get('user_id') or '').strip()
            if not user_id or user_id in seen_users:
                continue
            try:
                member_user = User.objects.get(id=user_id)
            except (User.DoesNotExist, ValueError, TypeError):
                continue
            seen_users.add(user_id)
            BatchApprovalMember.objects.create(
                approval_group=approval_group,
                user=member_user,
            )


def sync_document_labels(batch: Batch, labels: List[Dict]) -> None:
    label_map = {
        str(item.get('id')): (item.get('label') or '').strip()[:200]
        for item in labels
        if item.get('id') and (item.get('label') or '').strip()
    }
    if not label_map:
        return
    for doc in batch.supporting_documents.filter(id__in=label_map.keys()):
        doc.label = label_map[str(doc.id)]
        doc.save(update_fields=['label'])


@transaction.atomic
def _normalise_batch_base_name(base_name: str) -> str:
    return re.sub(r'\s+', ' ', (base_name or '').strip())


def _safe_batch_base_name(base_name: str) -> str:
    return re.sub(r'[^A-Za-z0-9-]+', '_', base_name).strip('_')


def _allows_duplicate_references(batch: Batch) -> bool:
    return batch.payment_type in (
        Batch.PaymentType.BATCH_PAYMENT_VOUCHER,
        Batch.PaymentType.MOBILE_FEE_CHARGES,
    )


def _extract_generated_batch_base(name: str) -> str:
    match = GENERATED_BATCH_NAME_PATTERN.fullmatch(name or '')
    if match:
        return match.group('base').replace('_', ' ')
    return re.sub(r'\s+', ' ', (name or '').strip())


def _is_generated_untitled_batch_name(name: str) -> bool:
    return bool(name and name.startswith(GENERATED_UNTITLED_BATCH_PREFIX) and GENERATED_BATCH_NAME_PATTERN.fullmatch(name))


def _normalise_generated_name_key(value: str) -> str:
    return re.sub(r'[^a-z0-9]+', '_', (value or '').lower()).strip('_')


def _batch_name_lock_id(prefix: str) -> int:
    # PostgreSQL advisory locks use signed 32-bit integers for the two-key variant.
    return zlib.crc32(prefix.encode('utf-8')) - 2**31


def lock_batch_name_sequence(base_name: str) -> str:
    """Lock one base-name/date sequence for the current DB transaction, then return its prefix."""
    safe_base = _safe_batch_base_name(_normalise_batch_base_name(base_name))
    date_part = timezone.localdate().strftime('%Y%m%d')
    prefix = f'{safe_base}_{date_part}_'
    if connection.vendor == 'postgresql':
        lock_id = _batch_name_lock_id(_normalise_generated_name_key(prefix))
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_advisory_xact_lock(%s)', [lock_id])
    return prefix


def generate_unique_batch_name(base_name: str, *, current_batch: Optional[Batch] = None, locked_prefix: Optional[str] = None) -> str:
    base_name = _normalise_batch_base_name(base_name)
    if not base_name:
        raise ValueError('Batch name is required')
    if len(base_name) > 300:
        raise ValueError('Batch name must not exceed 300 characters')
    if not BATCH_BASE_NAME_PATTERN.fullmatch(base_name):
        raise ValueError('Batch name must start with a letter and may only contain letters, numbers, spaces, and hyphens')
    safe_base = _safe_batch_base_name(base_name)
    date_part = timezone.localdate().strftime('%Y%m%d')
    prefix = locked_prefix or f'{safe_base}_{date_part}_'
    existing = Batch.objects.filter(name__istartswith=prefix).values_list('name', flat=True)
    if current_batch is not None:
        existing = existing.exclude(pk=current_batch.pk)

    used_numbers = set()
    for name in existing:
        match = GENERATED_BATCH_NAME_PATTERN.fullmatch(name)
        if match and name.lower().startswith(prefix.lower()):
            used_numbers.add(int(match.group('number')))

    for number in range(1, 10000):
        candidate = f'{prefix}{number:04d}'
        if number not in used_numbers and not Batch.objects.filter(name__iexact=candidate).exclude(pk=getattr(current_batch, 'pk', None)).exists():
            return candidate

    raise ValueError(f'No available batch sequence remains today for "{base_name}"')


def ensure_batch_name_is_final(batch: Batch) -> None:
    """Ensure a draft has a generated, collision-free non-untitled batch name before submit."""
    current_name = (batch.name or '').strip()
    if not current_name:
        raise ValueError('Batch name is required')

    base_name = _extract_generated_batch_base(current_name)
    if _is_generated_untitled_batch_name(current_name):
        raise ValueError('Enter a batch name before submitting')

    locked_prefix = lock_batch_name_sequence(base_name)
    for _attempt in range(25):
        name_exists = Batch.objects.filter(name__iexact=batch.name).exclude(pk=batch.pk).exists()
        if not name_exists and GENERATED_BATCH_NAME_PATTERN.fullmatch(batch.name or ''):
            return
        batch.name = generate_unique_batch_name(base_name, current_batch=batch, locked_prefix=locked_prefix)
        try:
            batch.save(update_fields=['name', 'updated_at'])
            return
        except IntegrityError:
            continue

    raise ValueError(f'Could not generate a unique batch name for "{base_name}"')


@transaction.atomic
def save_batch_draft(batch: Batch, data: Dict[str, Any], user, *, request=None) -> Batch:
    batch = Batch.objects.select_for_update().get(pk=batch.pk)
    expected_updated_at = data.get('expected_updated_at')
    if expected_updated_at and expected_updated_at != batch.updated_at.isoformat():
        raise DraftConflictError

    previous_state = {
        'name': batch.name,
        'payment_type': batch.payment_type,
        'description': batch.description,
    }

    batch_name = (data.get('batch_name') or data.get('name') or '').strip()
    locked_prefix = None
    if batch_name:
        locked_prefix = lock_batch_name_sequence(batch_name)
        match = GENERATED_BATCH_NAME_PATTERN.fullmatch(batch.name or '')
        current_base = match.group('base').replace('_', ' ') if match else (batch.name or '')
        if batch_name != current_base or _is_generated_untitled_batch_name(batch.name):
            batch.name = generate_unique_batch_name(batch_name, current_batch=batch, locked_prefix=locked_prefix)

    payment_type = data.get('payment_type')
    if payment_type is not None:
        batch.payment_type = payment_type

    if 'description' in data:
        batch.description = data.get('description') or ''

    for _attempt in range(25):
        try:
            batch.save(update_fields=['name', 'payment_type', 'description', 'updated_at'])
            break
        except IntegrityError:
            if not batch_name:
                raise
            batch.name = generate_unique_batch_name(batch_name, current_batch=batch, locked_prefix=locked_prefix)
    else:
        raise ValueError(f'Could not generate a unique batch name for "{batch_name}"')

    # Approval membership is managed by the Batch Approver roster.  Ignore
    # client-supplied group changes so users cannot remove default approvers.
    attach_default_approvers(batch, user)

    if 'document_labels' in data:
        sync_document_labels(batch, data.get('document_labels') or [])

    if 'transactions' in data:
        replace_batch_transactions(batch, data.get('transactions') or [], user)

    meta = get_client_meta(request)
    BatchAuditLog.log_action(
        batch=batch,
        action=BatchAuditLog.Action.UPDATE,
        performed_by=user,
        ip_address=meta.get('ip_address'),
        user_agent=meta.get('user_agent'),
        details={'autosave': data.get('autosave', False)},
        previous_state=previous_state,
        new_state={
            'name': batch.name,
            'payment_type': batch.payment_type,
            'description': batch.description,
        },
    )
    return batch


@transaction.atomic
def replace_batch_transactions(batch: Batch, transactions: List[Dict], user) -> Dict[str, Any]:
    batch = Batch.objects.select_for_update().get(pk=batch.pk)
    old_rows = BatchTransaction.objects.filter(batch=batch)
    old_rows._raw_delete(old_rows.db)

    rows_to_create = []
    seen_transaction_keys = {}
    seen_references = {}
    allow_duplicate_references = _allows_duplicate_references(batch)

    for index, trans_data in enumerate(transactions, start=1):
        source_account = (trans_data.get('source_account') or '').strip()
        credited_account = (trans_data.get('credited_account') or '').strip()
        credited_account_name = (trans_data.get('beneficiary_name') or trans_data.get('credited_account_name') or '').strip()
        reference = (trans_data.get('reference') or '').strip()
        validation_errors = list(trans_data.get('validation_errors') or [])

        if not source_account:
            validation_errors.append('Debit Account is required')
        elif not ACCOUNT_PATTERN.fullmatch(source_account):
            validation_errors.append('Debit Account may contain letters and numbers only')
        if not credited_account:
            validation_errors.append('Credit Account is required')
        elif not ACCOUNT_PATTERN.fullmatch(credited_account):
            validation_errors.append('Credit Account may contain letters and numbers only')
        if source_account and credited_account and source_account == credited_account:
            validation_errors.append('Debit Account and Credit Account cannot be the same')
        if not credited_account_name:
            validation_errors.append('Credit Account Name is required')
        elif not ACCOUNT_NAME_PATTERN.fullmatch(credited_account_name):
            validation_errors.append('Credit Account Name must contain letters only; spaces, apostrophes, hyphens, and full stops are allowed')
        if not reference:
            validation_errors.append('Transaction Reference is required')
        elif len(reference) > 16:
            validation_errors.append('Transaction Reference must not exceed 16 characters')
        elif not allow_duplicate_references:
            first_seen_row = seen_references.get(reference)
            if first_seen_row:
                validation_errors.append(
                    f'Duplicate Transaction Reference detected; reference was first used on row {first_seen_row}'
                )
            else:
                seen_references[reference] = trans_data.get('row_number') or index

        raw_amount = trans_data.get('amount', '0')
        if raw_amount in (None, ''):
            raw_amount = '0'
        try:
            amount = Decimal(str(raw_amount).replace(',', '').strip())
            if amount <= 0:
                validation_errors.append('Transaction Amount must be greater than zero')
        except Exception:
            amount = Decimal('0.00')
            validation_errors.append('Invalid Transaction Amount format')

        try:
            row_number = int(trans_data.get('row_number') or index)
        except (TypeError, ValueError):
            row_number = index
            validation_errors.append('Invalid row number')

        transaction_key = (source_account, credited_account, str(amount), reference)
        if all(transaction_key):
            first_seen_row = seen_transaction_keys.get(transaction_key)
            if first_seen_row:
                validation_errors.append(
                    f'Duplicate transaction detected; same Debit Account, Credit Account, Transaction Amount, and Transaction Reference as row {first_seen_row}'
                )
            else:
                seen_transaction_keys[transaction_key] = trans_data.get('row_number') or index

        rows_to_create.append(BatchTransaction(
            batch=batch,
            source_account=source_account[:50],
            credited_account=credited_account[:50],
            beneficiary_name=credited_account_name[:200],
            amount=amount,
            reference=reference[:16],
            row_number=row_number,
            is_valid=trans_data.get('is_valid') is not False and len(validation_errors) == 0,
            validation_errors=validation_errors,
        ))

    BatchTransaction.objects.bulk_create(rows_to_create, batch_size=1000)

    batch.update_statistics()
    return {
        'total_transactions': batch.total_transactions,
        'total_amount': str(batch.total_amount),
        'valid_transactions': batch.valid_transactions,
        'invalid_transactions': batch.invalid_transactions,
    }


def find_similar_existing_batches(batch: Batch, *, limit: int = 5) -> List[Dict[str, Any]]:
    """Find existing batches whose uploaded transaction file or summary matches this batch."""
    candidates = Batch.objects.exclude(pk=batch.pk).exclude(status=Batch.Status.DRAFT)
    matches = []

    if batch.file_hash:
        for existing in candidates.filter(file_hash=batch.file_hash)[:limit]:
            matches.append({'batch': existing, 'reason': 'same uploaded file hash'})

    remaining = limit - len(matches)
    if remaining > 0 and batch.total_transactions and batch.total_amount:
        seen_ids = {match['batch'].pk for match in matches}
        summary_matches = candidates.filter(
            total_transactions=batch.total_transactions,
            total_amount=batch.total_amount,
            payment_type=batch.payment_type,
        ).exclude(pk__in=seen_ids)[:remaining]
        for existing in summary_matches:
            matches.append({'batch': existing, 'reason': 'same payment type, transaction count, and total amount'})

    return matches


def build_t24_csv_text_from_transactions(transactions: List[Dict]) -> str:
    """Return the exact headerless 4-column CSV that T24 expects.

    The user-facing upload template has five columns including Credit Account
    Name. T24 must never receive that name column or any header row; it expects
    Debit Account, Credit Account, Transaction Amount, Transaction Reference.
    """
    output = io.StringIO()
    writer = csv.writer(output, lineterminator='\n')
    for trans_data in transactions:
        writer.writerow([
            BatchCSVParser.clean_text(trans_data.get('source_account')),
            BatchCSVParser.clean_text(trans_data.get('credited_account')),
            BatchCSVParser.clean_text(trans_data.get('t24_amount', trans_data.get('amount'))),
            BatchCSVParser.clean_text(trans_data.get('reference')),
        ])
    return output.getvalue()


def save_csv_to_batch(batch: Batch, t24_csv_text: str, filename: str, original_bytes: bytes = None) -> None:
    csv_bytes = t24_csv_text.encode('utf-8')
    original_bytes = original_bytes if original_bytes is not None else csv_bytes
    batch.csv_content = csv_bytes
    batch.original_upload_content = original_bytes
    batch.original_filename = filename
    batch.file_size = len(original_bytes)
    batch.file_hash = hashlib.sha256(csv_bytes).hexdigest()
    batch.original_upload_hash = hashlib.sha256(original_bytes).hexdigest()
    batch.save(update_fields=['csv_content', 'original_upload_content', 'original_filename', 'file_size', 'file_hash', 'original_upload_hash', 'updated_at'])


@transaction.atomic
def remove_csv_from_batch(batch: Batch) -> Dict[str, Any]:
    """Clear an uploaded template and the transactions that came with it."""
    batch = Batch.objects.select_for_update().get(pk=batch.pk)
    filename = batch.original_filename
    removed_transactions = batch.transactions.count()
    batch.transactions.all().delete()
    batch.csv_content = None
    batch.original_upload_content = None
    batch.original_filename = ''
    batch.file_size = 0
    batch.file_hash = ''
    batch.original_upload_hash = ''
    batch.total_transactions = 0
    batch.valid_transactions = 0
    batch.invalid_transactions = 0
    batch.total_amount = Decimal('0.00')
    batch.save(update_fields=[
        'csv_content', 'original_upload_content', 'original_filename', 'file_size',
        'file_hash', 'original_upload_hash', 'total_transactions', 'valid_transactions',
        'invalid_transactions', 'total_amount', 'updated_at',
    ])
    return {'filename': filename, 'removed_transactions': removed_transactions}


def _excel_to_csv_text(raw_bytes: bytes) -> str:
    """Convert the supported Excel batch template to canonical CSV text.

    The Excel template stores the five transaction columns in A, B, C, D and E.
    The header row starts at A4, and real transaction data starts on row 5.
    Rows above row 4 are treated as template headings/instructions and ignored.
    """
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ValueError('Excel upload requires openpyxl to be installed.') from exc

    try:
        workbook = load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError(f'Could not read Excel file: {exc}') from exc

    worksheet = workbook.active
    output = io.StringIO()
    writer = csv.writer(output, lineterminator='\n')
    writer.writerow(BatchCSVParser.display_headers())

    excel_headers = [
        BatchCSVParser.clean_text(worksheet.cell(row=4, column=column).value)
        for column in range(1, 6)
    ]
    try:
        BatchCSVParser.validate_official_headers(excel_headers, row_number=4)
    except ValueError as exc:
        workbook.close()
        raise ValueError(str(exc)) from exc

    for row in worksheet.iter_rows(min_row=5, min_col=1, max_col=5, values_only=True):
        cleaned = [BatchCSVParser.clean_text(value) for value in row]
        if not any(cleaned):
            continue
        writer.writerow(cleaned)

    workbook.close()
    return output.getvalue()


def _uploaded_batch_file_to_csv_text(raw_bytes: bytes, filename: str) -> str:
    suffix = (filename.rsplit('.', 1)[-1] if '.' in filename else '').lower()
    if suffix in {'xlsx', 'xlsm', 'xltx', 'xltm'}:
        return _excel_to_csv_text(raw_bytes)
    if suffix == 'xls':
        raise ValueError('Legacy .xls files are not supported. Please download the latest VFM Batch Transactions template as .xlsx and upload again.')
    raise ValueError('Only the official Excel VFM Batch Transactions template (.xlsx) can be uploaded.')


def parse_and_store_csv(batch: Batch, raw_bytes: bytes, filename: str, user, *, request=None) -> Dict[str, Any]:
    csv_text = _uploaded_batch_file_to_csv_text(raw_bytes, filename)
    allow_duplicate_references = _allows_duplicate_references(batch)

    string_io = io.StringIO(csv_text)
    is_valid, error_message, preview_data = BatchCSVParser.validate_format(
        string_io,
        allow_duplicate_references=allow_duplicate_references,
    )
    if not is_valid:
        raise ValueError(error_message)

    string_io.seek(0)
    transactions = BatchCSVParser.parse_csv(
        string_io,
        allow_duplicate_references=allow_duplicate_references,
    )

    t24_csv_text = build_t24_csv_text_from_transactions(transactions)

    with transaction.atomic():
        save_csv_to_batch(batch, t24_csv_text, filename, original_bytes=raw_bytes)
        statistics = replace_batch_transactions(batch, transactions, user)
        meta = get_client_meta(request)
        BatchAuditLog.log_action(
            batch=batch,
            action=BatchAuditLog.Action.UPDATE,
            performed_by=user,
            ip_address=meta.get('ip_address'),
            user_agent=meta.get('user_agent'),
            details={'csv_upload': True, 'filename': filename, **statistics},
        )

    return {
        'statistics': statistics,
        'preview': preview_data,
        'filename': filename,
    }


def validate_batch_for_submit(batch: Batch) -> List[str]:
    errors = []
    duplicate_file_batches = find_similar_existing_batches(batch, limit=5)
    exact_file_matches = [match for match in duplicate_file_batches if match.get('reason') == 'same uploaded file hash']
    if exact_file_matches:
        refs = ', '.join(match['batch'].reference_number or str(match['batch'].id) for match in exact_file_matches)
        errors.append(f'This Excel batch template has already been used in submitted/processed batch(es): {refs}')
    if not (batch.name or '').strip():
        errors.append('Batch name is required')
    elif not GENERATED_BATCH_NAME_PATTERN.fullmatch(batch.name):
        errors.append('Batch name must be generated as BatchName_YYYYMMDD_0001')
    if not batch.payment_type:
        errors.append('Payment type is required')
    if batch.total_transactions == 0:
        errors.append('At least one transaction is required')
    if batch.invalid_transactions > 0:
        errors.append(f'{batch.invalid_transactions} invalid transaction(s) must be resolved')

    groups = list(
        batch.approval_groups
        .annotate(member_count=Count('members'))
        .only('id', 'group_name', 'required_approvals')
    )
    if not groups:
        errors.append('At least one approval group is required')
    else:
        total_approvers = 0
        total_required_approvals = 0
        for group in groups:
            if group.member_count == 0:
                errors.append(f'Approval group "{group.group_name}" has no members')
            if group.required_approvals < 1:
                errors.append(f'Approval group "{group.group_name}" must require at least 1 approval')
            elif group.required_approvals > group.member_count:
                errors.append(f'Approval group "{group.group_name}": Required Approvals ({group.required_approvals}) cannot exceed the number of members ({group.member_count}). Lower the Required Approvals field or add more members')
            total_required_approvals += group.required_approvals
        if total_required_approvals < 2:
            errors.append('Approval workflow must require at least 2 total approvals across all approval groups')
    return errors


@transaction.atomic
def submit_batch(batch: Batch, user, *, request=None) -> Batch:
    batch = Batch.objects.select_for_update().get(pk=batch.pk)
    if batch.status != Batch.Status.DRAFT:
        raise ValueError(f'Cannot submit batch with status {batch.status}')

    ensure_batch_name_is_final(batch)

    validation_errors = validate_batch_for_submit(batch)
    if validation_errors:
        raise ValueError('; '.join(validation_errors))

    similar_batches = find_similar_existing_batches(batch)
    batch.submit_for_approval(user)
    meta = get_client_meta(request)
    BatchAuditLog.log_action(
        batch=batch,
        action=BatchAuditLog.Action.SUBMIT,
        performed_by=user,
        ip_address=meta.get('ip_address'),
        user_agent=meta.get('user_agent'),
        details={
            'reference_number': batch.reference_number,
            'suspicious_duplicate_matches': [
                {
                    'batch_id': str(match['batch'].id),
                    'reference_number': match['batch'].reference_number,
                    'reason': match['reason'],
                }
                for match in similar_batches
            ],
        },
    )

    similar_batch_ids = [str(match['batch'].id) for match in similar_batches]

    def broadcast_submission_after_commit():
        from .realtime import broadcast_authoriser_batch_update
        broadcast_authoriser_batch_update(batch.id, 'Batch submitted for approval')

    def send_notifications_after_commit():
        if send_batch_submission_notifications is None:
            logger.warning(
                'Celery unavailable for batch %s; sending approval emails synchronously.',
                batch.id,
            )
            try:
                notify_assigned_approvers(batch, request=request)
                if similar_batch_ids:
                    similar = [
                        {'batch': b, 'reason': 'possible duplicate batch'}
                        for b in Batch.objects.filter(pk__in=similar_batch_ids)
                    ]
                    if similar:
                        notify_suspicious_duplicate_batch(batch, similar, request=request)
            except Exception:
                logger.exception('Synchronous approval notification failed for batch %s.', batch.id)
            return
        try:
            send_batch_submission_notifications.delay(str(batch.id), similar_batch_ids)
        except Exception:
            logger.exception(
                'Batch %s: Celery task could not be queued; falling back to synchronous email.',
                batch.id,
            )
            try:
                notify_assigned_approvers(batch, request=request)
            except Exception:
                logger.exception('Synchronous fallback approval notification failed for batch %s.', batch.id)

    transaction.on_commit(broadcast_submission_after_commit)
    transaction.on_commit(send_notifications_after_commit)
    return batch


def get_batch_stats(user, *, is_approver: bool) -> Dict[str, Any]:
    # The list is intentionally visible to all users, so stats share its same
    # Batch.objects.all() scope.  Do not use the list queryset here: its
    # prefetches are useful for cards but add joins and object work to counts.
    qs = Batch.objects.all()
    totals = qs.aggregate(
        total=Count('id'),
        draft=Count('id', filter=Q(status=Batch.Status.DRAFT)),
        pending=Count('id', filter=Q(status=Batch.Status.PENDING_APPROVAL)),
        approved=Count('id', filter=Q(status=Batch.Status.APPROVED)),
        processed=Count('id', filter=Q(status=Batch.Status.PROCESSED)),
        completed=Count('id', filter=Q(status=Batch.Status.COMPLETED)),
        rejected=Count('id', filter=Q(status=Batch.Status.CANCELLED, rejection_type=Batch.RejectionType.FINAL)),
        deleted=Count('id', filter=Q(status=Batch.Status.CANCELLED)),
        processing=Count('id', filter=Q(status=Batch.Status.PROCESSING)),
        total_value=Sum('total_amount'),
    )
    total_value = totals['total_value'] or Decimal('0.00')
    completed_amount = get_total_successful_t24_result_amount()
    return {
        'total': totals['total'],
        'draft': totals['draft'],
        'pending': totals['pending'],
        'approved': totals['approved'],
        'processed': totals['processed'],
        'completed': totals['completed'],
        'completed_amount': float(completed_amount),
        'completed_value': float(completed_amount),
        'completed_amount_display': f"MWK {completed_amount:,.0f}",
        'rejected': totals['rejected'],
        'deleted': totals['deleted'],
        'processing': totals['processing'],
        'total_value': float(total_value),
    }
