import csv
import base64
import io
import json
import logging
import mimetypes
import random
import string
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal
from functools import wraps

from django.shortcuts import render, get_object_or_404, redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.http import HttpResponse, JsonResponse, HttpResponseForbidden
from django.core.cache import cache
from django.contrib.auth.decorators import login_required
from django.db.models import BooleanField, Case, CharField, Count, Exists, F, IntegerField, Max, Min, OuterRef, Prefetch, Q, Sum, Value, When, Window
from django.db.models.functions import Cast, RowNumber, TruncMonth
from django.db import transaction
from django.views import View
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_POST, require_http_methods, require_GET
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.core.exceptions import ValidationError
from django.core.paginator import EmptyPage, PageNotAnInteger, Paginator
from django.core.serializers.json import DjangoJSONEncoder

from userManagement.decorators import app_view
from vfmSuite.rate_limit import rate_limit
LAYOUT_SESSION_KEY = 'vfm_batch_layout_choice'
ALLOWED_LAYOUT_CHOICES = {'sidebar', 'top-fluid'}
REVERSAL_TOUR_FEATURE_KEY = 'batch_reversal_v3'


def normalize_layout_choice(choice):
    choice = (choice or '').strip().lower()
    if choice == 'top':
        return 'top-fluid'
    if choice in ALLOWED_LAYOUT_CHOICES:
        return choice
    return ''


def resolve_batch_layout(request):
    """Resolve and persist layout preference: URL override > session > default."""
    query_layout = (request.GET.get('layout') or '').strip().lower()
    query_fluid = (request.GET.get('fluid') or '').strip().lower()
    query_choice = ''
    if query_layout:
        query_choice = 'top-fluid' if query_layout == 'top' and query_fluid in {'', '1', 'true', 'yes'} else normalize_layout_choice(query_layout)
        if query_choice:
            request.session[LAYOUT_SESSION_KEY] = query_choice

    choice = query_choice or normalize_layout_choice(request.session.get(LAYOUT_SESSION_KEY)) or 'sidebar'
    return {
        'batch_layout_choice': choice,
        'active_layout': 'top' if choice == 'top-fluid' else 'sidebar',
        'fluid_enabled': choice == 'top-fluid',
    }


from .models import (
    Batch, BatchApprovalMember, BatchApprovalGroup,
    BatchSupportingDocument, BatchAuditLog, BatchApprover, BatchNotification,
    BatchT24ResultRecord, BatchTransaction, FeatureTour,
)
from . import batch_services
from .notifications import notify_batch_approval_otp
from .realtime import broadcast_authoriser_batch_update, broadcast_batch_update
from .validators import validate_batch_upload_file, validate_supporting_document

try:
    from .tasks import send_batch_approval_otp, send_batch_approval_notifications
except ImportError:
    send_batch_approval_otp = None
    send_batch_approval_notifications = None

logger = logging.getLogger(__name__)


ALLOWED_SUPPORTING_DOCUMENT_EXTENSIONS = {'pdf', 'jpg', 'jpeg', 'png', 'gif', 'webp', 'xlsx', 'xlsm', 'xltx', 'xltm', 'csv'}
ALLOWED_SUPPORTING_DOCUMENT_TYPES_LABEL = 'PDF, images, and Excel/CSV files only'


def _document_inline_response(document, as_attachment=False):
    if not document.document_data:
        return HttpResponse('Document content not found', status=404)
    content_type = mimetypes.guess_type(document.original_filename)[0] or 'application/octet-stream'
    response = HttpResponse(bytes(document.document_data), content_type=content_type)
    disposition = 'attachment' if as_attachment else 'inline'
    response['Content-Disposition'] = f'{disposition}; filename="{document.original_filename}"'
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@login_required
def batch_document_download(request, doc_id):
    document = get_object_or_404(BatchSupportingDocument.objects.select_related('batch'), id=doc_id)
    return _document_inline_response(document, as_attachment=True)


@login_required
@xframe_options_sameorigin
def batch_document_thumbnail(request, doc_id):
    document = get_object_or_404(BatchSupportingDocument.objects.select_related('batch'), id=doc_id)
    if not document.document_data:
        return HttpResponse('Document content not found', status=404)

    ext = (document.file_type or '').lower().lstrip('.')
    data = bytes(document.document_data)

    if ext in {'jpg', 'jpeg', 'png', 'gif', 'webp'}:
        return _document_inline_response(document, as_attachment=False)

    if ext == 'pdf':
        try:
            import fitz
            pdf = fitz.open(stream=data, filetype='pdf')
            page = pdf[0]
            pix = page.get_pixmap(matrix=fitz.Matrix(0.45, 0.45), alpha=False)
            response = HttpResponse(pix.tobytes('png'), content_type='image/png')
            response['X-Content-Type-Options'] = 'nosniff'
            return response
        except Exception:
            pass

    return HttpResponse(status=204)


@login_required
@xframe_options_sameorigin
def batch_document_preview(request, doc_id):
    document = get_object_or_404(BatchSupportingDocument.objects.select_related('batch'), id=doc_id)
    if not document.document_data:
        return HttpResponse('Document content not found', status=404)

    ext = (document.file_type or '').lower().lstrip('.')
    if ext == 'pdf' or document.original_filename.lower().endswith('.pdf'):
        try:
            import fitz
            pdf = fitz.open(stream=bytes(document.document_data), filetype='pdf')
            pages = []
            for page in pdf[:30]:
                pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
                encoded = base64.b64encode(pix.tobytes('png')).decode('ascii')
                pages.append(f'<img class="pdf-page" src="data:image/png;base64,{encoded}" alt="PDF page">')
            html = f'''<!doctype html><html><head><meta charset="utf-8"><style>
                html,body{{margin:0;background:#f1f3f4;font-family:Arial,sans-serif;}}
                .pdf-pages{{padding:18px;display:flex;flex-direction:column;align-items:center;gap:16px;}}
                .pdf-page{{max-width:100%;width:min(980px,100%);height:auto;background:white;box-shadow:0 10px 30px rgba(0,0,0,.18);border-radius:2px;}}
                .note{{font-size:12px;color:#5f6368;margin:0 0 4px;}}
            </style></head><body><main class="pdf-pages">{''.join(pages)}{('<p class="note">Preview limited to first 30 pages.</p>' if len(pdf) > 30 else '')}</main></body></html>'''
            response = HttpResponse(html, content_type='text/html; charset=utf-8')
            response['Content-Disposition'] = f'inline; filename="{document.original_filename}.html"'
            response['X-Content-Type-Options'] = 'nosniff'
            return response
        except Exception:
            content_type = 'application/pdf'
    else:
        content_type = mimetypes.guess_type(document.original_filename)[0] or 'application/octet-stream'
    response = HttpResponse(bytes(document.document_data), content_type=content_type)
    response['Content-Disposition'] = f'inline; filename="{document.original_filename}"'
    response['X-Content-Type-Options'] = 'nosniff'
    return response



def require_approver(view_func):
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return render(request, 'errors/403-error.html', {
                'error_detail': 'Login required to access this page.'
            }, status=403)
        if not is_batch_approver(request.user):
            return render(request, 'errors/403-error.html', {
                'error_detail': 'You do not have permission to access this page.'
            }, status=403)
        return view_func(request, *args, **kwargs)
    return wrapper


def _batch_initials(batch):
    words = [word for word in (batch.name or batch.reference_number or 'Batch').replace('_', ' ').split() if word]
    return ''.join(word[0] for word in words[:2]).upper() or 'BT'


def _money_short(value):
    value = Decimal(value or 0)
    if value >= Decimal('999950000'):
        return f'MWK {value / Decimal("1000000000"):.1f}B'
    if value >= Decimal('1000000'):
        return f'MWK {value / Decimal("1000000"):.1f}M'
    if value >= Decimal('1000'):
        return f'MWK {value / Decimal("1000"):.1f}K'
    return f'MWK {value:.2f}'


def _batch_card(batch):
    prefetched_groups = getattr(batch, '_prefetched_objects_cache', {}).get('approval_groups')
    has_approval_groups = bool(prefetched_groups) if prefetched_groups is not None else batch.approval_groups.exists()
    return {
        'id': batch.id,
        'name': batch.name,
        'initials': _batch_initials(batch),
        'reference_number': batch.reference_number,
        'payment_type': batch.get_payment_type_display() if batch.payment_type else 'Not selected',
        'amount': batch.total_amount,
        'amount_display': _money_short(batch.total_amount),
        'status': batch.status,
        'status_label': batch.get_status_display(),
        'total_transactions': batch.total_transactions,
        'invalid_transactions': batch.invalid_transactions,
        'created_at': batch.created_at,
        'updated_at': batch.updated_at,
        'days_old': max((timezone.now() - batch.created_at).days, 0),
        'edit_url': f'/vfmBatchProcessing/transactions/batch/{batch.id}/edit/',
        'details_url': f'/vfmBatchProcessing/transactions/batch/{batch.id}/details/',
        'delete_url': reverse('vfmBatchProcessing:batch_delete_draft', args=[batch.id]),
        'has_csv': bool(batch.csv_content),
        'has_approval_groups': has_approval_groups,
    }


def _get_batch_details_url(user, batch):
    if is_batch_approver(user):
        return reverse('vfmBatchProcessing:authoriser_batch_transaction_details', args=[batch.id])
    return reverse('vfmBatchProcessing:batch_transaction_details', args=[batch.id])


