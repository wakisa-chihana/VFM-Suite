import csv
import json
from decimal import Decimal
from functools import wraps

from django.shortcuts import render, get_object_or_404, redirect
from django.http import HttpResponse, JsonResponse, HttpResponseForbidden
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.views import View
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_http_methods

from userManagement.decorators import app_view
from .models import (
    Batch, BatchApprovalMember,
    BatchSupportingDocument, BatchAuditLog, BatchApprover,
)
from . import batch_services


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


def get_dashboard_context():
    return {
        'levy_notice': True,
        'stats': {
            'transactions': 17,
            'invoices': 0,
            'payment_links': 0,
            'products': 0,
        },
        'demo_transactions': [],
        'business_name': 'My-investment',
    }


@login_required
@require_approver
def dashboardAuthorisers(request):
    return render(request, 'vfmBatchProcessing/Authorisers/dashboard.html', get_dashboard_context())

def is_batch_approver(user):
    """Check if user is a batch approver"""
    if not user.is_authenticated:
        return False
    return hasattr(user, 'approver_profile') and user.approver_profile.is_active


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
        return render(request, 'vfmBatchProcessing/Authorisers/dashboard.html', get_dashboard_context())
    return render(request, 'vfmBatchProcessing/normalUser/dashboard.html', get_dashboard_context())


@login_required
@require_approver
def authoriseBatchTransaction(request):
    return render(request, 'vfmBatchProcessing/Authorisers/transactions/authoriseBatchTransactions.html')

#========================================================================================================
# TRANSACTIONS
#========================================================================================================

@login_required
def batch_transactions(request):
    """Route user to appropriate batch transactions page based on approver status"""
    if is_batch_approver(request.user):
        return render(request, 'vfmBatchProcessing/Authorisers/transactions/batchTransactions.html')
    else:
        return render(request, 'vfmBatchProcessing/normalUser/transactions/batchTransactions.html')


# ============================================================
# BATCH CREATION & DRAFT WORKFLOW (DATABASE-DRIVEN)
# ============================================================

def _forbidden_for_approver(request):
    if is_batch_approver(request.user):
        return render(request, 'errors/403-error.html', status=403)
    return None


@method_decorator(login_required, name='dispatch')
class CreateNewBatchView(View):
    """Create a draft batch in the database and redirect to the edit page."""

    def get(self, request):
        denied = _forbidden_for_approver(request)
        if denied:
            return denied
        batch = batch_services.create_draft_batch(request.user, request=request)
        return redirect('vfmBatchProcessing:edit_batch_transaction', batch_id=batch.id)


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

        context = {
            'payment_types': Batch.PaymentType.choices,
            'batch': batch,
            'batch_id': str(batch.id),
            'is_edit_mode': True,
        }
        return render(
            request,
            'vfmBatchProcessing/normalUser/transactions/components/createBatchTransaction.html',
            context,
        )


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
            batch = batch_services.save_batch_draft(batch, data, request.user, request=request)
            batch.refresh_from_db()
            return JsonResponse({
                'success': True,
                'message': 'Draft saved',
                'updated_at': batch.updated_at.isoformat(),
                'data': batch_services.serialize_batch_draft(batch),
            })
        except json.JSONDecodeError:
            return JsonResponse({'success': False, 'error': 'Invalid JSON payload'}, status=400)
        except Exception as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=500)


