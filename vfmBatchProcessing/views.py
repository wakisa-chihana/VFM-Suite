import csv
import base64
import json
import mimetypes
from decimal import Decimal
from functools import wraps

from django.shortcuts import render, get_object_or_404, redirect
from django.http import HttpResponse, JsonResponse, HttpResponseForbidden
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.views import View
from django.utils.decorators import method_decorator
from django.views.decorators.http import require_http_methods
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.core.serializers.json import DjangoJSONEncoder

from userManagement.decorators import app_view
from .models import (
    Batch, BatchApprovalMember, BatchApprovalGroup,
    BatchSupportingDocument, BatchAuditLog, BatchApprover,
)
from . import batch_services


def _user_can_view_batch_document(user, document):
    batch = document.batch
    if batch.created_by_id == user.id:
        return True
    return BatchApprovalMember.objects.filter(
        approval_group__batch=batch,
        user=user,
    ).exists()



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
    if not _user_can_view_batch_document(request.user, document):
        return HttpResponseForbidden("You don't have permission to view this document")
    return _document_inline_response(document, as_attachment=True)


@login_required
@xframe_options_sameorigin
def batch_document_thumbnail(request, doc_id):
    document = get_object_or_404(BatchSupportingDocument.objects.select_related('batch'), id=doc_id)
    if not _user_can_view_batch_document(request.user, document):
        return HttpResponseForbidden("You don't have permission to view this document")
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
    if not _user_can_view_batch_document(request.user, document):
        return HttpResponseForbidden("You don't have permission to view this document")
    if not document.document_data:
        return HttpResponse('Document content not found', status=404)

    ext = (document.file_type or '').lower().lstrip('.')
    if ext == 'pdf' or document.original_filename.lower().endswith('.pdf'):
        try:
            import fitz
            pdf = fitz.open(stream=bytes(document.document_data), filetype='pdf')
            pages = []
            for page in pdf[:20]:
                pix = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
                encoded = base64.b64encode(pix.tobytes('png')).decode('ascii')
                pages.append(f'<img class="pdf-page" src="data:image/png;base64,{encoded}" alt="PDF page">')
            html = f'''<!doctype html><html><head><meta charset="utf-8"><style>
                html,body{{margin:0;background:#f1f3f4;font-family:Arial,sans-serif;}}
                .pdf-pages{{padding:18px;display:flex;flex-direction:column;align-items:center;gap:16px;}}
                .pdf-page{{max-width:100%;width:min(980px,100%);height:auto;background:white;box-shadow:0 10px 30px rgba(0,0,0,.18);border-radius:2px;}}
                .note{{font-size:12px;color:#5f6368;margin:0 0 4px;}}
            </style></head><body><main class="pdf-pages">{''.join(pages)}{('<p class="note">Preview limited to first 20 pages.</p>' if len(pdf) > 20 else '')}</main></body></html>'''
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


def serialize_authoriser_batch(batch, user):
    """Serialize one batch for the authoriser transaction screen."""
    if batch.status == Batch.Status.PENDING_APPROVAL:
        member = BatchApprovalMember.objects.filter(approval_group__batch=batch, user=user).first()
        if member and not member.has_approved:
            my_action_status = 'awaiting-me'
        elif member and member.has_approved:
            my_action_status = 'approved'
        else:
            my_action_status = 'pending-other'
    elif batch.status == Batch.Status.DRAFT:
        my_action_status = 'draft'
    elif batch.status == Batch.Status.APPROVED or batch.status == Batch.Status.PROCESSED:
        member = BatchApprovalMember.objects.filter(approval_group__batch=batch, user=user).first()
        my_action_status = 'approved' if member and member.has_approved else 'pending-other'
    elif batch.status == Batch.Status.REJECTED:
        my_action_status = 'rejected'
    else:
        my_action_status = 'pending-other'

    approval_groups = batch.approval_groups.prefetch_related('members__user').order_by('group_order')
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
    return {
        'id': str(batch.id),
        'ref': batch.reference_number,
        'reference_number': batch.reference_number,
        'name': batch.name,
        'creator': batch.created_by.get_full_name() or batch.created_by.username,
        'amount': f"MWK {batch.total_amount:,.0f}" if batch.total_amount else "MWK 0",
        'type': batch.payment_type or 'other',
        'typeLabel': payment_type_label,
        'date': batch.created_at.strftime('%b %d, %Y'),
        'created_at': batch.created_at.isoformat(),
        'myActionStatus': my_action_status,
        'batchStatus': batch.status,
        'batchStatusLabel': batch.get_status_display(),
        'authorizersCount': f"{approved_count}/{total_approvers}" if total_approvers > 0 else "0/0",
        'authorizers': authorizers,
        'approval_groups': grouped_approval_groups,
    }