def get_dashboard_context(user=None):
    now = timezone.now()
    if user is None or not getattr(user, 'is_authenticated', False):
        return {
            'levy_notice': True,
            'stats': {'transactions': 0, 'invoices': 0, 'payment_links': 0, 'products': 0},
            'business_name': 'My-investment',
            'current_datetime': now.strftime('%A, %B %d, %Y'),
        }

    is_approver = is_batch_approver(user)
    system_batches = Batch.objects.all().prefetch_related('approval_groups__members__user').distinct()
    if is_approver:
        batches = system_batches
    else:
        batches = Batch.objects.filter(created_by=user).prefetch_related('approval_groups__members__user')
    stats_batches = Batch.objects.all()
    analytics_batches = Batch.objects.all()
    month_start = timezone.localtime(now).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    previous_month_start = (month_start - timedelta(days=1)).replace(day=1)
    current_month = batches.filter(created_at__gte=month_start)
    previous_month = batches.filter(created_at__gte=previous_month_start, created_at__lt=month_start)

    total_batches = stats_batches.count()
    total_value = stats_batches.aggregate(total=Sum('total_amount'))['total'] or Decimal('0')
    completed_value_cache_key = 'vfm_dash:system_completed_value'
    completed_value = cache.get(completed_value_cache_key)
    if completed_value is None:
        # Do not block the first page render on scanning every T24 result row.
        # A previously cached exact value is still used; on a cold cache the
        # completed batch total provides a fast dashboard value.
        completed_value = stats_batches.filter(
            status=Batch.Status.COMPLETED,
        ).aggregate(total=Sum('total_amount'))['total'] or Decimal('0')
        cache.set(completed_value_cache_key, completed_value, 300)
    month_summary = current_month.aggregate(
        total=Sum('total_amount'),
        count=Count('id'),
        transactions=Sum('total_transactions'),
    )
    month_value = month_summary['total'] or Decimal('0')
    current_month_count = month_summary['count'] or 0
    current_month_transactions = month_summary['transactions'] or 0
    previous_value = previous_month.aggregate(total=Sum('total_amount'))['total'] or Decimal('0')
    month_change = 0 if previous_value == 0 else round(((month_value - previous_value) / previous_value) * 100, 1)

    status_counts = {row['status']: row['count'] for row in stats_batches.values('status').annotate(count=Count('id'))}
    failed_count = sum(status_counts.get(status, 0) for status in (
        Batch.Status.REJECTED,
        Batch.Status.FAILED,
    ))
    deleted_count = status_counts.get(Batch.Status.CANCELLED, 0)
    draft_qs = batches.filter(status=Batch.Status.DRAFT).order_by('created_at')
    pending_qs = batches.filter(status=Batch.Status.PENDING_APPROVAL).order_by('submitted_at', 'created_at')
    rejected_qs = batches.filter(
        status=Batch.Status.CANCELLED,
        rejection_type=Batch.RejectionType.FINAL,
    ).order_by('-rejected_at', '-updated_at')
    system_draft_qs = system_batches.filter(status=Batch.Status.DRAFT).order_by('created_at')
    system_pending_qs = system_batches.filter(status=Batch.Status.PENDING_APPROVAL).order_by('submitted_at', 'created_at')
    system_rejected_qs = system_batches.filter(
        status=Batch.Status.CANCELLED,
        rejection_type=Batch.RejectionType.FINAL,
    ).order_by('-rejected_at', '-updated_at')
    processing_qs = batches.filter(status__in=[Batch.Status.PROCESSING, Batch.Status.APPROVED]).order_by('-updated_at')
    processed_week_qs = batches.filter(status=Batch.Status.PROCESSED, processed_at__gte=now - timedelta(days=7))

    def build_draft_cards(queryset):
        cards = []
        for batch in queryset[:5]:
            card = _batch_card(batch)
            issues = []
            if not card['has_csv']:
                issues.append('Missing CSV')
            if not card['has_approval_groups']:
                issues.append('Missing approvers')
            if card['invalid_transactions']:
                issues.append(f"{card['invalid_transactions']} invalid row(s)")
            card['issues'] = issues or ['Ready to continue']
            card['can_edit'] = batch.created_by_id == user.id
            cards.append(card)
        return cards

    def build_pending_cards(queryset):
        cards = []
        bottleneck_counter = Counter()
        bottleneck_days = defaultdict(list)
        for batch in queryset[:8]:
            groups = []
            submitted_at = batch.submitted_at or batch.created_at
            pending_days = max((now - submitted_at).days, 0)
            for group in batch.approval_groups.all():
                members = list(group.members.all())
                approvals = sum(member.has_approved for member in members)
                pending_members = [member.user.get_full_name() or member.user.username for member in members if not member.has_approved]
                if pending_members:
                    bottleneck_counter[group.group_name] += 1
                    bottleneck_days[group.group_name].append(pending_days)
                groups.append({
                    'name': group.group_name,
                    'approvals': approvals,
                    'required': group.required_approvals,
                    'pending_members': pending_members,
                    'complete': approvals >= group.required_approvals,
                })
            reminder_anchor = batch.last_approval_reminder_sent_at or submitted_at
            next_reminder_at = reminder_anchor + timedelta(days=1)
            remaining = next_reminder_at - now
            card = _batch_card(batch)
            card.update({
                'pending_days': pending_days,
                'groups': groups,
                'reminder_due': now >= next_reminder_at,
                'next_reminder_at': next_reminder_at,
                'reminder_wait_hours': max(0, int((remaining.total_seconds() + 3599) // 3600)),
                'reminder_count': batch.approval_reminder_count,
            })
            cards.append(card)
        return cards, bottleneck_counter, bottleneck_days

    def build_rejected_cards(queryset):
        cards = []
        for batch in queryset[:5]:
            card = _batch_card(batch)
            card['rejected_by'] = batch.rejected_by.get_full_name() or batch.rejected_by.username if batch.rejected_by else 'Approver'
            card['rejection_reason'] = batch.rejection_reason
            cards.append(card)
        return cards

    draft_cards = build_draft_cards(draft_qs)
    pending_cards, bottleneck_counter, bottleneck_days = build_pending_cards(pending_qs)
    rejected_cards = build_rejected_cards(rejected_qs)
    if is_approver:
        system_draft_cards = draft_cards
        system_pending_cards = pending_cards
        system_rejected_cards = rejected_cards
    else:
        system_draft_cards = build_draft_cards(system_draft_qs)
        system_pending_cards, _, _ = build_pending_cards(system_pending_qs)
        system_rejected_cards = build_rejected_cards(system_rejected_qs)

    validation_summary = batches.aggregate(
        invalid_rows=Sum('invalid_transactions'),
        total_rows=Sum('total_transactions'),
    )
    invalid_rows = validation_summary['invalid_rows'] or 0
    total_rows = validation_summary['total_rows'] or 0
    valid_percent = round(((total_rows - invalid_rows) / total_rows) * 100, 1) if total_rows else 100

    duplicate_warnings = []
    for log in BatchAuditLog.objects.filter(action=BatchAuditLog.Action.SUBMIT).select_related('batch').order_by('-performed_at')[:20]:
        matches = (log.details or {}).get('suspicious_duplicate_matches') or []
        if matches:
            duplicate_warnings.append({'batch': _batch_card(log.batch), 'matches': matches, 'performed_at': log.performed_at})
        if len(duplicate_warnings) >= 3:
            break

    activity = BatchAuditLog.objects.filter(batch__created_by=user).select_related('batch', 'performed_by').order_by('-performed_at')[:6]

    month_windows = []
    for offset in range(5, -1, -1):
        month_index = month_start.year * 12 + month_start.month - 1 - offset
        month = month_start.replace(
            year=month_index // 12,
            month=month_index % 12 + 1,
            day=1,
        )
        next_month_index = month_index + 1
        next_month = month_start.replace(
            year=next_month_index // 12,
            month=next_month_index % 12 + 1,
            day=1,
        )
        month_windows.append((month, next_month))

    period_start = month_windows[0][0]
    period_end = month_windows[-1][1]
    month_labels = []
    transaction_series = []
    value_series = []
    value_series_mwk = []
    monthly_volume_series = []
    turnaround_series = []
    monthly_batch_rows = analytics_batches.filter(
        created_at__gte=period_start,
        created_at__lt=period_end,
    ).annotate(month=TruncMonth('created_at')).values('month').annotate(
        transactions=Sum('total_transactions'),
        amount=Sum('total_amount'),
    )
    monthly_batches = {
        (row['month'].year, row['month'].month): row
        for row in monthly_batch_rows
    }
    monthly_submissions = {
        (row['month'].year, row['month'].month): row['count']
        for row in analytics_batches.filter(
            submitted_at__gte=period_start,
            submitted_at__lt=period_end,
        ).annotate(month=TruncMonth('submitted_at')).values('month').annotate(count=Count('id'))
    }
    turnaround_by_month = defaultdict(list)
    approved_rows = analytics_batches.exclude(submitted_at__isnull=True).filter(
        approval_groups__approved_at__gte=period_start,
        approval_groups__approved_at__lt=period_end,
    ).annotate(approval_month=TruncMonth('approval_groups__approved_at')).values(
        'approval_month', 'id', 'submitted_at',
    ).annotate(latest_approval_at=Max('approval_groups__approved_at'))
    for row in approved_rows:
        if row['latest_approval_at'] and row['submitted_at']:
            hours = max((row['latest_approval_at'] - row['submitted_at']).total_seconds() / 3600, 0)
            turnaround_by_month[(row['approval_month'].year, row['approval_month'].month)].append(hours)

    for month, _next_month in month_windows:
        month_labels.append(month.strftime('%b'))
        month_key = (month.year, month.month)
        month_batch = monthly_batches.get(month_key, {})
        transaction_series.append(month_batch.get('transactions') or 0)
        month_value = month_batch.get('amount') or Decimal('0')
        value_series.append(float(month_value / Decimal('1000000')))
        value_series_mwk.append(float(month_value))
        monthly_volume_series.append(monthly_submissions.get(month_key, 0))
        turnaround_hours = turnaround_by_month.get(month_key, [])
        turnaround_series.append(round(sum(turnaround_hours) / len(turnaround_hours), 1) if turnaround_hours else 0)

    type_rows = analytics_batches.exclude(payment_type='').values('payment_type').annotate(count=Count('id')).order_by('-count')[:4]
    type_breakdown = [{'label': dict(Batch.PaymentType.choices).get(row['payment_type'], row['payment_type']), 'count': row['count']} for row in type_rows]

    completed_reconciliation = []
    processed_result_batches = []
    recent_result_records = []
    recent_result_batches = list(
        analytics_batches.filter(status=Batch.Status.COMPLETED, t24_result_records__isnull=False)
        .distinct()
        .order_by('-processed_at', '-updated_at')[:10]
    )
    for batch in recent_result_batches:
        processed_result_batches.append({
            'batch_name': batch.name,
            'reference_number': batch.reference_number,
        })
    recent_result_batch_ids = [batch.id for batch in recent_result_batches]
    if recent_result_batch_ids:
        recent_result_records = BatchT24ResultRecord.objects.filter(
            batch_id__in=recent_result_batch_ids,
        ).annotate(
            result_position=Window(
                expression=RowNumber(),
                partition_by=[F('batch_id')],
                order_by=[F('success').desc(), F('row_number').asc()],
            ),
        ).filter(
            result_position__lte=25,
        ).select_related('batch').only(
            'batch_id', 'batch__name', 'batch__reference_number',
            'ft_id', 'success', 'error_message', 'status', 'row_number',
            'credit_amount', 'amount_credited', 'loc_amt_credited', 'debit_amount',
            'credit_acct_no', 'debit_acct_no', 'created_at',
        ).order_by('batch_id', 'result_position')
        for record in recent_result_records.iterator(chunk_size=250):
            amount = (
                batch_services._parse_t24_amount(record.credit_amount)
                or batch_services._parse_t24_amount(record.amount_credited)
                or batch_services._parse_t24_amount(record.loc_amt_credited)
                or batch_services._parse_t24_amount(record.debit_amount)
                or Decimal('0')
            )
            completed_reconciliation.append({
                'batch_name': record.batch.name,
                'reference_number': record.batch.reference_number,
                'details_url': f'/vfmBatchProcessing/transactions/batch/{record.batch_id}/details/',
                'ft_id': record.ft_id or '—',
                'account': record.credit_acct_no or record.debit_acct_no or '—',
                'amount_display': _money_short(amount),
                'status': 'Success' if record.success else 'Failed',
                'success': record.success,
                'message': record.error_message or record.status or 'Processed',
                'processed_at': record.created_at,
            })

    completed_amount_qs = analytics_batches.filter(status=Batch.Status.COMPLETED)
    visible_batch_ids = analytics_batches.values('id')
    all_result_records = BatchT24ResultRecord.objects.filter(batch_id__in=visible_batch_ids)
    result_counts = all_result_records.aggregate(
        successful=Count('id', filter=Q(success=True)),
        failed=Count('id', filter=Q(success=False)),
    )
    result_success_count = result_counts['successful'] or 0
    result_failed_count = result_counts['failed'] or 0
    result_analytics = {
        'labels': ['Successful', 'Failed'],
        'series': [result_success_count, result_failed_count],
    }
    reconciliation_chart = {
        'labels': [],
        'expected_series': [],
        'successful_series': [],
    }
    reconciliation_expected = completed_amount_qs.filter(
        processed_at__gte=period_start,
        processed_at__lt=period_end,
    ).annotate(month=TruncMonth('processed_at')).values('month').annotate(total=Sum('total_amount'))
    expected_by_month = {
        (row['month'].year, row['month'].month): row['total'] or Decimal('0')
        for row in reconciliation_expected
    }
    successful_by_month = defaultdict(lambda: Decimal('0'))
    successful_records = BatchT24ResultRecord.objects.filter(
        batch__status=Batch.Status.COMPLETED,
        batch__processed_at__gte=period_start,
        batch__processed_at__lt=period_end,
        success=True,
    ).only(
        'batch__processed_at', 'credit_amount', 'amount_credited',
        'loc_amt_credited', 'debit_amount',
    ).select_related('batch')
    for record in successful_records.iterator(chunk_size=2000):
        amount = (
            batch_services._parse_t24_amount(record.credit_amount)
            or batch_services._parse_t24_amount(record.amount_credited)
            or batch_services._parse_t24_amount(record.loc_amt_credited)
            or batch_services._parse_t24_amount(record.debit_amount)
            or Decimal('0')
        )
        processed_month = timezone.localtime(record.batch.processed_at)
        successful_by_month[(processed_month.year, processed_month.month)] += amount

    for month, _next_month in month_windows:
        month_key = (month.year, month.month)
        expected_total = expected_by_month.get(month_key, Decimal('0'))
        successful_total = successful_by_month.get(month_key, Decimal('0'))
        reconciliation_chart['labels'].append(month.strftime('%b'))
        reconciliation_chart['expected_series'].append(float(expected_total / Decimal('1000000')))
        reconciliation_chart['successful_series'].append(float(successful_total / Decimal('1000000')))

    risk_band_definitions = [
        ('Low', 'MWK 0 – 100M', Decimal('0'), Decimal('100000000'), False),
        ('Medium', '> MWK 100M – 200M', Decimal('100000000'), Decimal('200000000'), True),
        ('High', '> MWK 200M – 500M', Decimal('200000000'), Decimal('500000000'), True),
        ('Critical', '> MWK 500M', Decimal('500000000'), None, True),
    ]
    amount_risk_bands = []
    for label, range_label, minimum, maximum, strict_minimum in risk_band_definitions:
        band_qs = completed_amount_qs.filter(total_amount__gt=minimum) if strict_minimum else completed_amount_qs.filter(total_amount__gte=minimum)
        if maximum is not None:
            band_qs = band_qs.filter(total_amount__lte=maximum)
        summary = band_qs.aggregate(count=Count('id'), total=Sum('total_amount'))
        amount_risk_bands.append({
            'label': label,
            'range': range_label,
            'count': summary['count'] or 0,
            'total_display': _money_short(summary['total'] or Decimal('0')),
        })

    status_distribution = []
    for status, label in Batch.Status.choices:
        count = status_counts.get(status, 0)
        percent = round((count / total_batches) * 100) if total_batches else 0
        status_distribution.append({'status': status, 'label': label, 'count': count, 'percent': percent})

    bottlenecks = []
    for name, count in bottleneck_counter.most_common(5):
        days = bottleneck_days[name]
        bottlenecks.append({'name': name, 'count': count, 'avg_days': round(sum(days) / len(days), 1) if days else 0})

    action_required = []
    for card in system_draft_cards:
        priority = 'High' if any(issue != 'Ready to continue' for issue in card.get('issues', [])) else 'Medium'
        action_required.append({
            'type': 'Draft',
            'batch': card,
            'issue': ', '.join(card.get('issues') or ['Continue draft']),
            'age': f"{card.get('days_old', 0)}d",
            'priority': priority,
            'action_label': 'Continue' if card['can_edit'] else 'View',
            'action_url': card.get('edit_url') if card['can_edit'] else card.get('details_url'),
        })
    for card in system_rejected_cards:
        action_required.append({
            'type': 'Rejected',
            'batch': card,
            'issue': card.get('rejection_reason') or 'Permanently rejected',
            'age': 'Closed',
            'priority': 'Info',
            'action_label': 'View',
            'action_url': card.get('details_url'),
        })
    for warning in duplicate_warnings:
        action_required.append({
            'type': 'Duplicate',
            'batch': warning['batch'],
            'issue': f"{len(warning.get('matches') or [])} possible duplicate match(es)",
            'age': 'Review',
            'priority': 'High',
            'action_label': 'Review',
            'action_url': warning['batch'].get('details_url'),
        })
    action_required = action_required[:8]

    approval_reminders = []
    for card in system_pending_cards:
        pending_names = []
        for group in card.get('groups', []):
            pending_names.extend(group.get('pending_members') or [])
        approval_reminders.append({
            'batch': card,
            'waiting_days': card.get('pending_days', 0),
            'pending_people': pending_names[:4],
            'pending_count': len(pending_names),
            'reminder_due': card.get('reminder_due', False),
            'reminder_wait_hours': card.get('reminder_wait_hours', 0),
            'reminder_count': card.get('reminder_count', 0),
        })

    lifecycle_batches = []
    for batch in system_batches.order_by('-updated_at')[:6]:
        lifecycle_batches.append({
            'name': batch.name,
            'reference_number': batch.reference_number,
            'details_url': f'/vfmBatchProcessing/transactions/batch/{batch.id}/details/',
            'status': batch.status,
            'status_label': batch.get_status_display(),
            'updated_at': batch.updated_at,
            'current_step': {
                Batch.Status.DRAFT: 1,
                Batch.Status.PENDING_APPROVAL: 2,
                Batch.Status.APPROVED: 3,
                Batch.Status.PROCESSING: 4,
                Batch.Status.PROCESSED: 5,
                Batch.Status.COMPLETED: 5,
                Batch.Status.REJECTED: 2,
            }.get(batch.status, 1),
        })

    recent_accounts_cache_key = 'vfm_dash:system_recent_accounts'
    recent_accounts = cache.get(recent_accounts_cache_key)
    if recent_accounts is None:
        recent_accounts = []
        tx_rows = (
            BatchTransaction.objects.all()
            .exclude(credited_account='')
            .values('credited_account', 'beneficiary_name')
            .annotate(count=Count('id'), total=Sum('amount'), last_used=Max('created_at'))
            .order_by('-last_used')[:8]
        )
        for row in tx_rows:
            recent_accounts.append({
                'account': row['credited_account'],
                'beneficiary_name': row['beneficiary_name'] or 'Unnamed beneficiary',
                'count': row['count'],
                'total_display': _money_short(row['total'] or Decimal('0')),
                'last_used': row['last_used'],
            })
        cache.set(recent_accounts_cache_key, recent_accounts, 60)

    processing_results_summary = {
        'successful_count': result_success_count,
        'failed_count': result_failed_count,
        'total_records': result_success_count + result_failed_count,
        'recent_batch': processed_result_batches[0] if processed_result_batches else None,
        'failed_rows': [row for row in completed_reconciliation if not row.get('success')][:5],
    }
    draft_summary = draft_qs.annotate(
        has_approval_group=Exists(BatchApprovalGroup.objects.filter(batch_id=OuterRef('pk'))),
    ).aggregate(
        total=Count('id'),
        missing_csv=Count('id', filter=Q(csv_content__isnull=True)),
        missing_approvers=Count('id', filter=Q(has_approval_group=False)),
        with_invalid_rows=Count('id', filter=Q(invalid_transactions__gt=0)),
        older_7=Count('id', filter=Q(created_at__lt=now - timedelta(days=7))),
        older_14=Count('id', filter=Q(created_at__lt=now - timedelta(days=14))),
        older_30=Count('id', filter=Q(created_at__lt=now - timedelta(days=30))),
        oldest_created_at=Min('created_at'),
    )
    oldest_created_at = draft_summary['oldest_created_at']
    draft_health = {
        'total': draft_summary['total'] or 0,
        'missing_csv': draft_summary['missing_csv'] or 0,
        'missing_approvers': draft_summary['missing_approvers'] or 0,
        'with_invalid_rows': draft_summary['with_invalid_rows'] or 0,
        'older_7': draft_summary['older_7'] or 0,
        'older_14': draft_summary['older_14'] or 0,
        'older_30': draft_summary['older_30'] or 0,
        'oldest_days': max((now - oldest_created_at).days, 0) if oldest_created_at else 0,
    }

    return {
        'levy_notice': True,
        'business_name': 'My-investment',
        'current_datetime': now.strftime('%A, %B %d, %Y'),
        'stats': {
            'total_batches': total_batches,
            'total_value': total_value,
            'total_value_display': _money_short(total_value),
            'month_value_display': _money_short(month_value),
            'month_change': month_change,
            'pending': status_counts.get(Batch.Status.PENDING_APPROVAL, 0),
            'approved': status_counts.get(Batch.Status.APPROVED, 0),
            'processed': status_counts.get(Batch.Status.PROCESSED, 0),
            'completed': status_counts.get(Batch.Status.COMPLETED, 0),
            'completed_value_display': f"MWK {completed_value:,.0f}" if completed_value else 'MWK 0',
            'failed': failed_count,
            'deleted': deleted_count,
            'drafts': status_counts.get(Batch.Status.DRAFT, 0),
            'transactions_this_month': current_month_transactions,
            'avg_batch_value_display': _money_short(month_value / current_month_count) if current_month_count else 'MWK 0.00',
        },
        'draft_health': draft_health,
        'action_required': action_required,
        'approval_reminders': approval_reminders,
        'lifecycle_batches': lifecycle_batches,
        'recent_accounts': recent_accounts,
        'processing_results_summary': processing_results_summary,
        'draft_batches': draft_cards,
        'pending_batches': pending_cards,
        'rejected_batches': rejected_cards,
        'processing_batches': [_batch_card(batch) for batch in processing_qs[:5]],
        'processed_week': {
            'count': processed_week_qs.count(),
            'value_display': _money_short(processed_week_qs.aggregate(total=Sum('total_amount'))['total'] or Decimal('0')),
            'transactions': processed_week_qs.aggregate(total=Sum('total_transactions'))['total'] or 0,
        },
        'validation_quality': {
            'valid_percent': valid_percent,
            'invalid_rows': invalid_rows,
            'total_rows': total_rows,
            'top_issue': 'Review row-level validation errors' if invalid_rows else 'No recurring validation issue',
        },
        'duplicate_warnings': duplicate_warnings,
        'activity_logs': activity,
        'chart_data': {
            'month_labels': month_labels,
            'transaction_series': transaction_series,
            'value_series': value_series,
            'value_series_mwk': value_series_mwk,
            'monthly_volume_series': monthly_volume_series,
            'turnaround_series': turnaround_series,
        },
        'type_breakdown': type_breakdown,
        'completed_reconciliation': completed_reconciliation,
        'processed_result_batch_refs': processed_result_batches,
        'result_analytics': result_analytics,
        'reconciliation_chart': reconciliation_chart,
        'amount_risk_bands': amount_risk_bands,
        'status_distribution': status_distribution,
        'aging_alerts': {
            'old_drafts': draft_health['older_7'],
            'old_pending': pending_qs.filter(submitted_at__lt=now - timedelta(days=2)).count(),
            'processing_delays': batches.filter(status=Batch.Status.PROCESSING, updated_at__lt=now - timedelta(hours=2)).count(),
            'uncorrected_rejections': rejected_qs.count(),
        },
        'bottlenecks': bottlenecks,
        'quick_actions': True,
        'sample_csv_url': '',
    }

def get_dashboard_context_cached(user, ttl=60):
    key = f'vfm_dash_ctx:{user.pk}:{int(is_batch_approver(user))}'
    ctx = cache.get(key)
    if ctx is None:
        ctx = get_dashboard_context(user)
        ctx['activity_logs'] = list(ctx.get('activity_logs', []))
        cache.set(key, ctx, ttl)
    return ctx
@login_required
def settings_page(request):
    from .models import GroupNotificationEmail

    is_superadmin = bool(request.user.is_superuser)

    if request.method == 'POST':
        is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        if not is_superadmin:
            error_message = 'Only superadmins can edit batch creation group notification settings.'
            if is_ajax:
                return JsonResponse({'success': False, 'error': error_message}, status=403)
            return redirect('vfmBatchProcessing:settings')

        addresses = request.POST.getlist('group_email_address')
        GroupNotificationEmail.objects.all().delete()
        seen = set()
        saved = []
        for i, address in enumerate(addresses):
            address = address.strip().lower()
            if not address or address in seen:
                continue
            seen.add(address)
            types = request.POST.getlist(f'group_email_types_{i}')
            types = [t for t in types if t in ('created', 'completed')]
            if types:
                GroupNotificationEmail.objects.create(address=address, types=types)
                saved.append({'address': address, 'types': types})
        if is_ajax:
            return JsonResponse({'success': True, 'saved_count': len(saved)})
        return redirect('vfmBatchProcessing:settings')

    entries = list(GroupNotificationEmail.objects.all())
    return render(request, 'vfmBatchProcessing/normalUser/settings.html', {
        'group_notification_emails': entries,
        'is_superadmin': is_superadmin,
    })


@login_required
@require_POST
def api_mark_notifications_read(request):
    BatchNotification.objects.filter(user=request.user, is_read=False).update(is_read=True, read_at=timezone.now())
    return JsonResponse({'success': True})


@login_required
def api_authoriser_header_search(request):
    if not is_batch_approver(request.user):
        return JsonResponse({'results': []}, status=403)

    query = (request.GET.get('q') or '').strip()
    scope = (request.GET.get('scope') or 'all').strip().lower()
    if scope not in {'all', 'batches', 'pages'}:
        scope = 'all'
    results = []

    static_items = [
        {
            'title': 'Authoriser Dashboard',
            'description': 'Approval overview and workflow summary',
            'url': reverse('vfmBatchProcessing:authoriser_dashboard'),
            'icon': 'fa-chart-pie',
            'type': 'Page',
            'keywords': 'dashboard overview authoriser approval',
        },
        {
            'title': 'Pending Authorisations',
            'description': 'Review and approve assigned batches',
            'url': reverse('vfmBatchProcessing:authoriser_batch_transactions'),
            'icon': 'fa-layer-group',
            'type': 'Page',
            'keywords': 'pending authorisations approvals batches transactions',
        },
        {
            'title': 'Notifications',
            'description': 'Workflow notifications and reminders',
            'url': reverse('vfmBatchProcessing:notifications'),
            'icon': 'fa-bell',
            'type': 'Page',
            'keywords': 'notifications reminders alerts messages',
        },
    ]

    lowered = query.lower()
    if len(query) < 2:
        return JsonResponse({'results': static_items[:5] if query else []})

    if scope in {'all', 'pages'}:
        for item in static_items:
            haystack = f"{item['title']} {item['description']} {item['keywords']}".lower()
            if lowered in haystack:
                clean_item = {key: item[key] for key in ('title', 'description', 'url', 'icon', 'type')}
                results.append(clean_item)

    if scope == 'pages':
        return JsonResponse({'results': results[:10]})

    batch_matches = (
        Batch.objects
        .filter(approval_groups__members__user=request.user)
        .filter(
            Q(name__icontains=query) |
            Q(reference_number__icontains=query) |
            Q(status__icontains=query) |
            Q(created_by__first_name__icontains=query) |
            Q(created_by__last_name__icontains=query) |
            Q(created_by__username__icontains=query) |
            Q(original_filename__icontains=query)
        )
        .select_related('created_by')
        .distinct()
        .order_by('-updated_at')[:8]
    )
    for batch in batch_matches:
        creator = batch.created_by.get_full_name() or batch.created_by.username
        results.append({
            'title': batch.name or batch.reference_number,
            'description': f'{batch.reference_number} · {batch.get_status_display()} · {creator}',
            'url': reverse('vfmBatchProcessing:authoriser_batch_transaction_details', args=[batch.id]),
            'icon': 'fa-file-invoice-dollar',
            'type': 'Batch',
        })

    return JsonResponse({'results': results[:10]})


def _serialize_notification(notification):
    return {
        'id': str(notification.id),
        'title': notification.title,
        'message': notification.message,
        'url': notification.url or '#',
        'is_read': notification.is_read,
        'notification_type': notification.notification_type,
        'notification_type_label': notification.get_notification_type_display(),
        'created_at': notification.created_at.strftime('%d %b %Y, %H:%M'),
        'batch_reference': notification.batch.reference_number if notification.batch_id and notification.batch else '—',
    }


@login_required
def api_notifications_list(request):
    try:
        page = max(1, int(request.GET.get('page', 1)))
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = min(50, max(10, int(request.GET.get('per_page', 25))))
    except (TypeError, ValueError):
        per_page = 25

    qs = (
        BatchNotification.objects
        .filter(user=request.user)
        .select_related('batch')
        .order_by('-created_at')
    )
    paginator = Paginator(qs, per_page)
    try:
        page_obj = paginator.page(page)
    except EmptyPage:
        return JsonResponse({
            'success': True,
            'notifications': [],
            'pagination': {'page': page, 'has_next': False, 'total': paginator.count},
        })

    return JsonResponse({
        'success': True,
        'notifications': [_serialize_notification(item) for item in page_obj.object_list],
        'pagination': {
            'page': page_obj.number,
            'has_next': page_obj.has_next(),
            'total': paginator.count,
        },
    })


@login_required
def notification_center(request):
    base_template = (
        'vfmBatchProcessing/Authorisers/includes/base.html'
        if is_batch_approver(request.user)
        else 'vfmBatchProcessing/normalUser/includes/base.html'
    )
    return render(request, 'vfmBatchProcessing/notifications/table.html', {
        'unread_count': BatchNotification.objects.filter(user=request.user, is_read=False).count(),
        'notification_base_template': base_template,
        'notifications_page_size': 25,
    })


@login_required
@require_POST
def api_send_approval_reminder(request, batch_id):
    """Send approval reminder emails to pending approvers for a user-created batch."""
    batch = get_object_or_404(Batch, id=batch_id, created_by=request.user)
    if batch.status != Batch.Status.PENDING_APPROVAL:
        return JsonResponse({'success': False, 'error': 'Only pending approval batches can receive reminders.'}, status=400)

    reminder_anchor = batch.last_approval_reminder_sent_at or batch.submitted_at or batch.created_at
    next_reminder_at = reminder_anchor + timedelta(days=1)
    if timezone.now() < next_reminder_at:
        remaining = next_reminder_at - timezone.now()
        wait_hours = max(1, int((remaining.total_seconds() + 3599) // 3600))
        return JsonResponse({
            'success': False,
            'error': f'Reminder is not due yet. Please wait about {wait_hours} hour(s).',
            'next_reminder_at': next_reminder_at.isoformat(),
        }, status=429)

    from .notifications import notify_pending_approvers_reminder

    sent_count = notify_pending_approvers_reminder(batch, request=request)
    batch.last_approval_reminder_sent_at = timezone.now()
    batch.approval_reminder_count = (batch.approval_reminder_count or 0) + 1
    batch.save(update_fields=['last_approval_reminder_sent_at', 'approval_reminder_count', 'updated_at'])
    BatchAuditLog.log_action(
        batch=batch,
        action=BatchAuditLog.Action.UPDATE,
        performed_by=request.user,
        details={'approval_reminder_sent': True, 'recipient_count': sent_count},
    )
    from .notifications import create_batch_notification
    create_batch_notification(
        request.user,
        batch,
        notification_type=BatchNotification.NotificationType.REMINDER,
        title='Approval reminder sent',
        message=f'Reminder email sent to {sent_count} pending approver(s) for {batch.reference_number}.',
        force_authoriser=False,
    )
    return JsonResponse({
        'success': True,
        'message': f'Reminder sent to {sent_count} pending approver(s).',
        'sent_count': sent_count,
    })


@login_required
@require_approver
def dashboardAuthorisers(request):
    context = dict(get_dashboard_context_cached(request.user))
    authoriser_data = get_authoriser_batch_payload(
        request.user,
        {'auth_status': 'awaiting-me', 'per_page': 1, 'page': 1},
        include_completed_value=False,
        stats_only=True,
    )
    context['stats'] = {
        **context.get('stats', {}),
        'pending': authoriser_data['stats']['awaiting_me'],
        'approved': authoriser_data['stats']['approved'],
    }
    return render(request, 'vfmBatchProcessing/Authorisers/dashboard.html', context)


@login_required
@require_approver
def api_authoriser_dashboard_payload(request):
    """Return live authoriser dashboard data for websocket-triggered refreshes."""
    accept = request.headers.get('Accept', '')
    if 'text/html' in accept and 'application/json' not in accept:
        return redirect('vfmBatchProcessing:authoriser_dashboard')

    context = get_dashboard_context_cached(request.user)
    dashboard_payload = get_authoriser_batch_payload(
        request.user,
        {'auth_status': 'awaiting-me', 'per_page': 50, 'page': 1},
        include_completed_value=False,
    )
    stats = {
        **dashboard_payload['stats'],
        'completed_value_display': context.get('stats', {}).get('completed_value_display', 'MWK 0'),
    }
    return JsonResponse({
        'success': True,
        'stats': stats,
        'approval_queue': dashboard_payload['batches'],
        'chart_data': context.get('chart_data', {}),
        'status_distribution': context.get('status_distribution', []),
        'type_breakdown': context.get('type_breakdown', []),
        'duplicate_warnings': context.get('duplicate_warnings', []),
        'completed_reconciliation': context.get('completed_reconciliation', []),
        'processed_result_batch_refs': context.get('processed_result_batch_refs', []),
        'result_analytics': context.get('result_analytics', {}),
        'reconciliation_chart': context.get('reconciliation_chart', {}),
        'amount_risk_bands': context.get('amount_risk_bands', []),
        'server_time': timezone.now().isoformat(),
    }, encoder=DjangoJSONEncoder)

def is_batch_approver(user):
    """Check if user is a batch approver"""
    if not user.is_authenticated:
        return False
    return hasattr(user, 'approver_profile') and user.approver_profile.is_active


def can_view_batch_as_authoriser(user, batch):
    """Authoriser list/detail access must use the same broad approver rule."""
    if not is_batch_approver(user):
        return False
    return True


@login_required
@app_view(
    app_slug='batch-processing',
    app_name='Batch Processing',
    app_description='Batch operations and payment workflows',
    icon='fas fa-layer-group',
    url_name='vfmBatchProcessing:dashboard',
    color_from='from-purple-500',
    color_to='to-purple-600',
    order=1,
)
def dashboard(request):
    """Render the correct dashboard based on approver status."""
    if is_batch_approver(request.user):
        return dashboardAuthorisers(request)
    return render(request, 'vfmBatchProcessing/normalUser/dashboard.html', get_dashboard_context_cached(request.user))


@login_required
def api_dashboard_payload(request):
    """Return refreshed data for the current user's dashboard."""
    context = get_dashboard_context_cached(request.user)
    stats = context.get('stats', {})
    return JsonResponse({
        'success': True,
        'stats': {
            'total': stats.get('total_batches', 0),
            'pending': stats.get('pending', 0),
            'drafts': stats.get('drafts', 0),
            'approved': stats.get('approved', 0),
            'completed': stats.get('completed', 0),
            'failed': stats.get('failed', 0),
            'deleted': stats.get('deleted', 0),
            'completed_value_display': stats.get('completed_value_display', 'MWK 0'),
            'total_value_display': stats.get('total_value_display', 'MWK 0'),
        },
        'chart_data': context.get('chart_data', {}),
        'pending_batches': context.get('pending_batches', []),
        'type_breakdown': context.get('type_breakdown', []),
        'duplicate_warnings': context.get('duplicate_warnings', []),
        'completed_reconciliation': context.get('completed_reconciliation', []),
        'processed_result_batch_refs': context.get('processed_result_batch_refs', []),
        'result_analytics': context.get('result_analytics', {}),
        'reconciliation_chart': context.get('reconciliation_chart', {}),
        'amount_risk_bands': context.get('amount_risk_bands', []),
        'server_time': timezone.now().isoformat(),
    }, encoder=DjangoJSONEncoder)



def _authoriser_success_amount(batch):
    return getattr(batch, '_successful_t24_result_amount', batch_services.get_successful_t24_result_amount(batch))

def serialize_authoriser_batch(batch, user):
    """Serialize one batch for the authoriser transaction screen."""
    member = getattr(batch, '_current_user_approval_member', None)
    if member is None:
        prefetched_members = getattr(batch, '_current_user_approval_members', None)
        if prefetched_members is not None:
            member = prefetched_members[0] if prefetched_members else None
    if member is None:
        member = BatchApprovalMember.objects.filter(approval_group__batch=batch, user=user).first()

    if batch.status == Batch.Status.PENDING_APPROVAL:
        if member and not member.has_approved:
            my_action_status = 'awaiting-me'
        elif member and member.has_approved:
            my_action_status = 'approved'
        else:
            my_action_status = 'pending-other'
    elif batch.status == Batch.Status.DRAFT:
        my_action_status = 'draft'
    elif batch.status in [Batch.Status.APPROVED, Batch.Status.PROCESSING, Batch.Status.PROCESSED, Batch.Status.COMPLETED]:
        my_action_status = 'approved' if member and member.has_approved else 'pending-other'
    elif batch.status == Batch.Status.REJECTED:
        my_action_status = 'rejected' if member and not member.has_approved else ('approved' if member and member.has_approved else 'pending-other')
    elif batch.status == Batch.Status.FAILED:
        my_action_status = 'approved' if member and member.has_approved else 'pending-other'
    else:
        my_action_status = 'pending-other'

    approval_groups = getattr(batch, '_prefetched_objects_cache', {}).get('approval_groups')
    if approval_groups is None:
        approval_groups = batch.approval_groups.prefetch_related('members__user').order_by('group_order')
    else:
        approval_groups = sorted(approval_groups, key=lambda group: group.group_order)
    authorizers = []
    total_approvers = 0
    approved_count = 0
    grouped_approval_groups = []

    for group in approval_groups:
        group_members = []
        for member in group.members.all():
            total_approvers += 1
            if member.has_approved:
                approved_count += 1
            member_payload = {
                'name': member.user.get_full_name() or member.user.username,
                'initials': member.initials,
                'title': member.title,
                'has_approved': member.has_approved,
                'approved_at': member.approved_at.isoformat() if member.approved_at else None,
                'group_id': str(group.id),
            }
            authorizers.append(member_payload)
            group_members.append(member_payload)

        grouped_approval_groups.append({
            'id': str(group.id),
            'group_name': group.group_name,
            'required_approvals': group.required_approvals,
            'approvals_count': group.approvals_count,
            'members': group_members,
        })

    payment_type_label = batch.get_payment_type_display() if batch.payment_type else 'Other'
    updated_by = batch.updated_by or batch.created_by
    return {
        'id': str(batch.id),
        'batch_number': batch_services.get_batch_creation_number(batch),
        'ref': batch.reference_number,
        'reference_number': batch.reference_number,
        'name': batch.name,
        'creator': batch.created_by.get_full_name() or batch.created_by.username,
        'details_url': f'/vfmBatchProcessing/authoriser/transactions/batch/{batch.id}/details/',
        'amount': f"MWK {_authoriser_success_amount(batch):,.0f}",
        'batch_amount': f"MWK {batch.total_amount:,.0f}" if batch.total_amount else "MWK 0",
        'completed_amount': f"MWK {_authoriser_success_amount(batch):,.0f}",
        'completed_success_amount': f"MWK {_authoriser_success_amount(batch):,.0f}",
        'is_completed_batch': batch.status == Batch.Status.COMPLETED,
        'type': batch.payment_type or 'other',
        'typeLabel': payment_type_label,
        'date': batch.created_at.strftime('%b %d, %Y %I:%M %p'),
        'created_at': batch.created_at.isoformat(),
        'updated_by_name': updated_by.get_full_name() or updated_by.username,
        'myActionStatus': my_action_status,
        'batchStatus': batch.status,
        'batchStatusLabel': batch.get_status_display(),
        'authorizersCount': f"{approved_count}/{total_approvers}" if total_approvers > 0 else "0/0",
        'authorizers': authorizers,
        'approval_groups': grouped_approval_groups,
    }


def get_authoriser_batch_payload(user, params=None, *, include_completed_value=True, stats_only=False):
    """Build the authoriser batch list payload with server-side filtering/sorting/pagination."""
    params = params or {}
    current_member_prefetch = Prefetch(
        'members',
        queryset=BatchApprovalMember.objects.filter(user=user).select_related('user'),
        to_attr='_current_user_members',
    )
    qs = (
        Batch.objects.all()
        .select_related('created_by', 'updated_by')
        .prefetch_related(
            Prefetch(
                'approval_groups',
                queryset=BatchApprovalGroup.objects.order_by('group_order').prefetch_related('members__user', current_member_prefetch),
            )
        )
        .distinct()
    )

    stats_base_qs = qs

    search = (params.get('search') or '').strip()
    if search:
        search_terms = [term for term in search.split() if term]
        for term in search_terms:
            amount_query = Q()
            normalized_amount = term.replace(',', '').replace('MWK', '').replace('mwk', '').strip()
            try:
                amount_query = Q(total_amount=Decimal(normalized_amount))
            except Exception:
                amount_query = Q()
            qs = qs.filter(
                Q(name__icontains=term) |
                Q(reference_number__icontains=term) |
                Q(payment_type__icontains=term) |
                Q(status__icontains=term) |
                Q(created_at__icontains=term) |
                Q(created_by__first_name__icontains=term) |
                Q(created_by__last_name__icontains=term) |
                Q(created_by__username__icontains=term) |
                Q(created_by__email__icontains=term) |
                Q(approval_groups__members__user__first_name__icontains=term) |
                Q(approval_groups__members__user__last_name__icontains=term) |
                Q(approval_groups__members__user__username__icontains=term) |
                Q(approval_groups__members__user__email__icontains=term) |
                amount_query
            )

    payment_type = params.get('type') or 'all'
    if payment_type != 'all':
        qs = qs.filter(payment_type=payment_type)

    date_filter = params.get('date') or 'all'
    now = timezone.now()
    if date_filter == 'today':
        qs = qs.filter(created_at__date=now.date())
    elif date_filter == 'week':
        qs = qs.filter(created_at__gte=now - timedelta(days=7))
    elif date_filter == 'month':
        qs = qs.filter(created_at__gte=now - timedelta(days=30))

    auth_status = params.get('auth_status') or 'all'
    if auth_status == 'awaiting-me':
        qs = qs.filter(status=Batch.Status.PENDING_APPROVAL, approval_groups__members__user=user, approval_groups__members__has_approved=False)
    elif auth_status == 'approved':
        qs = qs.filter(approval_groups__members__user=user, approval_groups__members__has_approved=True)
    elif auth_status == 'pending-other':
        qs = qs.exclude(status=Batch.Status.DRAFT).exclude(status__in=[Batch.Status.REJECTED, Batch.Status.FAILED]).exclude(approval_groups__members__user=user, approval_groups__members__has_approved=False)
    elif auth_status == 'rejected':
        qs = qs.filter(status__in=[Batch.Status.REJECTED, Batch.Status.FAILED])
    elif auth_status == 'draft':
        qs = qs.filter(status=Batch.Status.DRAFT)

    qs = qs.distinct()

    if stats_only:
        dashboard_stats = stats_base_qs.aggregate(
            awaiting_me=Count(
                'id',
                filter=Q(
                    status=Batch.Status.PENDING_APPROVAL,
                    approval_groups__members__user=user,
                    approval_groups__members__has_approved=False,
                ),
                distinct=True,
            ),
            approved=Count(
                'id',
                filter=Q(
                    approval_groups__members__user=user,
                    approval_groups__members__has_approved=True,
                ),
                distinct=True,
            ),
        )
        return {
            'batches': [],
            'stats': {
                'awaiting_me': dashboard_stats['awaiting_me'] or 0,
                'approved': dashboard_stats['approved'] or 0,
            },
        }

    def hydrate_authoriser_batch_helpers(batches):
        completed_ids = [batch.id for batch in batches if batch.status == Batch.Status.COMPLETED]
        completed_amounts = {}
        if completed_ids:
            result_records = BatchT24ResultRecord.objects.filter(batch_id__in=completed_ids, success=True).only(
                'batch_id', 'credit_amount', 'amount_credited', 'loc_amt_credited', 'debit_amount',
                'source_transaction__amount',
            ).select_related('source_transaction')
            for record in result_records:
                completed_amounts.setdefault(record.batch_id, Decimal('0.00'))
                completed_amounts[record.batch_id] += (
                    batch_services._parse_t24_amount(record.credit_amount)
                    or batch_services._parse_t24_amount(record.amount_credited)
                    or batch_services._parse_t24_amount(record.loc_amt_credited)
                    or batch_services._parse_t24_amount(record.debit_amount)
                    or (record.source_transaction.amount if record.source_transaction_id else Decimal('0.00'))
                )
        for batch in batches:
            members = []
            for group in getattr(batch, '_prefetched_objects_cache', {}).get('approval_groups', []):
                members.extend(getattr(group, '_current_user_members', []))
            batch._current_user_approval_members = members
            batch._current_user_approval_member = members[0] if members else None
            batch._successful_t24_result_amount = completed_amounts.get(batch.id, batch.total_amount or Decimal('0.00'))
        return batches

    qs_for_list = qs
    qs = stats_base_qs.distinct()
    base_stats = qs.aggregate(
        total=Count('id', distinct=True),
        rejected=Count('id', filter=Q(status__in=[Batch.Status.REJECTED, Batch.Status.FAILED]), distinct=True),
        completed=Count('id', filter=Q(status=Batch.Status.COMPLETED), distinct=True),
        total_value=Sum('total_amount'),
    )
    awaiting_me = qs.filter(
        status=Batch.Status.PENDING_APPROVAL,
        approval_groups__members__user=user,
        approval_groups__members__has_approved=False,
    ).distinct().count()
    approved = qs.filter(
        approval_groups__members__user=user,
        approval_groups__members__has_approved=True,
    ).distinct().count()
    pending_other = qs.exclude(status=Batch.Status.DRAFT).exclude(
        status__in=[Batch.Status.REJECTED, Batch.Status.FAILED]
    ).exclude(
        approval_groups__members__user=user,
        approval_groups__members__has_approved=False,
    ).distinct().count()
    # Completed amount = sum of what T24 ACTUALLY processed successfully across
    # the WHOLE completed-batch set (ignoring the current page/filter scope), so
    # this stat is a true system-wide total. Batches marked completed but with
    # zero successful result records contribute 0 (nothing was actually paid).
    completed_batches_qs = stats_base_qs.filter(status=Batch.Status.COMPLETED)
    completed_result_records = BatchT24ResultRecord.objects.filter(
        success=True,
        batch__in=completed_batches_qs,
    )
    completed_value_total = Decimal('0.00')
    if include_completed_value:
        completed_value_cache_key = 'vfm_batch:authoriser_completed_result_value'
        completed_value_total = cache.get(completed_value_cache_key)
        if completed_value_total is None:
            completed_value_total = Decimal('0.00')
            for record in completed_result_records.only(
                'credit_amount', 'amount_credited', 'loc_amt_credited', 'debit_amount'
            ).iterator(chunk_size=2000):
                completed_value_total += (
                    batch_services._parse_t24_amount(record.credit_amount)
                    or batch_services._parse_t24_amount(record.amount_credited)
                    or batch_services._parse_t24_amount(record.loc_amt_credited)
                    or Decimal('0.00')
                )
            cache.set(completed_value_cache_key, completed_value_total, 30)
    stats = {
        'total': base_stats['total'] or 0,
        'awaiting_me': awaiting_me,
        'pending_other': pending_other,
        'approved': approved,
        'rejected': base_stats['rejected'] or 0,
        'completed': base_stats['completed'] or 0,
        'completed_value_display': f"MWK {completed_value_total:,.0f}" if completed_value_total else 'MWK 0',
        'total_value_display': f"MWK {(base_stats['total_value'] or Decimal('0.00')):,.0f}",
    }

    qs = qs_for_list
    sort = (params.get('sort') or 'created_at').strip().lower()
    direction = (params.get('direction') or 'desc').strip().lower()
    sort_map = {
        'batch': 'name',
        'name': 'name',
        'ref': 'reference_number',
        'reference_number': 'reference_number',
        'amount': 'total_amount',
        'total_amount': 'total_amount',
        'status': 'status',
        'created': 'created_at',
        'created_at': 'created_at',
        'submitted': 'submitted_at',
        'submitted_at': 'submitted_at',
    }
    order_field = sort_map.get(sort)
    if order_field is None:
        logger.warning('Ignoring invalid authoriser batch sort field: %r', sort)
        order_field = 'created_at'
    if direction not in {'asc', 'desc'}:
        logger.warning('Ignoring invalid authoriser batch sort direction: %r', direction)
        direction = 'desc'
    if direction == 'desc':
        order_field = f'-{order_field}'
    approval_priority = Case(
        When(status=Batch.Status.PENDING_APPROVAL, then=Value(0)),
        default=Value(1),
        output_field=IntegerField(),
    )
    qs = qs.order_by(approval_priority, order_field, '-created_at' if order_field != '-created_at' else '-id')

    try:
        page = max(1, int(params.get('page', 1)))
    except (TypeError, ValueError):
        page = 1
    try:
        per_page = min(100, max(1, int(params.get('per_page', 25))))
    except (TypeError, ValueError):
        per_page = 25

    paginator = Paginator(qs, per_page)
    if paginator.count:
        try:
            page_obj = paginator.page(page)
        except EmptyPage:
            page_obj = paginator.page(paginator.num_pages)
        page_batches = hydrate_authoriser_batch_helpers(list(
            batch_services.annotate_batch_creation_number(page_obj.object_list)
        ))
        current_page = page_obj.number
        has_next = page_obj.has_next()
        has_previous = page_obj.has_previous()
        page_count = paginator.num_pages
    else:
        page_batches = []
        current_page = 1
        has_next = False
        has_previous = False
        page_count = 0

    batch_data = [serialize_authoriser_batch(batch, user) for batch in page_batches]
    return {
        'batches': batch_data,
        'stats': stats,
        'has_batches': paginator.count > 0,
        'pagination': {
            'page': current_page,
            'per_page': per_page,
            'total': paginator.count,
            'pages': page_count,
            'has_next': has_next,
            'has_previous': has_previous,
        },
    }


@login_required
@require_approver
def authoriseBatchTransaction(request):
    """Display batches for the approver to review and approve"""
    payload = get_authoriser_batch_payload(request.user, {'page': 1, 'per_page': 25})
    context = {
        'batches_json': payload['batches'],
        'pagination': payload['pagination'],
        'stats': payload['stats'],
        'payment_type_choices': Batch.PaymentType.choices,
        'has_batches': payload['has_batches'],
    }
    return render(request, 'vfmBatchProcessing/Authorisers/transactions/authoriseBatchTransactions.html', context)


@login_required
@require_approver
def api_authoriser_batch_payload(request):
    """Return fresh authoriser batch rows/stats without reloading the full page."""
    try:
        return JsonResponse({'success': True, **get_authoriser_batch_payload(request.user, request.GET)})
    except Exception:
        logger.exception('Failed to build authoriser batch payload for user_id=%s params=%s', request.user.id, dict(request.GET))
        return JsonResponse({'success': False, 'error': 'We could not load batches right now. Please retry.'}, status=500)


@login_required
@require_approver
def api_authoriser_batch_item(request, batch_id):
    """Return one fresh authoriser batch row for partial WebSocket updates."""
    batch = get_object_or_404(
        Batch.objects.select_related('created_by', 'updated_by').prefetch_related('approval_groups__members__user'),
        id=batch_id,
    )
    return JsonResponse({'success': True, 'batch': serialize_authoriser_batch(batch, request.user)})

#========================================================================================================
# TRANSACTIONS
#========================================================================================================

@login_required
def batch_transactions(request):
    """Route user to appropriate batch transactions page based on approver status"""
    if is_batch_approver(request.user):
        return redirect('vfmBatchProcessing:authoriser_batch_transactions')

    payment_type_labels = dict(Batch.PaymentType.choices)
    payment_types = [
        (payment_type, payment_type_labels.get(payment_type, payment_type))
        for payment_type in (
            batch_services.get_batch_list_queryset(request.user, is_approver=False)
            .exclude(payment_type='')
            .values_list('payment_type', flat=True)
            .distinct()
            .order_by('payment_type')
        )
    ]
    return render(
        request,
        'vfmBatchProcessing/normalUser/transactions/batchTransactions.html',
        {'payment_types': payment_types},
    )


# ============================================================
# BATCH CREATION & DRAFT WORKFLOW (DATABASE-DRIVEN)
# ============================================================

def _fast_delete_batch(batch):
    """Delete the large child tables with single SQL statements, then the batch."""
    with transaction.atomic():
        BatchT24ResultRecord.objects.filter(batch=batch)._raw_delete(BatchT24ResultRecord.objects.db)
        BatchTransaction.objects.filter(batch=batch)._raw_delete(BatchTransaction.objects.db)
        batch.delete()


def _forbidden_for_approver(request):
    if is_batch_approver(request.user):
        return render(request, 'errors/403-error.html', status=403)
    return None


@method_decorator(login_required, name='dispatch')
class CreateNewBatchView(View):
    """Open the draft editor, reusing an empty shell instead of creating duplicate drafts."""

    def _create_batch(self, request):
        denied = _forbidden_for_approver(request)
        if denied:
            return None, denied
        return batch_services.get_or_create_reusable_draft_batch(request.user, request=request), None

    def post(self, request):
        batch, denied = self._create_batch(request)
        if denied:
            return JsonResponse({'success': False, 'error': 'Forbidden'}, status=403)
        return JsonResponse({
            'success': True,
            'batch_id': str(batch.id),
            'batch': batch_services.serialize_batch_list_item(batch, requesting_user=request.user),
        }, status=201)

    def get(self, request):
        batch, denied = self._create_batch(request)
        if denied:
            return denied
        redirect_url = reverse('vfmBatchProcessing:edit_batch_transaction', kwargs={'batch_id': batch.id})
        query_params = request.GET.copy()
        query_params['new_batch'] = '1'
        redirect_url = f'{redirect_url}?{query_params.urlencode()}'
        fragment = request.GET.get('fragment')
        if fragment:
            redirect_url = f'{redirect_url}#{fragment.lstrip("#")}'
        elif request.GET.get('intent') == 'csv':
            redirect_url = f'{redirect_url}#csv-upload'
        return redirect(redirect_url)


@method_decorator(login_required, name='dispatch')
class EditBatchFormView(View):
    """Display the batch edit form for an existing draft."""

    def get(self, request, batch_id):
        denied = _forbidden_for_approver(request)
        if denied:
            return denied
        try:
            batch = batch_services.get_editable_batch(batch_id, request.user)
        except Batch.DoesNotExist:
            batch = get_object_or_404(Batch, id=batch_id, created_by=request.user)
            if batch.status == Batch.Status.DRAFT:
                return redirect('vfmBatchProcessing:edit_batch_transaction', batch_id=batch.id)
            return redirect('vfmBatchProcessing:batch_transactions')

        # Reconcile the automatic group on every edit so older drafts and
        # roster changes always include every eligible approver.
        batch_services.attach_default_approvers(batch, request.user)

        reversal_tour_seen = FeatureTour.objects.filter(
            user=request.user,
            feature_key=REVERSAL_TOUR_FEATURE_KEY,
        ).exists()
        reversal_tour_dismissed = FeatureTour.objects.filter(
            user__isnull=True,
            feature_key=REVERSAL_TOUR_FEATURE_KEY,
        ).exists()
        is_reversal_batch = (batch.description or '').strip().lower().startswith('reversal of ')
        context = {
            'payment_types': Batch.PaymentType.choices,
            'batch': batch,
            'batch_id': str(batch.id),
            'is_edit_mode': True,
            'is_new_batch': request.GET.get('new_batch') == '1',
            'is_reversal_batch': is_reversal_batch,
            'reversal_tour_auto_start': (
                not reversal_tour_seen
                and not reversal_tour_dismissed
                and (request.GET.get('new_batch') == '1' or is_reversal_batch)
            ),
        }
        return render(
            request,
            'vfmBatchProcessing/normalUser/transactions/components/createBatchTransaction.html',
            context,
        )


@method_decorator(login_required, name='dispatch')
@method_decorator(require_POST, name='dispatch')
class RecordReversalTourSeenView(View):
    """Persist that the signed-in user completed the reversal feature tour."""

    def post(self, request):
        if request.POST.get('feature_key') != REVERSAL_TOUR_FEATURE_KEY:
            return JsonResponse(
                {'success': False, 'error': 'Unknown feature tour.'},
                status=400,
            )

        FeatureTour.objects.get_or_create(
            user=request.user,
            feature_key=REVERSAL_TOUR_FEATURE_KEY,
        )
        return JsonResponse({'success': True})


@method_decorator(login_required, name='dispatch')
class BatchDraftDetailView(View):
    """Return full draft payload for client hydration."""

    def get(self, request, batch_id):
        try:
            batch = batch_services.get_editable_batch(batch_id, request.user)
        except Batch.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Draft not found'}, status=404)
        return JsonResponse({
            'success': True,
            'data': batch_services.serialize_batch_draft(batch),
        })


@method_decorator(login_required, name='dispatch')
class BatchReversalSourceListView(View):
    """Find completed batches that have successful transactions to reverse."""

    def get(self, request):
        search = (request.GET.get('q') or '').strip()
        if len(search) > 100:
            return JsonResponse({'success': False, 'error': 'Search text is too long.'}, status=400)

        batches = (
            Batch.objects.filter(
                status__in=[Batch.Status.COMPLETED, Batch.Status.PROCESSED],
                t24_result_records__success=True,
                t24_result_records__source_transaction__isnull=False,
            )
            .annotate(
                successful_transaction_count=Count(
                    't24_result_records__source_transaction_id',
                    distinct=True,
                )
            )
            .filter(successful_transaction_count__gt=0)
            .distinct()
        )
        if search:
            batches = batches.filter(
                Q(name__icontains=search) | Q(reference_number__icontains=search)
            )

        results = [
            {
                'id': str(batch.id),
                'name': batch.name,
                'reference_number': batch.reference_number,
                'completed_at': (batch.processed_at or batch.updated_at).isoformat(),
                'transaction_count': batch.successful_transaction_count,
                'total_amount': str(batch.total_amount),
            }
            for batch in batches.order_by('-processed_at', '-updated_at')[:15]
        ]
        return JsonResponse({'success': True, 'results': results})


@method_decorator(login_required, name='dispatch')
class BatchReversalSourceDetailView(View):
    """Return successful source transactions for a batch selected for reversal."""

    def get(self, request, batch_id):
        batch = get_object_or_404(
            Batch.objects.filter(
                id=batch_id,
                status__in=[Batch.Status.COMPLETED, Batch.Status.PROCESSED],
                t24_result_records__success=True,
                t24_result_records__source_transaction__isnull=False,
            ).distinct()
        )
        result_records = (
            BatchT24ResultRecord.objects.filter(
                batch=batch,
                success=True,
                source_transaction__isnull=False,
            )
            .select_related('source_transaction')
            .order_by('source_transaction__row_number', 'row_number')
        )

        transactions = []
        seen_source_ids = set()
        for result_record in result_records:
            source = result_record.source_transaction
            if source.id in seen_source_ids:
                continue
            seen_source_ids.add(source.id)
            transactions.append({
                'row_number': len(transactions) + 1,
                'source_account': source.source_account,
                'credited_account': source.credited_account,
                'credited_account_name': source.beneficiary_name,
                'debit_account_name': result_record.dr_full_name,
                'amount': str(source.amount),
                'reference': source.reference,
                'is_valid': source.is_valid,
                'validation_errors': source.validation_errors,
            })

        return JsonResponse({
            'success': True,
            'batch': {
                'id': str(batch.id),
                'name': batch.name,
                'reference_number': batch.reference_number,
                'payment_type': batch.payment_type,
                'description': batch.description,
            },
            'transactions': transactions,
        })


@method_decorator(login_required, name='dispatch')
class BatchDraftNamePreviewView(View):
    """Preview the next generated batch/T24 filename for a user-entered base name."""

    def get(self, request, batch_id):
        try:
            batch = batch_services.get_editable_batch(batch_id, request.user)
        except Batch.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Draft not found'}, status=404)

        base_name = (request.GET.get('base_name') or request.GET.get('name') or '').strip()
        if not base_name:
            return JsonResponse({
                'success': True,
                'generated_name': 'BatchName_YYYYMMDD_0001',
                'placeholder': True,
            })

        try:
            return JsonResponse({
                'success': True,
                'generated_name': batch_services.generate_unique_batch_name(base_name, current_batch=batch),
                'placeholder': False,
            })
        except ValueError as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)


@method_decorator(login_required, name='dispatch')
class BatchDraftSaveView(View):
    """Save or auto-save draft metadata to the existing batch record."""

    def post(self, request, batch_id):
        try:
            batch = batch_services.get_editable_batch(batch_id, request.user)
        except Batch.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Draft not found'}, status=404)

        try:
            data = json.loads(request.body)
            data['autosave'] = data.get('autosave', True)
            if data['autosave'] and batch_services.is_empty_generated_draft(batch) and not batch_services.draft_payload_has_meaningful_content(data):
                return JsonResponse({
                    'success': True,
                    'message': 'No draft changes to save',
                    'updated_at': batch.updated_at.isoformat(),
                    'data': batch_services.serialize_batch_draft(batch),
                    'skipped': True,
                })
            batch = batch_services.save_batch_draft(batch, data, request.user, request=request)
            batch.refresh_from_db()
            return JsonResponse({
                'success': True,
                'message': 'Draft saved',
                'updated_at': batch.updated_at.isoformat(),
                'data': batch_services.serialize_batch_draft(batch),
            })
        except batch_services.DraftConflictError:
            batch.refresh_from_db()
            return JsonResponse({
                'success': False,
                'conflict': True,
                'error': 'This draft was changed in another browser tab. Your changes were not saved.',
                'data': batch_services.serialize_batch_draft(batch),
            }, status=409)
        except json.JSONDecodeError:
            return JsonResponse({'success': False, 'error': 'Invalid JSON payload'}, status=400)
        except ValueError as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=500)


@method_decorator(login_required, name='dispatch')
class BatchUploadCSVView(View):
    """Upload CSV/Excel and persist transactions directly on the batch."""

    def post(self, request, batch_id):
        try:
            batch = batch_services.get_editable_batch(batch_id, request.user)
        except Batch.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Draft not found'}, status=404)

        csv_file = request.FILES.get('csv_file')
        if not csv_file:
            return JsonResponse({'success': False, 'error': 'No file uploaded'}, status=400)

        try:
            payment_type = request.POST.get('payment_type')
            valid_payment_types = {value for value, _label in Batch.PaymentType.choices}
            if payment_type in valid_payment_types and payment_type != batch.payment_type:
                batch.payment_type = payment_type
                batch.save(update_fields=['payment_type', 'updated_at'])

            validate_batch_upload_file(csv_file)
            meta = batch_services.get_client_meta(request)
            BatchAuditLog.log_action(
                batch=batch,
                action=BatchAuditLog.Action.UPDATE,
                performed_by=request.user,
                ip_address=meta.get('ip_address'),
                user_agent=meta.get('user_agent'),
                details={'upload_validation': 'passed', 'filename': csv_file.name, 'size': csv_file.size},
            )
            result = batch_services.parse_and_store_csv(
                batch, csv_file.read(), csv_file.name, request.user, request=request
            )
            return JsonResponse({
                'success': True,
                **result,
            })
        except (ValueError, ValidationError) as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=500)


@method_decorator(login_required, name='dispatch')
class BatchRemoveCSVView(View):
    """Remove an uploaded Excel template and its imported transactions."""

    def post(self, request, batch_id):
        try:
            batch = batch_services.get_editable_batch(batch_id, request.user)
        except Batch.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Draft not found'}, status=404)

        try:
            result = batch_services.remove_csv_from_batch(batch)
            meta = batch_services.get_client_meta(request)
            BatchAuditLog.log_action(
                batch=batch,
                action=BatchAuditLog.Action.UPDATE,
                performed_by=request.user,
                ip_address=meta.get('ip_address'),
                user_agent=meta.get('user_agent'),
                details={'csv_removed': True, **result},
            )
            return JsonResponse({'success': True, **result})
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=500)


