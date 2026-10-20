
from django.urls import include, path
from . import views
from .cob_automations import views as cob_automation_views

app_name = 'vfmDigitalSystem'

urlpatterns = [
    # Pages
    path('', views.dashboard, name='dashboard'),
    path('schedules/', views.schedules, name='schedules'),
    path('schedules/export/excel/', views.schedules_export_excel, name='schedules_export_excel'),
    path('help-contacts/', views.help_contacts, name='help_contacts'),
    path('incident-reports/', views.reports, name='reports'),
    path('cob-reports/', views.cob_reports, name='cob_reports'),
    path('cob-reports/review/<uuid:draft_id>/', views.cob_review, name='cob_review'),
    path('cob-reports/review/<uuid:draft_id>/export/', views.cob_review_export, name='cob_review_export'),
    path('cob-reports/cob/', views.cob, name='cob'),
    path('cob-reports/cob/<uuid:draft_id>/', views.cob, name='cob_draft'),
    path('cob-automation/', cob_automation_views.process, name='cob_automation_process'),
    path('', include('vfmDigitalSystem.cob_automations.urls.urls')),
    path('cob/', views.cob_legacy_redirect, name='cob_legacy'),
    
    # Holidays API
    path('api/holidays/', views.get_holidays, name='get_holidays'),
    
    # Users API
    path('api/users/', views.api_users, name='api_users'),
    
    # Activity Log API
    path('api/activity/', views.api_activity_log, name='api_activity_log'),
    
    # Calendar Events API
    path('api/calendar-events/', views.api_calendar_events, name='api_calendar_events'),
    
    # Schedule API endpoints
    path('api/schedules/', views.api_schedules_list, name='api_schedules_list'),
    path('api/schedules/create/', views.api_schedule_create, name='api_schedule_create'),
    path('api/schedules/<uuid:schedule_id>/', views.api_schedule_detail, name='api_schedule_detail'),
    path('api/schedules/<uuid:schedule_id>/rotation-preview/', views.api_schedule_rotation_preview, name='api_schedule_rotation_preview'),
    path('api/schedules/<uuid:schedule_id>/rotate-now/', views.api_schedule_rotate_now, name='api_schedule_rotate_now'),
    path('api/schedules/<uuid:schedule_id>/pause/', views.api_schedule_pause, name='api_schedule_pause'),
    path('api/schedules/<uuid:schedule_id>/resume/', views.api_schedule_resume, name='api_schedule_resume'),
    path('api/schedules/<uuid:schedule_id>/delete/', views.api_schedule_delete, name='api_schedule_delete'),
    
    # Schedule member management
    path('api/schedules/<uuid:schedule_id>/members/add/', views.api_schedule_member_add, name='api_schedule_member_add'),
    path('api/schedules/<uuid:schedule_id>/members/<uuid:member_id>/remove/', views.api_schedule_member_remove, name='api_schedule_member_remove'),
    
    # Schedule override management
    path('api/schedules/<uuid:schedule_id>/overrides/create/', views.api_schedule_override_create, name='api_schedule_override_create'),
    path('api/schedules/<uuid:schedule_id>/overrides/<uuid:override_id>/update/', views.api_schedule_override_update, name='api_schedule_override_update'),
    path('api/schedules/<uuid:schedule_id>/overrides/preview/', views.api_schedule_override_preview, name='api_schedule_override_preview'),
    path('api/schedules/<uuid:schedule_id>/overrides/<uuid:override_id>/delete/', views.api_schedule_override_delete, name='api_schedule_override_delete'),
    path('api/schedule-overrides/active/', views.api_active_overrides_count, name='api_active_overrides_count'),

    # Shift swap
    path('api/swaps/request/', views.api_swap_request, name='api_swap_request'),
    path('api/schedules/swap/preview/', views.api_schedules_swap_preview, name='api_schedules_swap_preview'),
    path('api/schedules/<uuid:schedule_id>/instances/', views.api_schedule_instances, name='api_schedule_instances'),
    path('api/schedules/swap/', views.api_schedules_swap, name='api_schedules_swap'),

    path('api/cob/progress/', views.api_cob_progress, name='api_cob_progress'),
    path('api/cob/progress/save/', views.api_cob_progress_save, name='api_cob_progress_save'),
    path('api/cob/progress/complete/', views.api_cob_progress_complete, name='api_cob_progress_complete'),
    path('api/cob/progress/delete/', views.api_cob_progress_delete, name='api_cob_progress_delete'),
    path('api/cob/reports/', views.api_cob_reports_table, name='api_cob_reports_table'),
    path('api/pre-cob/submit/', views.api_precob_submit, name='api_precob_submit'),
    
    # Incident Reports
    path('incident-reports/<uuid:report_id>/', views.incident_report_detail, name='incident_report_detail'),
    path('incident-reports/<uuid:report_id>/export-pdf/', views.incident_report_export_pdf, name='incident_report_export_pdf'),
    path('api/incident-reports/', views.api_incident_reports_list, name='api_incident_reports_list'),
    path('api/incident-reports/dashboard/stats/', views.api_incident_reports_dashboard_stats, name='api_incident_reports_dashboard_stats'),
    path('api/incident-reports/dashboard/chart/', views.api_incident_reports_dashboard_chart, name='api_incident_reports_dashboard_chart'),
    path('api/incident-reports/dashboard/table/', views.api_incident_reports_dashboard_table, name='api_incident_reports_dashboard_table'),
    path('api/incident-reports/<uuid:report_id>/delete/', views.api_incident_report_delete, name='api_incident_report_delete'),
]