def get_authoriser_batch_payload(user):
    """Build the authoriser batch list payload used by the page and AJAX refresh."""
    pending_batches = Batch.objects.filter(
        status=Batch.Status.PENDING_APPROVAL
    ).select_related('created_by').prefetch_related('approval_groups__members__user').distinct()

    draft_batches = Batch.objects.filter(
        status=Batch.Status.DRAFT,
    ).select_related('created_by').prefetch_related('approval_groups__members__user').distinct()

    other_batches = Batch.objects.filter(
        Q(status=Batch.Status.APPROVED) | Q(status=Batch.Status.PROCESSED) | Q(status=Batch.Status.REJECTED),
        approval_groups__members__user=user
    ).distinct().select_related('created_by').prefetch_related('approval_groups__members__user')

    all_batches_list = list(pending_batches) + list(draft_batches) + list(other_batches)
    seen_ids = set()
    unique_batches = []
    for batch in all_batches_list:
        if batch.id not in seen_ids:
            seen_ids.add(batch.id)
            unique_batches.append(batch)

    batch_data = [serialize_authoriser_batch(batch, user) for batch in unique_batches]

    stats = {
        'total': len(batch_data),
        'awaiting_me': sum(1 for batch in batch_data if batch['myActionStatus'] == 'awaiting-me'),
        'pending_other': sum(1 for batch in batch_data if batch['myActionStatus'] == 'pending-other'),
        'approved': sum(1 for batch in batch_data if batch['myActionStatus'] == 'approved'),
        'total_value_display': f"MWK {sum(batch.total_amount for batch in unique_batches):,.0f}" if unique_batches else 'MWK 0',
    }
    batch_data.sort(key=lambda x: (x['myActionStatus'] != 'awaiting-me', x['created_at']), reverse=True)
    return {'batches': batch_data, 'stats': stats, 'has_batches': bool(batch_data)}


@login_required
@require_approver
def authoriseBatchTransaction(request):
    """Display batches for the approver to review and approve"""
    payload = get_authoriser_batch_payload(request.user)
    context = {
        'batches_json': json.dumps(payload['batches'], cls=DjangoJSONEncoder),
        'stats': payload['stats'],
        'payment_type_choices': Batch.PaymentType.choices,
        'has_batches': payload['has_batches'],
    }
    return render(request, 'vfmBatchProcessing/Authorisers/transactions/authoriseBatchTransactions.html', context)


@login_required
@require_approver
def api_authoriser_batch_payload(request):
    """Return fresh authoriser batch rows/stats without reloading the full page."""
    return JsonResponse({'success': True, **get_authoriser_batch_payload(request.user)})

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