@method_decorator(login_required, name='dispatch')
class BatchUploadDocumentView(View):
    """Upload a supporting document and link it to the batch."""

    def post(self, request, batch_id):
        try:
            batch = batch_services.get_editable_batch(batch_id, request.user)
        except Batch.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Draft not found'}, status=404)

        uploaded_file = request.FILES.get('file')
        if not uploaded_file:
            return JsonResponse({'success': False, 'error': 'No file uploaded'}, status=400)

        label = (request.POST.get('label') or '').strip()
        if not label:
            label = uploaded_file.name.rsplit('.', 1)[0].replace('_', ' ').replace('-', ' ').strip()
        if not label:
            label = 'Supporting Document'
        label = label[:200]

        if '.' not in uploaded_file.name:
            return JsonResponse({'success': False, 'error': ALLOWED_SUPPORTING_DOCUMENT_TYPES_LABEL}, status=400)

        file_type = uploaded_file.name.rsplit('.', 1)[-1].lower()
        if file_type not in ALLOWED_SUPPORTING_DOCUMENT_EXTENSIONS:
            return JsonResponse({'success': False, 'error': ALLOWED_SUPPORTING_DOCUMENT_TYPES_LABEL}, status=400)

        try:
            validate_supporting_document(uploaded_file)
        except ValidationError as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)

        file_data = uploaded_file.read()

        doc = BatchSupportingDocument.objects.create(
            batch=batch,
            document_data=file_data,
            label=label,
            original_filename=uploaded_file.name,
            file_size=uploaded_file.size,
            file_type=file_type,
            uploaded_by=request.user,
        )
        meta = batch_services.get_client_meta(request)
        BatchAuditLog.log_action(
            batch=batch,
            action=BatchAuditLog.Action.UPLOAD_DOCUMENT,
            performed_by=request.user,
            ip_address=meta.get('ip_address'),
            user_agent=meta.get('user_agent'),
            details={'document_id': str(doc.id), 'filename': doc.original_filename},
        )
        return JsonResponse({
            'success': True,
            'doc_id': str(doc.id),
            'filename': doc.original_filename,
            'size': doc.file_size,
            'label': doc.label,
        })


