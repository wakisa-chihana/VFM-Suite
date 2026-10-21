from django.contrib import admin
from django.utils.html import format_html
from . import models
from .cob_automations.models import (
	COBAutomationSettings,
	COBRun,
	COBRunArchive,
	COBRunLog,
	COBRunLogArchive,
)


@admin.register(models.COBReports)
class COBReportsAdmin(admin.ModelAdmin):
	list_display = ('user', 'schedule', 'override', 'completed_by', 'actual_cob_time', 'is_override', 'created_by', 'updated_by', 'created_at')
	list_filter = ('is_override', 'created_at')
	search_fields = ('user__username', 'user__first_name', 'user__last_name', 'notes')
	date_hierarchy = 'created_at'
	ordering = ('-created_at',)
	readonly_fields = ('id', 'created_by', 'updated_by', 'created_at', 'updated_at')
	raw_id_fields = ('user', 'override', 'schedule', 'override_by')

	fieldsets = (
		('Submission', {
			'fields': ('id', 'user', 'schedule', 'override', 'override_by')
		}),
		('Timing', {
			'fields': ('actual_cob_time', 'delay_time', 'is_override')
		}),
		('Details', {
			'fields': (
				'notes',
				'for_date', 'current_step', 'max_unlocked_step',
				'delay_choice', 'delay_ticket',
				'sysdate_choice', 'sysdate_today', 'sysdate_last_working_day', 'sysdate_next_working_day',
				'changes_choice', 'changes_reports', 'changes_services', 'changes_holiday_table', 'changes_user_errors',
				'unauthorised_choice',
			)
		}),
		('Audit', {
			'fields': ('created_by', 'updated_by', 'created_at', 'updated_at'),
			'classes': ('collapse',)
		}),
	)


@admin.register(models.UnauthorisedAmount)
class UnauthorisedAmountAdmin(admin.ModelAdmin):
	list_display = ('submission', 'code', 'other', 'amount', 'created_by', 'updated_by', 'created_at')
	list_filter = ('created_at',)
	search_fields = ('code', 'other', 'submission__user__username')
	date_hierarchy = 'created_at'
	ordering = ('-created_at',)
	readonly_fields = ('id', 'created_by', 'updated_by', 'created_at')
	raw_id_fields = ('submission',)

	fieldsets = (
		('Amount', {
			'fields': ('id', 'submission', 'code', 'other', 'amount')
		}),
		('Audit', {
			'fields': ('created_by', 'updated_by', 'created_at'),
			'classes': ('collapse',)
		}),
	)


@admin.register(models.COBConfig)
class COBConfigAdmin(admin.ModelAdmin):
	list_display = ('default_cob_time_label', 'timezone_label', 'is_active', 'created_by', 'updated_by', 'created_at')
	list_filter = ('is_active', 'timezone_label', 'created_at')
	search_fields = ('default_cob_time_label', 'timezone_label')
	ordering = ('-created_at',)
	readonly_fields = ('id', 'created_by', 'updated_by', 'created_at', 'updated_at')

	fieldsets = (
		('Configuration', {
			'fields': ('id', 'created_by', 'updated_by', 'default_cob_time_label', 'default_cob_time', 'timezone_label', 'is_active')
		}),
		('Audit', {
			'fields': ('created_at', 'updated_at'),
			'classes': ('collapse',)
		}),
	)

	def save_model(self, request, obj, form, change):
		if request.user.is_authenticated:
			if not change and not obj.created_by_id:
				obj.created_by = request.user
			obj.updated_by = request.user
		super().save_model(request, obj, form, change)


@admin.register(models.COBConfigDateOverride)
class COBConfigDateOverrideAdmin(admin.ModelAdmin):
	list_display = ('date', 'default_cob_time_label', 'timezone_label', 'is_active', 'created_by', 'updated_by', 'created_at')
	list_filter = ('is_active', 'timezone_label', 'created_at')
	search_fields = ('default_cob_time_label', 'timezone_label')
	ordering = ('-date',)
	readonly_fields = ('id', 'created_by', 'updated_by', 'created_at', 'updated_at')

	fieldsets = (
		('Override', {
			'fields': ('id', 'created_by', 'updated_by', 'date', 'default_cob_time_label', 'default_cob_time', 'timezone_label', 'is_active')
		}),
		('Audit', {
			'fields': ('created_at', 'updated_at'),
			'classes': ('collapse',)
		}),
	)

	def save_model(self, request, obj, form, change):
		if request.user.is_authenticated:
			if not change and not obj.created_by_id:
				obj.created_by = request.user
			obj.updated_by = request.user
		super().save_model(request, obj, form, change)