def _render_batch_transaction_details(request, batch_id, template_name):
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

    user_can_approve = (
        batch.status == Batch.Status.PENDING_APPROVAL
        and BatchApprovalMember.objects.filter(
            approval_group__batch=batch,
            user=request.user,
            has_approved=False,
        ).exists()
    )

    return render(request, template_name, {
        'batch': batch,
        'transactions': transactions,
        'approval_groups': approval_groups,
        'supporting_docs': supporting_docs,
        'audit_logs': audit_logs,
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
@login_required
def api_batch_approve(request, batch_id):
    """API endpoint: POST /api/batches/{id}/approve/"""
    import logging
    logger = logging.getLogger(__name__)
    
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'POST method required'}, status=405)
    try:
        logger.info(f"api_batch_approve: User {request.user.id} approving batch {batch_id}")
        
        batch = Batch.objects.get(id=batch_id)
        logger.info(f"api_batch_approve: Found batch {batch.id}, current status={batch.status}")
        
        # Get ALL unapproved members for this user in this batch (could be in multiple groups)
        unapproved_members = BatchApprovalMember.objects.select_related('approval_group__batch', 'user').filter(
            approval_group__batch=batch, 
            user=request.user, 
            has_approved=False
        )
        
        logger.info(f"api_batch_approve: Found {unapproved_members.count()} unapproved members for user {request.user.id}")
        
        if not unapproved_members.exists():
            logger.warning(f"api_batch_approve: No pending approval found for batch {batch_id}")
            return JsonResponse({'success': False, 'error': 'No pending approval found for this batch'}, status=442)
        
        # Approve all unapproved members for this user in this batch
        for approval_member in unapproved_members:
            logger.info(f"api_batch_approve: Approving member {approval_member.id} in group {approval_member.approval_group.id}")
            approval_member.approve(request.user, request.POST.get('comments', ''))
        
        # Reload the batch to get updated status
        batch.refresh_from_db()
        logger.info(f"api_batch_approve: Batch refreshed, new status={batch.status}")
        if batch.status == Batch.Status.APPROVED:
            from .notifications import notify_batch_status_to_creator
            notify_batch_status_to_creator(batch, 'approved', request=request)
        
        return JsonResponse({
            'success': True,
            'message': 'Batch approved successfully',
            'batch_status': batch.status,
            'batch_status_label': batch.get_status_display(),
            'batch': serialize_authoriser_batch(batch, request.user),
        })
    except Batch.DoesNotExist:
        logger.error(f"api_batch_approve: Batch {batch_id} not found")
        return JsonResponse({'success': False, 'error': 'Batch not found'}, status=404)
    except ValueError as e:
        logger.warning(f"api_batch_approve: Approval failed for batch {batch_id}: {str(e)}")
        message = str(e)
        if 'T24 submission failed' in message:
            message = (
                'We could not send this batch to the T24 server. No duplicate file was uploaded. '
                'Please ask Operations to verify the T24 batch folder, then try again.'
            )
        return JsonResponse({'success': False, 'error': message}, status=400)
    except Exception as e:
        logger.exception(f"api_batch_approve: Unexpected error for batch {batch_id}: {str(e)}")
        return JsonResponse({
            'success': False,
            'error': 'Something went wrong while approving this batch. Please try again or contact Operations if the issue continues.'
        }, status=500)


@login_required
def api_batch_reject(request, batch_id):
    """API endpoint: POST /api/batches/{id}/reject/"""
    if request.method != 'POST':
        return JsonResponse({'success': False, 'error': 'POST method required'}, status=405)
    try:
        batch = Batch.objects.get(id=batch_id)
        
        # Check if user has any pending approval in this batch
        unapproved_members = BatchApprovalMember.objects.filter(
            approval_group__batch=batch, 
            user=request.user, 
            has_approved=False
        )
        
        if not unapproved_members.exists():
            return JsonResponse({'success': False, 'error': 'No pending approval found for this batch'}, status=442)
        
        # Reject the batch
        batch.reject(request.user)
        
        # Reload the batch to get updated status
        batch.refresh_from_db()
        from .notifications import notify_batch_status_to_creator
        notify_batch_status_to_creator(batch, 'rejected', request=request)
        return JsonResponse({
            'success': True, 
            'message': 'Batch rejected successfully',
            'batch_status': batch.status,
            'batch_status_label': batch.get_status_display()
        })
    except Batch.DoesNotExist:
        return JsonResponse({'success': False, 'error': 'Batch not found'}, status=404)
    except Exception as e:
        import logging
        logger = logging.getLogger(__name__)
        logger.error(f"Rejection error for batch {batch_id}: {str(e)}")
        return JsonResponse({'success': False, 'error': str(e)}, status=500)