@method_decorator(login_required, name='dispatch')
class BatchRemoveDocumentView(View):
    """Remove a supporting document from the batch."""

    def post(self, request, batch_id):
        try:
            batch = batch_services.get_editable_batch(batch_id, request.user)
        except Batch.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Draft not found'}, status=404)

        try:
            data = json.loads(request.body)
            doc_id = data.get('doc_id')
            doc = batch.supporting_documents.filter(id=doc_id).first()
            if not doc:
                return JsonResponse({'success': False, 'error': 'Document not found'}, status=404)
            doc.delete()
            meta = batch_services.get_client_meta(request)
            BatchAuditLog.log_action(
                batch=batch,
                action=BatchAuditLog.Action.DELETE_DOCUMENT,
                performed_by=request.user,
                ip_address=meta.get('ip_address'),
                user_agent=meta.get('user_agent'),
                details={'document_id': doc_id},
            )
            return JsonResponse({'success': True})
        except json.JSONDecodeError:
            return JsonResponse({'success': False, 'error': 'Invalid JSON payload'}, status=400)
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=500)


@method_decorator(login_required, name='dispatch')
@method_decorator(rate_limit(key='user', rate='20/h', methods=('POST',), namespace='batch_submit'), name='dispatch')
class BatchSubmitView(View):
    """Submit an existing draft batch for approval."""

    def post(self, request, batch_id):
        try:
            batch = batch_services.get_editable_batch(batch_id, request.user)
        except Batch.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Draft not found'}, status=404)

        try:
            data = json.loads(request.body) if request.body else {}
            if data:
                batch_services.save_batch_draft(batch, data, request.user, request=request)
                batch.refresh_from_db()
            batch = batch_services.submit_batch(batch, request.user, request=request)
            return JsonResponse({
                'success': True,
                'batch_id': str(batch.id),
                'reference_number': batch.reference_number,
                'status': batch.status,
            })
        except ValueError as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
        except json.JSONDecodeError:
            return JsonResponse({'success': False, 'error': 'Invalid JSON payload'}, status=400)
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=500)