# COBProcessDraft model removed; COBReports now holds draft and final data.


class ScheduleMemberInline(admin.TabularInline):
	model = models.ScheduleMember
	extra = 1
	fields = ('order', 'user', 'duration_days', 'is_backup')
	ordering = ('order',)


class ScheduleOverrideInline(admin.TabularInline):
	model = models.ScheduleOverride
	extra = 1
	fields = ('original_user', 'replacement_user', 'start_date', 'end_date', 'reason', 'is_active', 'created_by')
	readonly_fields = ('created_by', 'created_at', 'updated_at')


@admin.register(models.Schedule)
class ScheduleAdmin(admin.ModelAdmin):
	list_display = ('name', 'rotation_type_badge', 'start_date', 'member_count', 'status_badge', 'auto_rotate', 'created_at')
	list_filter = ('rotation_type', 'is_active', 'auto_rotate', 'skip_weekends', 'skip_holidays', 'created_at')
	search_fields = ('name', 'description')
	date_hierarchy = 'start_date'
	ordering = ('-created_at',)
	raw_id_fields = ('eod_support_officer',)
	inlines = [ScheduleMemberInline, ScheduleOverrideInline]
	readonly_fields = ('created_at', 'updated_at', 'id')
	
	fieldsets = (
		('Schedule Information', {
			'fields': ('id', 'name', 'description', 'start_date', 'end_date', 'eod_support_officer')
		}),
		('Rotation Settings', {
			'fields': ('rotation_type', 'rotation_interval', 'auto_rotate'),
			'classes': ('collapse',)
		}),
		('Skip Options', {
			'fields': ('skip_weekends', 'skip_holidays', 'holiday_country'),
			'classes': ('collapse',)
		}),
		('Status', {
			'fields': ('is_active',)
		}),
		('Timestamps', {
			'fields': ('created_at', 'updated_at'),
			'classes': ('collapse',)
		}),
	)
	
	def rotation_type_badge(self, obj):
		colors = {
			'daily': '#0dcaf0',
			'weekly': '#F97316',
			'biweekly': '#6610f2',
			'monthly': '#fd7e14',
			'custom': '#6c757d',
		}
		color = colors.get(obj.rotation_type, '#6c757d')
		return format_html(
			'<span style="background-color: {}; color: white; padding: 3px 10px; border-radius: 12px; font-weight: bold;">{}</span>',
			color,
			obj.get_rotation_type_display()
		)
	rotation_type_badge.short_description = 'Rotation Type'
	
	def member_count(self, obj):
		count = obj.get_member_count()
		return format_html(
			'<span style="background-color: #198754; color: white; padding: 3px 8px; border-radius: 4px;">{} members</span>',
			count
		)
	member_count.short_description = 'Members'
	
	def is_active_badge(self, obj):
		color = '#198754' if obj.is_active else '#dc3545'
		label = 'Active' if obj.is_active else 'Inactive'
		return format_html(
			'<span style="background-color: {}; color: white; padding: 3px 8px; border-radius: 4px;">{}</span>',
			color,
			label
		)
	is_active_badge.short_description = 'Status'

	def status_badge(self, obj):
		if obj.is_completed:
			return format_html(
				'<span style="background-color: #198754; color: white; padding: 3px 8px; border-radius: 4px;">Completed</span>'
			)
		return self.is_active_badge(obj)
	status_badge.short_description = 'Status'

	def get_readonly_fields(self, request, obj=None):
		fields = list(super().get_readonly_fields(request, obj))
		if obj and obj.is_edit_locked():
			fields.extend(['name', 'description', 'start_date', 'end_date', 'rotation_type', 'rotation_interval', 'is_active', 'auto_rotate', 'skip_weekends', 'skip_holidays', 'holiday_country', 'eod_support_officer'])
		return tuple(dict.fromkeys(fields))

	def has_change_permission(self, request, obj=None):
		if obj and obj.is_edit_locked():
			return False
		return super().has_change_permission(request, obj)

	def has_delete_permission(self, request, obj=None):
		if obj and obj.is_edit_locked():
			return False
		return super().has_delete_permission(request, obj)

	def get_inline_instances(self, request, obj=None):
		if obj and obj.is_edit_locked():
			return []
		return super().get_inline_instances(request, obj)


