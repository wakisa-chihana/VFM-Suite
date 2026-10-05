from django.urls import path
from django.views.generic.base import RedirectView
from . import views

app_name = 'vfmBatchProcessing'

urlpatterns = [
    path('', views.dashboard, name='dashboard'),
    path('api/dashboard/data/', views.api_dashboard_payload, name='dashboard_data'),
    path('settings/', views.settings_page, name='settings'),
    path('transactions/batch/', views.batch_transactions, name='batch_transactions'),

    # Batch creation workflow (database-driven drafts)
    path('transactions/batch/create/', views.CreateNewBatchView.as_view(), name='create_batch_transaction'),
    path('transactions/batch/<uuid:batch_id>/edit/', views.EditBatchFormView.as_view(), name='edit_batch_transaction'),
    path('api/v1/feature-tours/reversal/seen/', views.RecordReversalTourSeenView.as_view(), name='reversal_tour_seen'),

    path('api/v1/batches/reversal-sources/', views.BatchReversalSourceListView.as_view(), name='batch_reversal_sources'),
    path('api/v1/batches/<uuid:batch_id>/reversal-source/', views.BatchReversalSourceDetailView.as_view(), name='batch_reversal_source_detail'),

    # Batch draft API (scoped to batch UUID)
    path('api/v1/batches/<uuid:batch_id>/draft/', views.BatchDraftDetailView.as_view(), name='batch_draft_detail'),
    path('api/v1/batches/<uuid:batch_id>/draft/name-preview/', views.BatchDraftNamePreviewView.as_view(), name='batch_draft_name_preview'),
    path('api/v1/batches/<uuid:batch_id>/draft/save/', views.BatchDraftSaveView.as_view(), name='batch_draft_save'),
    path('api/v1/batches/<uuid:batch_id>/upload-csv/', views.BatchUploadCSVView.as_view(), name='batch_upload_csv'),
    path('api/v1/batches/<uuid:batch_id>/remove-csv/', views.BatchRemoveCSVView.as_view(), name='batch_remove_csv'),
    path('api/v1/batches/<uuid:batch_id>/upload-document/', views.BatchUploadDocumentView.as_view(), name='batch_upload_document'),
    path('api/v1/batches/<uuid:batch_id>/remove-document/', views.BatchRemoveDocumentView.as_view(), name='batch_remove_document'),
    path('documents/<uuid:doc_id>/download/', views.batch_document_download, name='batch_document_download'),
    path('documents/<uuid:doc_id>/preview/', views.batch_document_preview, name='batch_document_preview'),
    path('documents/<uuid:doc_id>/thumbnail/', views.batch_document_thumbnail, name='batch_document_thumbnail'),
    path('api/v1/batches/<uuid:batch_id>/submit/', views.BatchSubmitView.as_view(), name='batch_submit'),
    path('api/v1/batches/<uuid:batch_id>/send-reminder/', views.api_send_approval_reminder, name='batch_send_approval_reminder'),
    path('notifications/', views.notification_center, name='notifications'),
    path('api/v1/notifications/', views.api_notifications_list, name='notifications_list'),
    path('api/v1/notifications/mark-read/', views.api_mark_notifications_read, name='notifications_mark_read'),
    path('api/v1/authoriser/header-search/', views.api_authoriser_header_search, name='authoriser_header_search'),
    path('api/v1/batches/<uuid:batch_id>/delete/', views.BatchDeleteDraftView.as_view(), name='batch_delete_draft'),
    #authoriser urls
    path('authoriser/dashboard/', views.dashboardAuthorisers, name='authoriser_dashboard'),
    path('authoriser/dashboard/data/', views.api_authoriser_dashboard_payload, name='authoriser_dashboard_data'),
    path('authoriser/transactions/batch/', views.authoriseBatchTransaction, name='authoriser_batch_transactions'),
    path('authoriser/transactions/batch/<uuid:batch_id>/details/', views.authoriser_batch_transaction_details, name='authoriser_batch_transaction_details'),
    path('authoriser/transactions/batch/<uuid:batch_id>/details/logs/', views.authoriser_batch_transaction_details_logs, name='authoriser_batch_logs'),
    path('authoriser/transactions/batch/data/', views.api_authoriser_batch_payload, name='authoriser_batch_transactions_data'),
    path('authoriser/transactions/batch/data/<uuid:batch_id>/', views.api_authoriser_batch_item, name='authoriser_batch_transaction_item'),


    # Shared API
    path('api/v1/batch/approvers/', views.GetApproversListView.as_view(), name='get_approvers_list'),

    # List & stats API (used by batchTransactions.html)
    path('api/layout-preference/', views.api_layout_preference, name='api_layout_preference'),
    path('api/batches/', views.api_batch_list, name='api_batch_list'),
    path('api/batches/export/', views.api_batch_export, name='api_batch_export'),
    path('api/batches/bulk-delete-drafts/', views.api_batch_bulk_delete_drafts, name='api_batch_bulk_delete_drafts'),
    path('api/batches/stats/', views.api_batch_stats, name='api_batch_stats'),
    path('api/batches/<uuid:batch_id>/', views.api_batch_item, name='api_batch_item'),
    path('api/batches/<uuid:batch_id>/audit/', views.api_batch_audit_logs, name='api_batch_audit_logs'),
    path('api/batches/<uuid:batch_id>/submit/', views.api_batch_submit, name='api_batch_submit'),
    path('api/batches/<uuid:batch_id>/approve/', views.api_batch_approve, name='api_batch_approve'),
    path('api/batches/<uuid:batch_id>/reject/', views.api_batch_reject, name='api_batch_reject'),
    path('api/batches/<uuid:batch_id>/request-otp/', views.api_batch_request_otp, name='api_batch_request_otp'),
    path('api/batches/<uuid:batch_id>/verify-otp/', views.api_batch_verify_otp, name='api_batch_verify_otp'),
    path('api/batches/<uuid:batch_id>/result-records/', views.api_batch_result_records, name='api_batch_result_records'),
    path('api/approvers/', views.api_approvers_list, name='api_approvers_list'),

    # Legacy detail routes (mock views)
    path('transactions/batch/<uuid:batch_id>/details/', views.batch_transaction_details, name='batch_transaction_details'),
    path('transactions/batch/<uuid:batch_id>/details/logs/', views.batch_transaction_details_logs, name='batch_logs'),

    # Server-rendered batch list/detail
    path('batches/', views.BatchListView.as_view(), name='batch_list'),
    path('batches/<uuid:batch_id>/', views.BatchDetailView.as_view(), name='batch_detail'),
    path('normal/<path:path>/', RedirectView.as_view(url='/vfmBatchProcessing/%(path)s', permanent=True)),
    

]