@method_decorator(login_required, name='dispatch')
class BatchDeleteDraftView(View):
    """Delete an unapproved batch owned by the requesting user."""

    def post(self, request, batch_id):
        try:
            batch = batch_services.get_deletable_batch(batch_id, request.user)
        except Batch.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Draft not found'}, status=404)

        deleted_id = batch.id
        meta = batch_services.get_client_meta(request)
        BatchAuditLog.log_action(
            batch=batch,
            action=BatchAuditLog.Action.CANCEL,
            performed_by=request.user,
            ip_address=meta.get('ip_address'),
            user_agent=meta.get('user_agent'),
            details={
                'operation': 'delete_draft',
                'reference_number': batch.reference_number,
                'name': batch.name,
            },
            previous_state={
                'status': batch.status,
                'total_transactions': batch.total_transactions,
                'total_amount': str(batch.total_amount),
            },
            new_state={'deleted': True},
        )
        _fast_delete_batch(batch)
        broadcast_batch_update(deleted_id, 'Batch deleted')
        return JsonResponse({'success': True, 'message': 'Batch deleted'})


@method_decorator(login_required, name='dispatch')
class GetApproversListView(View):
    """Get list of users who are approvers for dropdown"""
    
    def get(self, request):
        from userManagement.modelsComponents.userRole import UserRole
        from django.utils import timezone
        from django.db.models import Q
        approvers = BatchApprover.objects.filter(is_active=True).select_related('user')
        approver_list = []
        for approver in approvers:
            active_role = (
                UserRole.objects
                .filter(user=approver.user, role__is_active=True)
                .filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
                .select_related('role')
                .order_by('-assigned_at')
                .first()
            )
            approver_list.append({
                'user_id': approver.user.id,
                'name': approver.user.get_full_name() or approver.user.username,
                'email': approver.user.email,
                'username': approver.user.username,
                'role': active_role.role.name if active_role else '',
                'is_reviewer': approver.is_reviewer,
            })
        return JsonResponse({'approvers': approver_list})