@admin.register(models.ScheduleMember)
class ScheduleMemberAdmin(admin.ModelAdmin):
	list_display = ('schedule', 'order', 'user_display', 'duration_days', 'is_backup_badge', 'created_at')
	list_filter = ('is_backup', 'schedule__rotation_type', 'created_at')
	search_fields = ('schedule__name', 'user__username', 'user__first_name', 'user__last_name')
	date_hierarchy = 'created_at'
	ordering = ('schedule', 'order')
	readonly_fields = ('created_at', 'id')
	
	fieldsets = (
		('Member Information', {
			'fields': ('id', 'schedule', 'user', 'order')
		}),
		('Duration & Status', {
			'fields': ('duration_days', 'is_backup')
		}),
		('Timestamps', {
			'fields': ('created_at',),
			'classes': ('collapse',)
		}),
	)
	
	def user_display(self, obj):
		return format_html(
			'<strong>{}</strong><br/><small style="color: #6c757d;">{}</small>',
			obj.user.get_full_name(),
			obj.user.username
		)
	user_display.short_description = 'User'
	
	def is_backup_badge(self, obj):
		if obj.is_backup:
			return format_html(
				'<span style="background-color: {}; color: {}; padding: 3px 8px; border-radius: 4px;">{}</span>',
				'#ffc107',
				'black',
				'Backup'
			)
		return format_html(
			'<span style="background-color: {}; color: {}; padding: 3px 8px; border-radius: 4px;">{}</span>',
			'#198754',
			'white',
			'Primary'
		)
	is_backup_badge.short_description = 'Role'


@admin.register(models.ScheduleOverride)
class ScheduleOverrideAdmin(admin.ModelAdmin):
	list_display = ('schedule', 'replacement_user_display', 'date_range', 'is_active_badge', 'reason', 'created_by', 'created_at')
	list_filter = ('is_active', 'start_date', 'end_date', 'reason', 'created_at')
	search_fields = ('schedule__name', 'replacement_user__username', 'original_user__username', 'reason')
	date_hierarchy = 'start_date'
	ordering = ('-start_date',)
	readonly_fields = ('created_at', 'updated_at', 'id', 'duration_days_display')
	
	fieldsets = (
		('Override Information', {
			'fields': ('id', 'schedule', 'original_user', 'replacement_user')
		}),
		('Duration', {
			'fields': ('start_date', 'end_date', 'duration_days_display')
		}),
		('Reason & Status', {
			'fields': ('reason', 'is_active')
		}),
		('Audit Trail', {
			'fields': ('created_by', 'created_at', 'updated_at'),
			'classes': ('collapse',)
		}),
	)
	
	def replacement_user_display(self, obj):
		return format_html(
			'<strong>{}</strong><br/><small style="color: #6c757d;">{}</small>',
			obj.replacement_user.get_full_name(),
			obj.replacement_user.username
		)
	replacement_user_display.short_description = 'Replacement User'
	
	def date_range(self, obj):
		return format_html(
			'{} → {}',
			obj.start_date.strftime('%b %d'),
			obj.end_date.strftime('%b %d')
		)
	date_range.short_description = 'Date Range'
	
	def is_active_badge(self, obj):
		color = '#198754' if obj.is_active else '#dc3545'
		label = 'Active' if obj.is_active else 'Inactive'
		return format_html(
			'<span style="background-color: {}; color: white; padding: 3px 8px; border-radius: 4px;">{}</span>',
			color,
			label
		)
	is_active_badge.short_description = 'Status'
	
	def duration_days_display(self, obj):
		return format_html(
			'<strong>{}</strong> days',
			obj.duration_days
		)
	duration_days_display.short_description = 'Duration'


@admin.register(models.ScheduleInstance)
class ScheduleInstanceAdmin(admin.ModelAdmin):
	list_display = ('schedule', 'member', 'user', 'start_date', 'end_date', 'period_index', 'rotation_type', 'created_at')
	list_filter = ('rotation_type', 'schedule', 'start_date', 'end_date', 'created_at')
	search_fields = ('schedule__name', 'member__user__first_name', 'member__user__last_name', 'user__username')
	date_hierarchy = 'start_date'
	ordering = ('schedule', 'start_date', 'period_index')
	readonly_fields = ('id', 'created_at')
	raw_id_fields = ('schedule', 'member', 'user')

	fieldsets = (
		('Instance', {
			'fields': ('id', 'schedule', 'member', 'user')
		}),
		('Period', {
			'fields': ('start_date', 'end_date', 'period_index', 'rotation_type')
		}),
		('Audit', {
			'fields': ('created_at',),
			'classes': ('collapse',)
		}),
	)