@method_decorator(login_required, name='dispatch')
class BatchUploadCSVView(View):
    """Upload CSV and persist transactions directly on the batch."""

    def post(self, request, batch_id):
        try:
            batch = batch_services.get_editable_batch(batch_id, request.user)
        except Batch.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Draft not found'}, status=404)

        csv_file = request.FILES.get('csv_file')
        if not csv_file:
            return JsonResponse({'success': False, 'error': 'No file uploaded'}, status=400)

        try:
            result = batch_services.parse_and_store_csv(
                batch, csv_file.read(), csv_file.name, request.user, request=request
            )
            return JsonResponse({'success': True, **result})
        except ValueError as e:
            return JsonResponse({'success': False, 'error': str(e)}, status=400)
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

        label = request.POST.get('label', '') or uploaded_file.name.rsplit('.', 1)[0].replace('_', ' ')

        doc = BatchSupportingDocument.objects.create(
            batch=batch,
            document_data=uploaded_file.read(),
            label=label,
            original_filename=uploaded_file.name,
            file_size=uploaded_file.size,
            file_type=uploaded_file.name.rsplit('.', 1)[-1].lower(),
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
    """Delete a draft batch and all related records."""

    def post(self, request, batch_id):
        try:
            batch = batch_services.get_editable_batch(batch_id, request.user)
        except Batch.DoesNotExist:
            return JsonResponse({'success': False, 'error': 'Draft not found'}, status=404)

        batch.delete()
        return JsonResponse({'success': True, 'message': 'Draft deleted'})


@method_decorator(login_required, name='dispatch')
class GetApproversListView(View):
    """Get list of users who are approvers for dropdown"""
    
    def get(self, request):
        approvers = BatchApprover.objects.filter(is_active=True).select_related('user')
        approver_list = []
        for approver in approvers:
            approver_list.append({
                'user_id': approver.user.id,
                'name': approver.user.get_full_name() or approver.user.username,
                'email': approver.user.email,
                'username': approver.user.username
            })
        return JsonResponse({'approvers': approver_list})


@method_decorator(login_required, name='dispatch')
class BatchListView(View):
    """List batches for the current user"""
    
    def get(self, request):
        if is_batch_approver(request.user):
            batches = Batch.objects.filter(
                approval_groups__members__user=request.user
            ).distinct().order_by('-created_at')
        else:
            batches = Batch.objects.filter(created_by=request.user).order_by('-created_at')
        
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

@login_required
def batch_transaction_details(request, batch_id):
    batch = get_object_or_404(Batch, id=batch_id)
    if not is_batch_approver(request.user) and batch.created_by != request.user:
        return HttpResponseForbidden("You don't have permission to view this batch")
    if is_batch_approver(request.user):
        is_member = BatchApprovalMember.objects.filter(
            approval_group__batch=batch,
            user=request.user,
        ).exists()
        if not is_member and batch.created_by != request.user:
            return HttpResponseForbidden("You don't have permission to view this batch")

    transactions = batch.transactions.order_by('row_number').all()
    approval_groups = batch.approval_groups.all().prefetch_related('members__user')
    supporting_docs = batch.supporting_documents.all()
    audit_logs = batch.audit_logs.order_by('-performed_at')[:20]

    return render(request, 'vfmBatchProcessing/normalUser/transactions/components/batchTransactionsDetails.html', {
        'batch': batch,
        'transactions': transactions,
        'approval_groups': approval_groups,
        'supporting_docs': supporting_docs,
        'audit_logs': audit_logs,
    })


@login_required
def batch_transaction_details_logs(request, batch_id):
    batch = get_object_or_404(Batch, id=batch_id)
    if not is_batch_approver(request.user) and batch.created_by != request.user:
        return HttpResponseForbidden("You don't have permission to view this batch")
    if is_batch_approver(request.user):
        is_member = BatchApprovalMember.objects.filter(
            approval_group__batch=batch,
            user=request.user,
        ).exists()
        if not is_member and batch.created_by != request.user:
            return HttpResponseForbidden("You don't have permission to view this batch")

    return render(request, 'vfmBatchProcessing/normalUser/transactions/components/batchTransactionsDetailsLogs.html', {
        'batch': batch,
    })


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
        } for approver in approvers]
        return JsonResponse({'success': True, 'data': approver_data})
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)


@login_required
def api_batch_list(request):
    """API endpoint: GET /api/batches/ with search, filter, sort, and pagination."""
    try:
        is_approver = is_batch_approver(request.user)
        qs = batch_services.get_batch_list_queryset(request.user, is_approver=is_approver)
        qs = batch_services.apply_batch_list_filters(qs, request.GET)

        page = max(1, int(request.GET.get('page', 1)))
        per_page = min(100, max(1, int(request.GET.get('per_page', 20))))
        total = qs.count()
        start = (page - 1) * per_page
        batches_page = qs[start:start + per_page]

        batch_data = [
            batch_services.serialize_batch_list_item(batch)
            for batch in batches_page
        ]

        return JsonResponse({
            'success': True,
            'data': batch_data,
            'pagination': {
                'page': page,
                'per_page': per_page,
                'total': total,
                'pages': (total + per_page - 1) // per_page if total else 0,
            },
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=400)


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
def api_batch_approve(request, batch_id):
    """API endpoint: POST /api/batches/{id}/approve/"""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'POST method required'}, status=405)
    try:
        batch = Batch.objects.get(id=batch_id)
        approval_member = BatchApprovalMember.objects.get(approval_group__batch=batch, user=request.user, has_approved=False)
        approval_member.approve(request.user, request.POST.get('comments', ''))
        return JsonResponse({'success': True, 'message': 'Batch approved successfully'})
    except BatchApprovalMember.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'No pending approval found'}, status=442)