@method_decorator(login_required, name='dispatch')
class BatchListView(View):
    """List batches for the current user"""
    
    def get(self, request):
        batches = batch_services.get_batch_list_queryset(
            request.user,
            is_approver=is_batch_approver(request.user),
        ).order_by('-created_at')
        
        return render(request, 'vfmBatchProcessing/batch_list.html', {'batches': batches})


@method_decorator(login_required, name='dispatch')
class BatchDetailView(View):
    """View batch details"""
    
    def get(self, request, batch_id):
        batch = get_object_or_404(Batch, id=batch_id)
        
        if not is_batch_approver(request.user) and batch.created_by != request.user:
            return HttpResponseForbidden("You don't have permission to view this batch")
        
        transactions = batch.transactions.all()
        approval_groups = batch.approval_groups.all().prefetch_related('members__user')
        supporting_docs = batch.supporting_documents.all()
        audit_logs = batch.audit_logs.all()[:50]
        
        user_can_approve = batch.can_user_approve(request.user) if hasattr(batch, 'can_user_approve') else False
        user_has_approved = BatchApprovalMember.objects.filter(
            approval_group__batch=batch,
            user=request.user,
            has_approved=True
        ).exists()
        
        return render(request, 'vfmBatchProcessing/batch_detail.html', {
            'batch': batch,
            'transactions': transactions,
            'approval_groups': approval_groups,
            'supporting_docs': supporting_docs,
            'audit_logs': audit_logs,
            'user_can_approve': user_can_approve,
            'user_has_approved': user_has_approved
        })


#========================================================================================================
# FRONTEND ONLY DEV VIEWS & RE-ADDED LOGS TARGET
#========================================================================================================