@admin.register(models.OverriddenInstance)
class OverriddenInstanceAdmin(admin.ModelAdmin):
	list_display = ('schedule_instance', 'replacement_user', 'start_date', 'end_date', 'created_at')
	list_filter = ('start_date', 'end_date', 'created_at')
	search_fields = ('schedule_instance__schedule__name', 'replacement_user__username', 'replacement_user__first_name', 'replacement_user__last_name')
	date_hierarchy = 'start_date'
	ordering = ('-start_date',)
	readonly_fields = ('id', 'created_at')
	raw_id_fields = ('schedule_instance', 'override', 'replacement_user')

	fieldsets = (
		('Override Segment', {
			'fields': ('id', 'schedule_instance', 'override', 'replacement_user')
		}),
		('Period', {
			'fields': ('start_date', 'end_date')
		}),
		('Audit', {
			'fields': ('created_at',),
			'classes': ('collapse',)
		}),
	)


@admin.register(models.ScheduleSwap)
class ScheduleSwapAdmin(admin.ModelAdmin):
	list_display = ('schedule', 'users_display', 'period_display', 'status_badge', 'initiated_by', 'created_at')
	list_filter = ('status', 'schedule', 'created_at')
	search_fields = ('schedule__name', 'instance_a__user__username', 'instance_b__user__username', 'reason')
	date_hierarchy = 'created_at'
	ordering = ('-created_at',)
	readonly_fields = ('id', 'created_at', 'updated_at')
	raw_id_fields = ('schedule', 'instance_a', 'instance_b', 'user_a', 'user_b', 'initiated_by')
	actions = ['action_execute_swap']
	
	fieldsets = (
		('Swap Information', {
			'fields': ('id', 'schedule', 'status')
		}),
		('Instances', {
			'fields': ('instance_a', 'instance_b')
		}),
		('Users', {
			'fields': ('user_a', 'user_b')
		}),
		('Details', {
			'fields': ('reason',)
		}),
		('Audit Trail', {
			'fields': ('initiated_by', 'created_at', 'updated_at'),
			'classes': ('collapse',)
		}),
	)
	
	def users_display(self, obj):
		if obj.user_a and obj.user_b:
			return format_html(
				'{} ↔ {}',
				obj.user_a.get_full_name(),
				obj.user_b.get_full_name()
			)
		return '—'
	users_display.short_description = 'Users'
	
	def period_display(self, obj):
		if obj.instance_a:
			return format_html(
				'{} → {}',
				obj.instance_a.start_date.strftime('%b %d'),
				obj.instance_a.end_date.strftime('%b %d')
			)
		return '—'
	period_display.short_description = 'Period'
	
	def status_badge(self, obj):
		colors = {
			'completed': '#198754',
			'pending': '#0dcaf0',
			'cancelled': '#dc3545',
		}
		color = colors.get(obj.status, '#6c757d')
		return format_html(
			'<span style="background-color: {}; color: white; padding: 3px 8px; border-radius: 4px;">{}</span>',
			color,
			obj.get_status_display()
		)
	status_badge.short_description = 'Status'
	
	def action_execute_swap(self, request, queryset):
		executed = 0
		failed = 0
		for swap in queryset.filter(status=models.ScheduleSwap.STATUS_PENDING):
			try:
				swap.execute_swap()
				executed += 1
			except Exception as e:
				failed += 1
		
		message = f'Executed: {executed} swap(s).'
		if failed:
			message += f' Failed: {failed}.'
		self.message_user(request, message)
	action_execute_swap.short_description = 'Execute selected pending swaps'


@admin.register(models.ActivityLog)
class ActivityLogAdmin(admin.ModelAdmin):
	list_display = ('activity_type', 'title', 'schedule', 'user', 'created_at')
	list_filter = ('activity_type', 'created_at')
	search_fields = ('title', 'description', 'schedule__name', 'user__username')
	date_hierarchy = 'created_at'
	ordering = ('-created_at',)
	readonly_fields = ('id', 'created_at', 'metadata')

	fieldsets = (
		('Activity', {
			'fields': ('id', 'activity_type', 'title', 'description')
		}),
		('Context', {
			'fields': ('schedule', 'user', 'metadata')
		}),
		('Audit', {
			'fields': ('created_at',),
			'classes': ('collapse',)
		}),
	)