def _get_safe_back_url(request, fallback_url):
    referer = request.META.get('HTTP_REFERER')
    if referer and url_has_allowed_host_and_scheme(
        referer,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return referer
    return fallback_url


def _render_batch_transaction_details(request, batch_id, template_name):
    batch = get_object_or_404(Batch, id=batch_id)
    fallback_url = reverse(
        'vfmBatchProcessing:authoriser_batch_transactions'
        if template_name.startswith('vfmBatchProcessing/Authorisers/')
        else 'vfmBatchProcessing:batch_transactions'
    )

    transactions = batch.transactions.order_by('row_number').all()
    approval_groups = batch.approval_groups.all().prefetch_related('members__user')
    supporting_docs = batch.supporting_documents.all()
    audit_logs = batch.audit_logs.order_by('-performed_at')[:20]
    t24_result_records = batch.t24_result_records.select_related('submission', 'source_transaction').order_by('row_number')

    user_can_approve = (
        batch.status == Batch.Status.PENDING_APPROVAL
        and BatchApprovalMember.objects.filter(
            approval_group__batch=batch,
            user=request.user,
            has_approved=False,
        ).exists()
    )

    return render(request, template_name, {
        'back_url': _get_safe_back_url(request, fallback_url),
        'batch': batch,
        'transactions': transactions,
        'approval_groups': approval_groups,
        'supporting_docs': supporting_docs,
        'audit_logs': audit_logs,
        't24_result_records': t24_result_records,
        'user_can_approve': user_can_approve,
    })


@login_required
def authoriser_batch_transaction_details(request, batch_id):
    return _render_batch_transaction_details(
        request,
        batch_id,
        'vfmBatchProcessing/Authorisers/transactions/components/authoriserbatchTransactionsDetails.html',
    )


@login_required
def batch_transaction_details(request, batch_id):
    return _render_batch_transaction_details(
        request,
        batch_id,
        'vfmBatchProcessing/normalUser/transactions/components/batchTransactionsDetails.html',
    )


RESULT_LOGS_PAGE_SIZE = 100
RESULT_LOGS_MAX_PAGE_SIZE = 250


def _paginate(qs, page_number, per_page=RESULT_LOGS_PAGE_SIZE):
    paginator = Paginator(qs, per_page)
    try:
        return paginator.page(page_number)
    except (EmptyPage, PageNotAnInteger):
        return paginator.page(1)


def _get_batch_result_logs_context(batch, request=None, fallback_url=None):
    # This context deliberately contains aggregates only.  Record pages are
    # requested by the browser on demand, so a batch with thousands of rows
    # does not generate three large tables (all/successful/failed) on load.
    base_qs = (
        batch.t24_result_records
        .only(
            'id', 'debit_amount', 'loc_amt_debited', 'success',
        )
    )

    # Cheap SQL-level aggregates — no Python list of all rows.
    totals = base_qs.aggregate(
        total=Count('id'),
        successful=Count('id', filter=Q(success=True)),
        failed=Count('id', filter=Q(success=False)),
    )
    result_total = totals['total'] or 0
    result_successful = totals['successful'] or 0
    result_failed = totals['failed'] or 0

    # Memory-safe sum: stream values, don't cache the queryset.
    total_amount = Decimal('0.00')
    for raw_debit, raw_loc in base_qs.values_list('debit_amount', 'loc_amt_debited').iterator(chunk_size=2000):
        raw_amount = raw_debit or raw_loc or ''
        try:
            total_amount += Decimal(str(raw_amount).replace('MWK', '').replace(',', '').strip() or '0')
        except Exception:
            pass

    context = {
        'batch': batch,
        # Kept as empty values for backwards-compatible template fallbacks.
        # The AJAX endpoint below is the single source of record pages.
        't24_result_records': (),
        't24_success_records': (),
        't24_failed_records': (),
        'result_total': result_total,
        'result_successful': result_successful,
        'result_failed': result_failed,
        'result_total_amount': total_amount,
        'result_page_size': RESULT_LOGS_PAGE_SIZE,
    }
    if request is not None and fallback_url:
        context['back_url'] = _get_safe_back_url(request, fallback_url)
    return context


@login_required
def authoriser_batch_transaction_details_logs(request, batch_id):
    batch = get_object_or_404(Batch, id=batch_id)
    if not is_batch_approver(request.user):
        return HttpResponseForbidden("You don't have permission to view this batch")

    return render(
        request,
        'vfmBatchProcessing/Authorisers/transactions/components/batchTransactionsDetailsLogs.html',
        _get_batch_result_logs_context(
            batch,
            request,
            reverse('vfmBatchProcessing:authoriser_batch_transaction_details', args=[batch.id]),
        ),
    )


@login_required
def batch_transaction_details_logs(request, batch_id):
    batch = get_object_or_404(Batch, id=batch_id)

    return render(
        request,
        'vfmBatchProcessing/normalUser/transactions/components/batchTransactionsDetailsLogs.html',
        _get_batch_result_logs_context(
            batch,
            request,
            reverse('vfmBatchProcessing:batch_transaction_details', args=[batch.id]),
        ),
    )

@login_required
@require_GET
def api_batch_result_records(request, batch_id):
    """Return one small result-log page, including optional raw-output pages."""
    batch = get_object_or_404(Batch, id=batch_id)

    try:
        per_page = min(
            RESULT_LOGS_MAX_PAGE_SIZE,
            max(25, int(request.GET.get('per_page', RESULT_LOGS_PAGE_SIZE))),
        )
    except (TypeError, ValueError):
        per_page = RESULT_LOGS_PAGE_SIZE

    try:
        requested_page = max(1, int(request.GET.get('page', 1)))
    except (TypeError, ValueError):
        requested_page = 1

    if request.GET.get('view') == 'raw':
        # Raw file text is intentionally loaded only after its tab is opened;
        # this prevents a very large result file from becoming thousands of DOM
        # nodes during the main page render.
        raw_content = (
            batch.t24_submissions.order_by('-created_at')
            .values_list('results_content', flat=True)
            .first()
            or ''
        )
        line_count = raw_content.count('\n') + (1 if raw_content else 0)
        page_count = max(1, (line_count + per_page - 1) // per_page)
        page = min(requested_page, page_count)
        start = (page - 1) * per_page
        lines = []
        for line_number, line in enumerate(io.StringIO(raw_content), start=1):
            if line_number <= start:
                continue
            if len(lines) >= per_page:
                break
            lines.append({'number': line_number, 'text': line.rstrip('\r\n')})
        return JsonResponse({'success': True, 'records': lines, 'pagination': {
            'page': page, 'pages': page_count, 'total': line_count,
            'start': start + 1 if lines else 0,
            'end': start + len(lines), 'has_previous': page > 1,
            'has_next': page < page_count, 'per_page': per_page,
        }})

    status = request.GET.get('status', 'all').lower()
    if status not in {'all', 'successful', 'failed'}:
        return JsonResponse({'success': False, 'error': 'Invalid status filter.'}, status=400)

    records_qs = batch.t24_result_records.only(
        'row_number', 'ft_id', 'cr_full_name', 'error_message',
        'credit_acct_no', 'credit_customer', 'debit_amount', 'amount_credited',
        'success', 'status', 'created_at',
    ).order_by('row_number')
    if status == 'successful':
        records_qs = records_qs.filter(success=True)
    elif status == 'failed':
        records_qs = records_qs.filter(success=False)

    search = (request.GET.get('search') or '').strip()[:120]
    if search:
        records_qs = records_qs.annotate(
            search_row_number=Cast('row_number', output_field=CharField()),
            search_created_at=Cast('created_at', output_field=CharField()),
        ).filter(
            Q(search_row_number__icontains=search)
            | Q(ft_id__icontains=search)
            | Q(cr_full_name__icontains=search)
            | Q(credit_customer__icontains=search)
            | Q(error_message__icontains=search)
            | Q(credit_acct_no__icontains=search)
            | Q(debit_acct_no__icontains=search)
            | Q(debit_amount__icontains=search)
            | Q(amount_credited__icontains=search)
            | Q(status__icontains=search)
            | Q(search_created_at__icontains=search)
        )

    result_page = _paginate(records_qs, requested_page, per_page)
    records = []
    for record in result_page.object_list:
        amount = f"MWK {record.debit_amount}" if record.debit_amount else (record.amount_credited or '—')
        records.append({
            'row': record.row_number,
            'ft': record.ft_id or '—',
            'beneficiary': record.cr_full_name or record.credit_customer or record.error_message or '—',
            'error': record.error_message or '',
            'account': record.credit_acct_no or '—',
            'amount': amount,
            'success': record.success,
            'status': 'Success' if record.success else 'Failed',
            'datetime': timezone.localtime(record.created_at).strftime('%d %b %Y %H:%M') if record.created_at else '',
        })

    return JsonResponse({'success': True, 'records': records, 'pagination': {
        'page': result_page.number,
        'pages': result_page.paginator.num_pages,
        'total': result_page.paginator.count,
        'start': result_page.start_index() if result_page.paginator.count else 0,
        'end': result_page.end_index() if result_page.paginator.count else 0,
        'has_previous': result_page.has_previous(),
        'has_next': result_page.has_next(),
        'per_page': per_page,
    }})


@login_required
def download_batch_logs(request, batch_id):
    """Download batch logs as CSV or raw text - FRONTEND DEVELOPMENT ONLY"""
    format_type = request.GET.get('format', 'csv')
    
    if format_type == 'csv':
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="batch_BT-0001_logs.csv"'
        writer = csv.writer(response)
        writer.writerow(['FT Reference', 'Status', 'Beneficiary', 'Account No', 'Amount (MWK)'])
        writer.writerow(['FT24123', 'SUCCESS', 'John Manda', '1000234123', '250000'])
        return response
    
    return HttpResponse("Raw file visualization placeholder", content_type='text/plain')


#========================================================================================================
# API ENDPOINTS - JSON RESPONSES
#========================================================================================================

@login_required
def api_approvers_list(request):
    """API endpoint: GET /api/approvers/"""
    try:
        approvers = BatchApprover.objects.filter(is_active=True).select_related('user').order_by('user__first_name')
        approver_data = [{
            'id': str(approver.id),
            'user_id': approver.user.id,
            'full_name': approver.user.get_full_name() or approver.user.username,
            'username': approver.user.username,
            'email': approver.user.email,
            'is_reviewer': approver.is_reviewer,
        } for approver in approvers]
        return JsonResponse({'success': True, 'data': approver_data})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)


def _format_export_datetime(value):
    return timezone.localtime(value).strftime('%Y-%m-%d %H:%M:%S') if value else ''


def _user_export_name(user):
    if not user:
        return ''
    full_name = user.get_full_name()
    return full_name or user.username or str(user.pk)


def _approval_export_summary(batch):
    group_parts = []
    approver_parts = []
    approved_count = 0
    required_count = 0
    total_members = 0
    for group in batch.approval_groups.all():
        members = list(group.members.all())
        group_approved = sum(1 for member in members if member.has_approved)
        approved_count += group_approved
        required_count += group.required_approvals or 0
        total_members += len(members)
        group_parts.append(
            f"{group.group_order}. {group.group_name}: {group_approved}/{group.required_approvals}"
        )
        for member in members:
            status = 'approved' if member.has_approved else 'pending'
            approver_parts.append(
                f"{group.group_name} - {_user_export_name(member.user)} ({status}; {_format_export_datetime(member.approved_at) or 'not approved'})"
            )
    return {
        'approval_groups': ' | '.join(group_parts),
        'approvers': ' | '.join(approver_parts),
        'approved_count': approved_count,
        'required_count': required_count,
        'total_members': total_members,
    }


def _batch_export_rows(queryset):
    yield [
        'Batch ID', 'Reference Number', 'Batch Name', 'Description', 'Payment Type', 'Payment Type Display',
        'Status', 'Status Display', 'Approval Workflow State', 'Processing Workflow State',
        'Total Amount', 'Total Transactions', 'Valid Transactions', 'Invalid Transactions',
        'Original Filename', 'File Size Bytes', 'File Hash', 'Original Upload Hash',
        'T24 CSV Filename', 'T24 Submitted At', 'T24 Last Error', 'T24 Last Error At',
        'T24 Retry Count', 'T24 Next Retry At', 'T24 Submission Queued At',
        'Approval Groups', 'Approvers', 'Approved Count', 'Required Approvals', 'Total Approval Members',
        'Created By', 'Created By Username', 'Created By Email',
        'Created At', 'Updated At', 'Submitted At', 'Processed At',
        'Last Approval Reminder Sent At', 'Approval Reminder Count',
    ]
    for batch in queryset.iterator(chunk_size=500):
        approval = _approval_export_summary(batch)
        created_by = batch.created_by
        yield [
            str(batch.id),
            batch.reference_number,
            batch.name,
            batch.description,
            batch.payment_type,
            batch.get_payment_type_display() if batch.payment_type else '',
            batch.status,
            batch.get_status_display(),
            batch.approval_workflow_state,
            batch.processing_workflow_state,
            batch.total_amount,
            batch.total_transactions,
            batch.valid_transactions,
            batch.invalid_transactions,
            batch.original_filename,
            batch.file_size,
            batch.file_hash,
            batch.original_upload_hash,
            batch.t24_csv_filename,
            _format_export_datetime(batch.t24_submitted_at),
            batch.t24_last_error,
            _format_export_datetime(batch.t24_last_error_at),
            batch.t24_retry_count,
            _format_export_datetime(batch.t24_next_retry_at),
            _format_export_datetime(batch.t24_submission_queued_at),
            approval['approval_groups'],
            approval['approvers'],
            approval['approved_count'],
            approval['required_count'],
            approval['total_members'],
            _user_export_name(created_by),
            created_by.username,
            created_by.email,
            _format_export_datetime(batch.created_at),
            _format_export_datetime(batch.updated_at),
            _format_export_datetime(batch.submitted_at),
            _format_export_datetime(batch.processed_at),
            _format_export_datetime(batch.last_approval_reminder_sent_at),
            batch.approval_reminder_count,
        ]


@login_required
def api_batch_export(request):
    """Export the current filtered batch list as CSV."""
    try:
        if request.GET.get('auth_status') is not None or request.GET.get('type') is not None:
            if not is_batch_approver(request.user):
                return JsonResponse({'success': False, 'error': 'Forbidden'}, status=403)
            qs = Batch.objects.all().select_related('created_by').prefetch_related(
                'approval_groups__members__user',
                't24_submissions',
            ).distinct()

            search = (request.GET.get('search') or '').strip()
            if search:
                qs = qs.filter(
                    Q(name__icontains=search) |
                    Q(reference_number__icontains=search) |
                    Q(created_by__first_name__icontains=search) |
                    Q(created_by__last_name__icontains=search) |
                    Q(created_by__username__icontains=search)
                )

            payment_type = request.GET.get('type') or 'all'
            if payment_type != 'all':
                qs = qs.filter(payment_type=payment_type)

            date_filter = request.GET.get('date') or 'all'
            now = timezone.now()
            if date_filter == 'today':
                qs = qs.filter(created_at__date=now.date())
            elif date_filter == 'week':
                qs = qs.filter(created_at__gte=now - timedelta(days=7))
            elif date_filter == 'month':
                qs = qs.filter(created_at__gte=now - timedelta(days=30))

            auth_status = request.GET.get('auth_status') or 'all'
            if auth_status == 'awaiting-me':
                qs = qs.filter(status=Batch.Status.PENDING_APPROVAL, approval_groups__members__user=request.user, approval_groups__members__has_approved=False)
            elif auth_status == 'approved':
                qs = qs.filter(approval_groups__members__user=request.user, approval_groups__members__has_approved=True)
            elif auth_status == 'pending-other':
                qs = qs.exclude(status=Batch.Status.DRAFT).exclude(status__in=[Batch.Status.REJECTED, Batch.Status.FAILED]).exclude(approval_groups__members__user=request.user, approval_groups__members__has_approved=False)
            elif auth_status == 'rejected':
                qs = qs.filter(status__in=[Batch.Status.REJECTED, Batch.Status.FAILED])
            elif auth_status == 'draft':
                qs = qs.filter(status=Batch.Status.DRAFT)

            sort = request.GET.get('sort') or 'created_at'
            direction = request.GET.get('direction') or request.GET.get('order') or 'desc'
            sort_map = {
                'batch': 'name',
                'name': 'name',
                'ref': 'reference_number',
                'reference_number': 'reference_number',
                'amount': 'total_amount',
                'total_amount': 'total_amount',
                'status': 'status',
                'created': 'created_at',
                'created_at': 'created_at',
                'submitted': 'submitted_at',
                'submitted_at': 'submitted_at',
            }
            order_field = sort_map.get(sort, 'created_at')
            if direction != 'asc':
                order_field = f'-{order_field}'
            qs = qs.distinct().order_by(order_field, '-created_at' if order_field != '-created_at' else '-id')
        else:
            qs = batch_services.get_batch_list_queryset(
                request.user,
                is_approver=is_batch_approver(request.user),
            )
            qs = batch_services.apply_batch_list_filters(qs, request.GET).select_related('created_by').prefetch_related(
                'approval_groups__members__user',
                't24_submissions',
            )
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = 'attachment; filename="vfm-batches-export.csv"'
        writer = csv.writer(response)
        rows = list(_batch_export_rows(qs))
        for row in rows:
            writer.writerow(row)
        first_batch = qs.first()
        if first_batch:
            meta = batch_services.get_client_meta(request)
            BatchAuditLog.log_action(
                batch=first_batch,
                action=BatchAuditLog.Action.DOWNLOAD_CSV,
                performed_by=request.user,
                ip_address=meta.get('ip_address'),
                user_agent=meta.get('user_agent'),
                details={
                    'export_type': 'batch_list',
                    'record_count': max(len(rows) - 1, 0),
                    'filters': request.GET.dict(),
                },
            )
        return response
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)


@login_required
@require_http_methods(['POST'])
def api_batch_bulk_delete_drafts(request):
    """Delete multiple unapproved batches owned by the current user."""
    try:
        payload = json.loads(request.body or '{}')
        batch_ids = payload.get('batch_ids') or []
        if not isinstance(batch_ids, list) or not batch_ids:
            return JsonResponse({'success': False, 'error': 'Select at least one unapproved batch.'}, status=400)
        if len(batch_ids) > 100:
            return JsonResponse({'success': False, 'error': 'You can delete up to 100 batches at a time.'}, status=400)

        qs = Batch.objects.filter(
            id__in=batch_ids,
            created_by=request.user,
            status__in=[Batch.Status.DRAFT, Batch.Status.PENDING_APPROVAL],
        )
        found_ids = {str(batch.id) for batch in qs.only('id')}
        requested_ids = {str(batch_id) for batch_id in batch_ids}
        skipped_ids = sorted(requested_ids - found_ids)
        deleted_ids = []
        meta = batch_services.get_client_meta(request)
        with transaction.atomic():
            for batch in qs:
                BatchAuditLog.log_action(
                    batch=batch,
                    action=BatchAuditLog.Action.CANCEL,
                    performed_by=request.user,
                    ip_address=meta.get('ip_address'),
                    user_agent=meta.get('user_agent'),
                    details={
                        'operation': 'bulk_delete_unapproved',
                        'reference_number': batch.reference_number,
                        'name': batch.name,
                    },
                    previous_state={
                        'status': batch.status,
                        'total_transactions': batch.total_transactions,
                        'total_amount': str(batch.total_amount),
                    },
                    new_state={'deleted': True},
                )
                deleted_ids.append(str(batch.id))
                _fast_delete_batch(batch)

        for deleted_id in deleted_ids:
            broadcast_batch_update(deleted_id, 'Batch deleted', change='deleted')
        return JsonResponse({
            'success': True,
            'deleted_ids': deleted_ids,
            'deleted_count': len(deleted_ids),
            'skipped_ids': skipped_ids,
            'message': f'{len(deleted_ids)} unapproved batch(es) deleted.',
        })
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Invalid JSON payload.'}, status=400)
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)

@login_required
def api_batch_audit_logs(request, batch_id):
    """Return recent audit events for the quick audit drawer."""
    is_approver = is_batch_approver(request.user)
    batch = get_object_or_404(batch_services.get_batch_list_queryset(request.user, is_approver=is_approver), id=batch_id)
    logs = batch.audit_logs.select_related('performed_by').order_by('-performed_at')[:25]
    return JsonResponse({
        'success': True,
        'batch': {
            'id': str(batch.id),
            'name': batch.name,
            'reference_number': batch.reference_number,
            'details_url': _get_batch_details_url(request.user, batch),
        },
        'logs': [
            {
                'id': str(log.id),
                'action': log.get_action_display(),
                'performed_by': log.performed_by.get_full_name() or log.performed_by.username,
                'performed_at': timezone.localtime(log.performed_at).strftime('%d %b %Y %H:%M'),
                'details': log.details or {},
            }
            for log in logs
        ],
    })

@login_required
@require_http_methods(['POST'])
def api_layout_preference(request):
    """Persist the user's Batch Processing layout preference in the server session."""
    try:
        payload = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Invalid JSON payload.'}, status=400)

    choice = normalize_layout_choice(payload.get('choice'))
    if not choice:
        return JsonResponse({'success': False, 'error': 'Invalid layout choice.'}, status=400)

    request.session[LAYOUT_SESSION_KEY] = choice
    request.session.modified = True
    return JsonResponse({'success': True, **resolve_batch_layout(request)})


@login_required
def api_batch_list(request):
    """API endpoint: GET /api/batches/ with search, filter, sort, and pagination."""
    try:
        is_approver = is_batch_approver(request.user)
        qs = batch_services.get_batch_list_queryset(request.user, is_approver=is_approver)
        qs = batch_services.apply_batch_list_filters(qs, request.GET)

        page = max(1, int(request.GET.get('page', 1)))
        per_page = min(100, max(1, int(request.GET.get('per_page', 25))))
        total = qs.count()
        pages = (total + per_page - 1) // per_page if total else 0
        if pages and page > pages:
            page = pages
        start = (page - 1) * per_page
        batches_page = batch_services.annotate_batch_creation_number(
            qs[start:start + per_page]
        )

        batch_data = [
            batch_services.serialize_batch_list_item(batch, requesting_user=request.user)
            for batch in batches_page
        ]

        return JsonResponse({
            'success': True,
            'data': batch_data,
            'pagination': {
                'page': page,
                'per_page': per_page,
                'total': total,
                'pages': pages,
                'has_next': page < pages,
                'has_previous': page > 1,
            },
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)


@login_required
def api_batch_item(request, batch_id):
    """Return one batch list item for partial WebSocket updates."""
    is_approver = is_batch_approver(request.user)
    batch = get_object_or_404(
        batch_services.annotate_batch_creation_number(
            batch_services.get_batch_list_queryset(request.user, is_approver=is_approver)
        ),
        id=batch_id,
    )
    return JsonResponse({'success': True, 'batch': batch_services.serialize_batch_list_item(batch, requesting_user=request.user)})


@login_required
def api_batch_stats(request):
    """API endpoint: GET /api/batches/stats/"""
    try:
        stats = batch_services.get_batch_stats(
            request.user,
            is_approver=is_batch_approver(request.user),
        )
        return JsonResponse({'success': True, 'stats': stats})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)


@login_required
@require_http_methods(['POST'])
@rate_limit(key='user', rate='20/h', methods=('POST',), namespace='api_batch_submit')
def api_batch_submit(request, batch_id):
    """API endpoint: POST /api/batches/{id}/submit/"""
    try:
        batch = batch_services.get_editable_batch(batch_id, request.user)
        data = json.loads(request.body) if request.body else {}
        if data:
            batch_services.save_batch_draft(batch, data, request.user, request=request)
            batch.refresh_from_db()
        batch_services.submit_batch(batch, request.user, request=request)
        return JsonResponse({'success': True, 'message': 'Batch submitted successfully'})
    except Batch.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'Batch not found'}, status=404)
    except ValueError as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)


@login_required
@rate_limit(key='user', rate='60/h', methods=('POST',), namespace='api_batch_approve')
def api_batch_approve(request, batch_id):
    """API endpoint: POST /api/batches/{id}/approve/"""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'POST method required'}, status=405)
    try:
        logger.info("api_batch_approve: User %s approving batch %s", request.user.id, batch_id)

        if not is_batch_approver(request.user):
            return JsonResponse({'success': False, 'error': 'You are not configured as an active batch approver.'}, status=403)

        # Validate OTP approval token
        token_key = f'approve_token_{batch_id}'
        stored_token = request.session.get(token_key)
        try:
            _body = json.loads(request.body or '{}')
        except Exception:
            _body = {}
        submitted_token = request.POST.get('approval_token') or _body.get('approval_token', '')
        if not stored_token or stored_token.get('token') != submitted_token:
            return JsonResponse({'success': False, 'error': 'OTP verification required before approving.'}, status=403)
        try:
            token_expires = timezone.datetime.fromisoformat(stored_token['expires_at'])
            if timezone.is_naive(token_expires):
                token_expires = timezone.make_aware(token_expires)
        except Exception:
            return JsonResponse({'success': False, 'error': 'Invalid approval token. Please verify OTP again.'}, status=403)
        if timezone.now() > token_expires:
            del request.session[token_key]
            return JsonResponse({'success': False, 'error': 'Approval token expired. Please verify OTP again.'}, status=403)
        # Consume the token
        del request.session[token_key]
        request.session.modified = True

        with transaction.atomic():
            batch = Batch.objects.select_for_update().get(id=batch_id)
            logger.info("api_batch_approve: Found batch %s, current status=%s", batch.id, batch.status)

            if batch.status != Batch.Status.PENDING_APPROVAL:
                already_approved = BatchApprovalMember.objects.filter(
                    approval_group__batch=batch, user=request.user, has_approved=True
                ).exists()
                if already_approved:
                    return JsonResponse({
                        'success': True,
                        'message': 'Your approval was already recorded.',
                        'alreadyApproved': True,
                        'batch_status': batch.status,
                        'batch_status_label': batch.get_status_display(),
                        'batch': serialize_authoriser_batch(batch, request.user),
                    })
                return JsonResponse(
                    {'success': False, 'error': f'Batch is not awaiting approval. Current status: {batch.get_status_display()}.'},
                    status=409,
                )

            if batch.created_by_id == request.user.id:
                return JsonResponse({'success': False, 'error': 'Creators cannot approve their own batch.'}, status=403)

            unapproved_members = list(
                BatchApprovalMember.objects.select_for_update()
                .select_related('approval_group__batch', 'user')
                .filter(approval_group__batch=batch, user=request.user, has_approved=False)
            )

            logger.info(
                "api_batch_approve: Found %s unapproved members for user %s",
                len(unapproved_members), request.user.id,
            )

            if not unapproved_members:
                logger.warning("api_batch_approve: No pending approval found for batch %s", batch_id)
                if BatchApprovalMember.objects.filter(
                    approval_group__batch=batch, user=request.user, has_approved=True
                ).exists():
                    return JsonResponse({
                        'success': True,
                        'message': 'Your approval was already recorded.',
                        'alreadyApproved': True,
                        'batch_status': batch.status,
                        'batch_status_label': batch.get_status_display(),
                        'batch': serialize_authoriser_batch(batch, request.user),
                    })
                return JsonResponse(
                    {'success': False, 'error': 'No pending approval found for this batch'},
                    status=403,
                )

            # Approve all pending members for this user inside the same transaction.
            for approval_member in unapproved_members:
                logger.info(
                    "api_batch_approve: Approving member %s in group %s",
                    approval_member.id, approval_member.approval_group.id,
                )
                approval_member.approve(request.user, request.POST.get('comments', ''), request=request)

        # Reload after the transaction commits so we see the final status.
        batch.refresh_from_db()
        logger.info("api_batch_approve: Batch refreshed, new status=%s", batch.status)

        from .notifications import create_batch_notification
        if batch.status != Batch.Status.APPROVED:
            approver_name = request.user.get_full_name() or request.user.username
            create_batch_notification(
                batch.created_by,
                batch,
                notification_type=BatchNotification.NotificationType.INFO,
                title=f'Approval recorded: {batch.reference_number}',
                message=f'{approver_name} has approved {batch.name}. Awaiting remaining approvals.',
                force_authoriser=False,
            )

        fully_approved = batch.status == Batch.Status.APPROVED
        if send_batch_approval_notifications is not None:
            try:
                send_batch_approval_notifications.delay(
                    str(batch.id),
                    str(request.user.id),
                    fully_approved,
                )
            except Exception:
                logger.exception('Approval notification task could not be queued for batch=%s', batch.id)
        else:
            logger.warning('Celery unavailable; approval notification delivery remains synchronous for batch=%s', batch.id)
            from .notifications import notify_batch_status_to_creator, notify_partial_approval_to_creator
            if fully_approved:
                notify_batch_status_to_creator(batch, 'approved', request=request)
            else:
                notify_partial_approval_to_creator(batch, request.user, request=request)

        broadcast_authoriser_batch_update(batch.id, 'Approval recorded')
        return JsonResponse({
            'success': True,
            'message': 'Your approval has been recorded. Any remaining processing will continue in the background.',
            'batch_status': batch.status,
            'batch_status_label': batch.get_status_display(),
            'batch': serialize_authoriser_batch(batch, request.user),
        })
    except Batch.DoesNotExist:
        logger.error("api_batch_approve: Batch %s not found", batch_id)
        return JsonResponse({'success': False, 'error': 'Batch not found'}, status=404)
    except ValueError as e:
        logger.warning("api_batch_approve: Approval failed for batch %s: %s", batch_id, str(e))
        message = str(e)
        if 'T24 submission failed' in message:
            message = (
                'We could not send this batch to the T24 server. No duplicate file was uploaded. '
                'Please ask Operations to verify the T24 batch folder, then try again.'
            )
        return JsonResponse({'success': False, 'error': message}, status=400)
    except Exception as e:
        logger.exception("api_batch_approve: Unexpected error for batch %s: %s", batch_id, str(e))
        return JsonResponse({
            'success': False,
            'error': 'Something went wrong while approving this batch. Please try again or contact Operations if the issue continues.'
        }, status=500)


@login_required
@require_http_methods(['POST'])
@rate_limit(key='user', rate='10/h', methods=('POST',), namespace='api_batch_otp_request')
def api_batch_request_otp(request, batch_id):
    """Send a 6-digit OTP to the approver's email before they approve a batch."""
    if not is_batch_approver(request.user):
        return JsonResponse({'success': False, 'error': 'Not authorised.'}, status=403)
    try:
        batch = Batch.objects.get(id=batch_id)
    except Batch.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'Batch not found.'}, status=404)
    if batch.status != Batch.Status.PENDING_APPROVAL:
        return JsonResponse({'success': False, 'error': 'Batch is not awaiting approval.'}, status=409)
    if batch.created_by_id == request.user.id:
        return JsonResponse({'success': False, 'error': 'Creators cannot approve their own batch.'}, status=403)

    otp = ''.join(random.choices(string.digits, k=6))
    otp_expiry_minutes = 5
    email = (request.user.email or '').strip()
    if not email:
        logger.warning('Approval OTP request rejected for batch=%s user=%s: no email address configured', batch_id, request.user.pk)
        return JsonResponse({'success': False, 'error': 'No email address is configured for your account. Please contact support.'}, status=400)

    expires_at = timezone.now() + timedelta(minutes=otp_expiry_minutes)
    request.session[f'approve_otp_{batch_id}'] = {
        'code': otp,
        'expires_at': expires_at.isoformat(),
        'used': False,
    }
    request.session.modified = True

    approver_name = request.user.get_full_name() or request.user.username
    if send_batch_approval_otp is not None:
        try:
            send_batch_approval_otp.delay(
                str(batch_id),
                email,
                approver_name,
                otp,
                otp_expiry_minutes,
            )
            logger.info('Approval OTP queued for batch=%s user=%s expiry=%s', batch_id, request.user.pk, expires_at.isoformat())
        except Exception:
            logger.exception('Approval OTP task could not be queued for batch=%s user=%s', batch_id, request.user.pk)
            del request.session[f'approve_otp_{batch_id}']
            request.session.modified = True
            try:
                sent_count = notify_batch_approval_otp(
                    email, batch, approver_name, otp, expiry_minutes=otp_expiry_minutes
                )
            except Exception:
                logger.exception('Approval OTP fallback delivery failed for batch=%s user=%s', batch_id, request.user.pk)
                sent_count = 0
            if sent_count <= 0:
                return JsonResponse({'success': False, 'error': 'Could not send the approval OTP email. Please try again.'}, status=400)
            request.session[f'approve_otp_{batch_id}'] = {
                'code': otp,
                'expires_at': expires_at.isoformat(),
                'used': False,
            }
            request.session.modified = True
    else:
        logger.warning('Celery unavailable for OTP batch=%s; sending approval OTP synchronously.', batch_id)
        try:
            sent_count = notify_batch_approval_otp(
                email, batch, approver_name, otp, expiry_minutes=otp_expiry_minutes
            )
        except Exception:
            logger.exception('Approval OTP delivery failed for batch=%s user=%s', batch_id, request.user.pk)
            sent_count = 0
        if sent_count <= 0:
            del request.session[f'approve_otp_{batch_id}']
            request.session.modified = True
            return JsonResponse({'success': False, 'error': 'Could not send the approval OTP email. Please try again.'}, status=400)

    local, _, domain = email.partition('@')
    masked_email = f'{local[:2]}***@{domain}'

    return JsonResponse({'success': True, 'masked_email': masked_email})


@login_required
@require_http_methods(['POST'])
@rate_limit(key='user', rate='20/h', methods=('POST',), namespace='api_batch_otp_verify')
def api_batch_verify_otp(request, batch_id):
    """Verify the OTP and return a one-time approval token stored in session."""
    if not is_batch_approver(request.user):
        return JsonResponse({'success': False, 'error': 'Not authorised.'}, status=403)
    try:
        data = json.loads(request.body or '{}')
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Invalid request.'}, status=400)

    entered = (data.get('otp') or '').strip()
    session_key = f'approve_otp_{batch_id}'
    stored = request.session.get(session_key)

    if not stored or stored.get('used'):
        return JsonResponse({'success': False, 'error': 'OTP has already been used or does not exist. Please request a new one.'}, status=400)

    try:
        expires_at = timezone.datetime.fromisoformat(stored['expires_at'])
        if timezone.is_naive(expires_at):
            expires_at = timezone.make_aware(expires_at)
    except Exception:
        return JsonResponse({'success': False, 'error': 'Invalid OTP session. Please request a new one.'}, status=400)

    if timezone.now() > expires_at:
        del request.session[session_key]
        return JsonResponse({'success': False, 'error': 'OTP has expired. Please request a new one.'}, status=400)

    if entered != stored['code']:
        return JsonResponse({'success': False, 'error': 'Incorrect OTP. Please try again.'}, status=400)

    # Mark used and store a short-lived approval token
    stored['used'] = True
    request.session[session_key] = stored
    approval_token = ''.join(random.choices(string.ascii_letters + string.digits, k=32))
    request.session[f'approve_token_{batch_id}'] = {
        'token': approval_token,
        'expires_at': (timezone.now() + timedelta(minutes=3)).isoformat(),
    }
    request.session.modified = True
    return JsonResponse({'success': True, 'approval_token': approval_token})
@login_required
@rate_limit(key='user', rate='60/h', methods=('POST',), namespace='api_batch_reject')
def api_batch_reject(request, batch_id):
    """API endpoint: POST /api/batches/{id}/reject/"""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'POST method required'}, status=405)
    if not is_batch_approver(request.user):
        return JsonResponse({'success': False, 'error': 'You are not configured as an active batch approver.'}, status=403)
    try:
        data = json.loads(request.body or '{}')
        reason = (data.get('reason') or data.get('comments') or '').strip()
        rejection_type = (data.get('rejection_type') or '').strip().lower()

        if not reason:
            return JsonResponse({'success': False, 'error': 'A rejection reason is required.'}, status=400)
        if rejection_type not in Batch.RejectionType.values:
            return JsonResponse({
                'success': False,
                'error': "rejection_type must be either 'correction' or 'final'.",
            }, status=400)

        with transaction.atomic():
            batch = Batch.objects.select_for_update().get(id=batch_id)

            if batch.status != Batch.Status.PENDING_APPROVAL:
                return JsonResponse(
                    {'success': False, 'error': f'Batch is not awaiting approval. Current status: {batch.get_status_display()}.'},
                    status=409,
                )

            unapproved_members = BatchApprovalMember.objects.filter(
                approval_group__batch=batch,
                user=request.user,
                has_approved=False,
            )
            if not unapproved_members.exists():
                return JsonResponse(
                    {'success': False, 'error': 'No pending approval found for this batch'},
                    status=403,
                )

            previous_status = batch.status
            batch.reject(request.user, reason=reason, rejection_type=rejection_type)

            meta = batch_services.get_client_meta(request)
            BatchAuditLog.log_action(
                batch=batch,
                action=BatchAuditLog.Action.REJECT,
                performed_by=request.user,
                ip_address=meta.get('ip_address'),
                user_agent=meta.get('user_agent'),
                details={
                    'reason': reason,
                    'rejection_type': rejection_type,
                    'rejection_type_label': dict(Batch.RejectionType.choices).get(rejection_type, rejection_type),
                },
                previous_state={'status': previous_status},
                new_state={'status': batch.status, 'rejection_type': rejection_type},
            )

        from .notifications import notify_batch_status_to_creator
        notify_batch_status_to_creator(
            batch,
            'rejected',
            request=request,
            rejection_reason=reason,
            rejection_type=rejection_type,
        )
        broadcast_authoriser_batch_update(batch.id, 'Batch rejected')
        return JsonResponse({
            'success': True,
            'message': (
                'Batch returned to the creator for correction.'
                if rejection_type == Batch.RejectionType.CORRECTION
                else 'Batch has been permanently rejected.'
            ),
            'batch_status': batch.status,
            'batch_status_label': batch.get_status_display(),
            'rejection_type': rejection_type,
        })
    except Batch.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'Batch not found'}, status=404)
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Invalid JSON payload'}, status=400)
    except Exception as e:
        logger.exception('Rejection error for batch %s: %s', batch_id, str(e))
        return JsonResponse({'success': False, 'error': str(e)}, status=500)