@admin.register(models.IncidentReport)
class IncidentReportAdmin(admin.ModelAdmin):
	list_display = ('ir_ref_no', 'report_date', 'branch_department', 'status', 'is_trashed', 'submitted_by', 'created_at')
	list_filter = ('status', 'is_trashed', 'report_date', 'created_at')
	search_fields = ('ir_ref_no', 'branch_department', 'incident_description', 'signatory_name', 'notes')
	date_hierarchy = 'created_at'
	ordering = ('-created_at',)
	readonly_fields = ('id', 'created_at', 'updated_at', 'submitted_at', 'trashed_at')
	raw_id_fields = ('submitted_by',)
	actions = ['restore_trashed_reports']

	fieldsets = (
		('Report', {
			'fields': ('id', 'ir_ref_no', 'report_date', 'branch_department', 'status', 'is_trashed', 'trashed_at')
		}),
		('Content', {
			'fields': (
				'incident_description',
				'corrective_actions',
				'signature_data',
				'evidence_image_data',
				'signatory_name',
				'notes',
			)
		}),
		('Impact', {
			'fields': (
				'potential_loss_local',
				'potential_loss_foreign',
				'actual_loss_local',
				'actual_loss_foreign',
				'amount_recovered_local',
				'amount_recovered_foreign',
				'reputational_risk_level',
				'reputational_risk_description',
			)
		}),
		('Submission', {
			'fields': ('submitted_by', 'submitted_at', 'created_at', 'updated_at')
		}),
	)

	def restore_trashed_reports(self, request, queryset):
		"""Restore trashed incident reports."""
		from django.contrib import messages
		from django.utils import timezone
		
		restored_count = 0
		
		# Restore each trashed report
		for report in queryset:
			if report.is_trashed:
				report.is_trashed = False
				report.trashed_at = None
				report.save()
				restored_count += 1
		
		if restored_count > 0:
			self.message_user(
				request,
				f'Successfully restored {restored_count} incident report(s).',
				messages.SUCCESS
			)
		else:
			self.message_user(
				request,
				f'No trashed reports found in selection.',
				messages.INFO
			)
	
	restore_trashed_reports.short_description = 'Restore selected trashed reports'


@admin.register(COBAutomationSettings)
class COBAutomationSettingsAdmin(admin.ModelAdmin):
	list_display = ('environment', 'created_at', 'updated_at')
	list_filter = ('environment',)
	readonly_fields = ('environment', 'configuration', 'created_at', 'updated_at')


@admin.register(COBRun)
class COBRunAdmin(admin.ModelAdmin):
	list_display = ('id', 'environment', 'status', 'operator_name', 'host', 'started_at', 'finished_at')
	list_filter = ('environment', 'status', 'started_at')
	search_fields = ('operator_name', 'host', 'id__exact')
	date_hierarchy = 'started_at'
	ordering = ('-started_at',)
	readonly_fields = (
		'id', 'environment', 'operator', 'operator_name', 'host', 'remote_directory',
		'status', 'steps', 'current_step', 'last_output_offset', 'last_event_offset',
		'started_at', 'finished_at', 'updated_at',
	)


@admin.register(COBRunLog)
class COBRunLogAdmin(admin.ModelAdmin):
	list_display = ('sequence', 'run', 'stream', 'captured_at')
	list_filter = ('stream', 'captured_at')
	search_fields = ('content', 'run__operator_name', 'run__id__exact')
	date_hierarchy = 'captured_at'
	ordering = ('-sequence',)
	raw_id_fields = ('run',)
	readonly_fields = ('sequence', 'run', 'captured_at', 'stream', 'content')


@admin.register(COBRunArchive)
class COBRunArchiveAdmin(admin.ModelAdmin):
	list_display = ('id', 'environment', 'status', 'operator_name', 'host', 'started_at', 'archived_at')
	list_filter = ('environment', 'status', 'archived_at')
	search_fields = ('operator_name', 'host', 'id__exact')
	date_hierarchy = 'archived_at'
	ordering = ('-started_at',)
	readonly_fields = (
		'id', 'environment', 'operator_name', 'host', 'remote_directory', 'status',
		'steps', 'current_step', 'started_at', 'finished_at', 'archived_at',
	)


@admin.register(COBRunLogArchive)
class COBRunLogArchiveAdmin(admin.ModelAdmin):
	list_display = ('sequence', 'run', 'stream', 'captured_at')
	list_filter = ('stream', 'captured_at')
	search_fields = ('content', 'run__operator_name', 'run__id__exact')
	date_hierarchy = 'captured_at'
	ordering = ('-sequence',)
	raw_id_fields = ('run',)
	readonly_fields = ('sequence', 'run', 'captured_at', 'stream', 'content')
