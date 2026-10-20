import uuid
from datetime import date, timedelta
from django.conf import settings
from django.db import models
from django.utils import timezone
from django.core.exceptions import ValidationError
from django.db.models.signals import post_save
from django.dispatch import receiver
from vfmSuite.middleware import get_current_user
from .cob_automations.models import COBAutomationSettings

try:
    import holidays
except ImportError:
    holidays = None


# =========================================================
# COB (Close of Business) MODELS
# =========================================================
# Models for managing Pre-COB submissions, configurations,
# and process drafts related to end-of-day processing.


class COBReports(models.Model):
    """A record of a COB checklist submission.

    Stores the submitter and context for the submission. If the COB was
    allowed via a schedule override, link to that `ScheduleOverride`.
    The actual COB time is stored as a string to preserve the 'CAT' suffix
    when present; an optional `delay_time` stores a precise time.
    optional delay time, and free-text notes.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='precob_submissions',
        help_text='User who submitted the Pre-COB checklist'
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='precob_submissions_created',
        help_text='User who created this submission record'
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='precob_submissions_modified',
        help_text='User who last updated this submission record'
    )
    # If this submission was permitted by a schedule override, link it here.
    override = models.ForeignKey(
        'ScheduleOverride',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='precob_submissions_by_override',
        help_text='Optional schedule override that allowed this COB to be performed'
    )
    schedule = models.ForeignKey(
        'Schedule',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='precob_submissions',
        help_text='Optional schedule context when submission is tied to a rotation'
    )

    # Store time as text to preserve timezone suffix (e.g., "20:00 CAT").
    actual_cob_time = models.CharField(max_length=32, blank=True)
    # Optional precise delay time field (stores HH:MM)
    delay_time = models.TimeField(null=True, blank=True)

    # Flags and metadata
    is_override = models.BooleanField(default=False, help_text='Was this COB performed under an override?')
    override_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='precob_overrides',
        help_text='User who approved an override (if applicable)'
    )

    # Draft/final lifecycle fields
    for_date = models.DateField(null=True, blank=True, help_text='Business date this Pre-COB submission (or draft) belongs to')
    current_step = models.PositiveSmallIntegerField(default=1)
    max_unlocked_step = models.PositiveSmallIntegerField(default=1)

    # Form fields (expanded from previous checklist_data JSON)
    # Delay group
    delay_choice = models.CharField(max_length=8, blank=True)
    delay_ticket = models.CharField(max_length=200, blank=True)
    # `delay_time` field already exists above (precise time)

    # Sysdate group
    sysdate_choice = models.CharField(max_length=8, blank=True)
    sysdate_today = models.DateField(null=True, blank=True)
    sysdate_last_working_day = models.DateField(null=True, blank=True)
    sysdate_next_working_day = models.DateField(null=True, blank=True)

    # Changes group
    changes_choice = models.CharField(max_length=8, blank=True)
    changes_reports = models.CharField(max_length=200, blank=True)
    changes_services = models.CharField(max_length=200, blank=True)
    changes_holiday_table = models.CharField(max_length=200, blank=True)
    changes_user_errors = models.CharField(max_length=200, blank=True)

    # Unauthorised/rows – choice kept here; row details remain in `UnauthorisedAmount`
    unauthorised_choice = models.CharField(max_length=8, blank=True)

    # EOD summary fields stored as explicit columns instead of JSON blobs.
    completed_by = models.TextField(blank=True, default='')
    eod_date = models.TextField(blank=True, default='')
    t24_version = models.TextField(blank=True, default='')
    scheduled_avail_time = models.TextField(blank=True, default='')
    actual_avail_time = models.TextField(blank=True, default='')
    delay_duration = models.TextField(blank=True, default='')
    delay_authorized_by = models.TextField(blank=True, default='')
    normal_eod_start = models.TextField(blank=True, default='')
    precheck_start = models.TextField(blank=True, default='')
    eod_backup_start = models.TextField(blank=True, default='')
    prebatch_start = models.TextField(blank=True, default='')
    prebatch_end = models.TextField(blank=True, default='')
    prebatch_duration = models.TextField(blank=True, default='')
    cob_start = models.TextField(blank=True, default='')
    sod_start = models.TextField(blank=True, default='')
    cob_duration = models.TextField(blank=True, default='')
    sod_finish = models.TextField(blank=True, default='')
    sod_duration = models.TextField(blank=True, default='')
    postbatch_start = models.TextField(blank=True, default='')
    postbatch_end = models.TextField(blank=True, default='')
    postbatch_duration = models.TextField(blank=True, default='')
    eod_end = models.TextField(blank=True, default='')
    today_date = models.TextField(blank=True, default='')
    last_working_day = models.TextField(blank=True, default='')
    next_working_day = models.TextField(blank=True, default='')
    bnk_eod = models.TextField(blank=True, default='')
    bnk_eod_comment = models.TextField(blank=True, default='')
    bnk_dir = models.TextField(blank=True, default='')
    bnk_dir_comment = models.TextField(blank=True, default='')
    bnk_sod = models.TextField(blank=True, default='')
    bnk_sod_comment = models.TextField(blank=True, default='')
    s3fs = models.TextField(blank=True, default='')
    s3fs_comment = models.TextField(blank=True, default='')
    t24doc = models.TextField(blank=True, default='')
    t24doc_comment = models.TextField(blank=True, default='')
    total_archive = models.TextField(blank=True, default='')
    total_archive_comment = models.TextField(blank=True, default='')
    new_customers = models.TextField(blank=True, default='')
    new_accounts = models.TextField(blank=True, default='')
    teller_to_teller = models.TextField(blank=True, default='')
    cash_withdrawal = models.TextField(blank=True, default='')
    adjust_denominations = models.TextField(blank=True, default='')
    cash_deposits = models.TextField(blank=True, default='')
    total_teller = models.TextField(blank=True, default='')
    accounting_entries = models.TextField(blank=True, default='')
    account_transfer = models.TextField(blank=True, default='')
    salary_payment = models.TextField(blank=True, default='')
    total_funds_transfer = models.TextField(blank=True, default='')
    data_capture = models.TextField(blank=True, default='')
    loans_deposits = models.TextField(blank=True, default='')
    loans = models.TextField(blank=True, default='')
    txn_comments = models.TextField(blank=True, default='')
    include_mismatch_crb = models.TextField(blank=True, default='')
    include_gl_summary = models.TextField(blank=True, default='')
    db_health_date = models.TextField(blank=True, default='')
    db_health_checked_by = models.TextField(blank=True, default='')
    db_health_comments = models.TextField(blank=True, default='')
    include_eee = models.TextField(blank=True, default='')
    eee_date_checked = models.TextField(blank=True, default='')
    eee_checked_by = models.TextField(blank=True, default='')
    unallocated_status = models.TextField(blank=True, default='')
    eee_comments = models.TextField(blank=True, default='')
    include_large_file = models.TextField(blank=True, default='')
    screenshot_payload = models.JSONField(default=list, blank=True)

    notes = models.TextField(blank=True)

    # Lifecycle flags for draft vs final submission
    is_completed = models.BooleanField(default=False)
    completed_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = 'vfmDigitalSystem'
        ordering = ['-created_at']
        verbose_name = 'COB report'
        verbose_name_plural = 'COB reports'

    def __str__(self):
        who = self.user.get_full_name() if self.user else str(self.id)
        return f"COB · {who} · {self.created_at.strftime('%Y-%m-%d %H:%M')}"

    def save(self, *args, **kwargs):
        user = get_current_user()
        if user and getattr(user, 'is_authenticated', False):
            if not self.pk and not getattr(self, 'created_by_id', None):
                self.created_by = user
            self.updated_by = user
        super().save(*args, **kwargs)





class UnauthorisedAmount(models.Model):
    """A single unauthorised amount found during the Pre-COB check.

    Linked to a `COBReports` submission.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    submission = models.ForeignKey(
        COBReports,
        on_delete=models.CASCADE,
        related_name='unauthorised_rows'
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='unauthorised_amounts_created',
        help_text='User who created this unauthorised amount row'
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='unauthorised_amounts_modified',
        help_text='User who last updated this unauthorised amount row'
    )
    code = models.CharField(max_length=50, help_text='Account code or "OTHER"')
    other = models.CharField(max_length=200, blank=True, help_text='Free-text when code=OTHER')
    amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = 'vfmDigitalSystem'
        ordering = ['submission', 'created_at']
        verbose_name = 'Unauthorised amount'
        verbose_name_plural = 'Unauthorised amounts'

    def display_code(self):
        return self.other if self.code == 'OTHER' and self.other else self.code

    def __str__(self):
        return f"{self.display_code()} · {self.amount}"

    def save(self, *args, **kwargs):
        user = get_current_user()
        if user and getattr(user, 'is_authenticated', False):
            if not self.pk and not getattr(self, 'created_by_id', None):
                self.created_by = user
            self.updated_by = user
        super().save(*args, **kwargs)


class COBConfig(models.Model):
    """Configurable settings for COB behaviour.

    Keeps the standard daily running time used for normal operations.
    Date-specific overrides are managed in the separate COBConfigDateOverride table.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    default_cob_time_label = models.CharField(
        max_length=32,
        default='20:00 CAT',
        help_text='Display label used for the default COB time (e.g., "20:00 CAT")'
    )
    default_cob_time = models.TimeField(
        null=True,
        blank=True,
        help_text='Optional precise default time (HH:MM). When present this is used programmatically.'
    )
    timezone_label = models.CharField(max_length=16, default='CAT')
    is_active = models.BooleanField(default=True, help_text='Use this config when active')

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cob_configs_created',
        help_text='User who created this COB config'
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cob_configs_modified',
        help_text='User who last modified this COB config'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = 'vfmDigitalSystem'
        ordering = ['-created_at']
        verbose_name = 'COB configuration'
        verbose_name_plural = 'COB configurations'

    def __str__(self):
        return f"COB config · {self.default_cob_time_label} ({'active' if self.is_active else 'inactive'})"

    def save(self, *args, **kwargs):
        user = get_current_user()
        if user and getattr(user, 'is_authenticated', False):
            if not self.pk and not getattr(self, 'created_by_id', None):
                self.created_by = user
            self.updated_by = user
        super().save(*args, **kwargs)

    @classmethod
    def get_active_config(cls):
        """Get the active default config."""
        return cls.objects.filter(is_active=True).order_by('-created_at').first()

    @classmethod
    def get_config_for_date(cls, target_date):
        """Return effective COB config for the given date.

        First checks for a date-specific active override in COBConfigDateOverride;
        if found, returns it. Otherwise returns the active default config.
        """
        # Check for date-specific override first
        try:
            override = COBConfigDateOverride.objects.filter(date=target_date, is_active=True).order_by('-updated_at').first()
        except Exception:
            override = None

        if override:
            from types import SimpleNamespace
            return SimpleNamespace(
                default_cob_time_label=override.default_cob_time_label,
                default_cob_time=override.default_cob_time,
                timezone_label=override.timezone_label,
            )

        # Fall back to default active config
        return cls.get_active_config()


class COBConfigDateOverride(models.Model):
    """A date-specific override for COB configuration.

    When present and active for a specific date, this override takes
    precedence over the default active `COBConfig`.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cob_config_date_overrides_created',
        help_text='User who created this COB config date override'
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='cob_config_date_overrides_modified',
        help_text='User who last modified this COB config date override'
    )
    date = models.DateField(help_text='Operational date this override applies to', unique=True)

    # Mirror the COBConfig fields that may be overridden for a single date
    default_cob_time_label = models.CharField(max_length=32, default='20:00 CAT')
    default_cob_time = models.TimeField(null=True, blank=True)
    timezone_label = models.CharField(max_length=16, default='CAT')

    is_active = models.BooleanField(default=True, help_text='Apply this override for the given date when active')

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = 'vfmDigitalSystem'
        ordering = ['-date']
        verbose_name = 'COB config date override'
        verbose_name_plural = 'COB config date overrides'

    def __str__(self):
        return f"COB override · {self.date} · {self.default_cob_time_label} ({'active' if self.is_active else 'inactive'})"

    def save(self, *args, **kwargs):
        # Prefer explicit values (e.g., from admin.save_model). Otherwise
        # fall back to middleware-provided current user when available.
        user = get_current_user()
        if user and getattr(user, 'is_authenticated', False):
            if not self.pk and not getattr(self, 'created_by_id', None):
                self.created_by = user
            # Always update the updated_by when a user is present
            self.updated_by = user
        super().save(*args, **kwargs)


# =========================================================
# SCHEDULE MODELS
# =========================================================
# Models for managing rotating on-call/duty schedules,
# schedule members, overrides, instances, and related auditing.


class Schedule(models.Model):
    """
    Manages rotating on-call or duty schedules.
    Supports daily, weekly, bi-weekly, monthly, and custom intervals.
    Can automatically skip weekends and holidays.
    """
    
    ROTATION_DAILY = 'daily'
    ROTATION_WEEKLY = 'weekly'
    ROTATION_BIWEEKLY = 'biweekly'
    ROTATION_MONTHLY = 'monthly'
    ROTATION_CUSTOM = 'custom'

    ROTATION_CHOICES = [
        (ROTATION_DAILY, 'Daily'),
        (ROTATION_WEEKLY, 'Weekly'),
        (ROTATION_BIWEEKLY, 'Bi-weekly'),
        (ROTATION_MONTHLY, 'Monthly'),
        (ROTATION_CUSTOM, 'Custom'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    start_date = models.DateField(help_text='Schedule start date')
    end_date = models.DateField(
        null=True,
        blank=True,
        help_text='Optional schedule end date (inclusive). Leave blank for indefinite rotations.'
    )
    rotation_type = models.CharField(
        max_length=20,
        choices=ROTATION_CHOICES,
        default=ROTATION_WEEKLY,
        help_text='Rotation frequency'
    )
    rotation_interval = models.PositiveIntegerField(
        default=1,
        help_text='Interval multiplier for custom rotations (e.g., 2 weeks = interval 2)'
    )
    is_active = models.BooleanField(default=True, help_text='Inactive schedules are not rotated')
    auto_rotate = models.BooleanField(
        default=True,
        help_text='Automatically advance to next member when rotation period ends'
    )
    skip_weekends = models.BooleanField(
        default=False,
        help_text='Skip Saturday & Sunday when rotating'
    )
    skip_holidays = models.BooleanField(
        default=False,
        help_text='Skip recognized holidays when rotating (requires holidays package)'
    )
    holiday_country = models.CharField(
        max_length=10,
        default='US',
        help_text='ISO country code for holidays (e.g., US, GB, ZA)'
    )
    eod_support_officer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='eod_support_schedules',
        help_text='Single user assigned as the EOD support officer for this schedule'
    )
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = 'vfmDigitalSystem'
        ordering = ['name']
        verbose_name = 'Schedule'
        verbose_name_plural = 'Schedules'

    def __str__(self):
        return self.name

    def clean(self):
        """Validate schedule configuration."""
        errors = {}
        
        # Validate date order
        if self.start_date and self.end_date:
            if self.end_date < self.start_date:
                errors['end_date'] = "End date must be on or after start date."
        
        # Validate holidays package requirement
        if self.skip_holidays and holidays is None:
            errors['skip_holidays'] = (
                "skip_holidays requires the 'holidays' package. "
                "Install it with: pip install holidays"
            )
        
        if errors:
            raise ValidationError(errors)

    @property
    def is_completed(self):
        """Return True when the schedule end date has already passed."""
        return self.is_completed_on()

    def is_completed_on(self, as_of_date=None):
        """Check whether the schedule has passed its end date."""
        as_of_date = as_of_date or timezone.localdate()
        return bool(self.end_date and as_of_date > self.end_date)

    def is_edit_locked(self, as_of_date=None):
        """Return True when the schedule should not accept edits."""
        return self.is_completed_on(as_of_date)

    def members(self):
        """Get all members ordered by position in rotation."""
        return self.schedule_members.order_by('order')

    def get_member_count(self):
        """Return the number of active members in this schedule."""
        return self.schedule_members.count()

    def get_current_member(self, as_of_date: date = None) -> "ScheduleMember":
        """
        Determine which member is currently on duty.
        
        Args:
            as_of_date: Check for a specific date (defaults to today)
            
        Returns:
            ScheduleMember currently on duty, or None if schedule is inactive
        """
        if not self.is_active:
            return None

        as_of_date = as_of_date or date.today()
        if as_of_date < self.start_date:
            return self.members().first()

        # If the schedule has an end date and the query date is after it,
        # there is no active current member.
        if hasattr(self, 'end_date') and self.end_date and as_of_date > self.end_date:
            return None

        members = list(self.members())
        if not members:
            return None

        # Check for active override
        override = self._get_active_override(as_of_date)
        if override:
            # Return the replacement user's member record, or the override user
            try:
                return members[0]  # Simplified; in practice, find matching member
            except IndexError:
                return members[0] if members else None

        days_elapsed = (as_of_date - self.start_date).days
        days_per_rotation = self._get_rotation_duration()
        
        current_index = (days_elapsed // days_per_rotation) % len(members)
        return members[current_index]

    def get_member_on_date(self, target_date: date) -> "ScheduleMember":
        """Get the member responsible on a specific date, including overrides."""
        override = self._get_active_override(target_date)
        if override:
            return None  # Override in effect; caller should check replacement_user

        return self.get_current_member(target_date)

    def get_next_member(self, current_member: "ScheduleMember" = None) -> "ScheduleMember":
        """Get the next member in the rotation."""
        members = list(self.members())
        if not members:
            return None

        if current_member is None:
            current_member = self.get_current_member()

        if current_member is None:
            return members[0]

        current_index = current_member.order - 1
        next_index = (current_index + 1) % len(members)
        return members[next_index]

    def get_next_rotation_date(self, from_date: date = None) -> date:
        """
        Calculate when the next rotation occurs.
        
        Args:
            from_date: Calculate from a specific date (defaults to today)
            
        Returns:
            Date when rotation to next member occurs
        """
        from_date = from_date or date.today()
        current = self.get_current_member(from_date)
        
        if current is None:
            return from_date

        days_until_rotation = self._get_rotation_duration()
        next_date = from_date + timedelta(days=days_until_rotation)
        
        # Skip weekends if configured
        if self.skip_weekends:
            while next_date.weekday() >= 5:  # 5=Saturday, 6=Sunday
                next_date += timedelta(days=1)
        
        # Skip holidays if configured
        if self.skip_holidays and holidays:
            country_holidays = holidays.country_holidays(self.holiday_country)
            while next_date in country_holidays:
                next_date += timedelta(days=1)

        # If schedule has an end_date, ensure next rotation doesn't exceed it
        if hasattr(self, 'end_date') and self.end_date:
            if next_date > self.end_date:
                return self.end_date

        return next_date

    def is_holiday(self, check_date: date) -> bool:
        """Check if a date is a recognized holiday."""
        if not self.skip_holidays or holidays is None:
            return False
        
        country_holidays = holidays.country_holidays(self.holiday_country)
        return check_date in country_holidays

    def _get_rotation_duration(self) -> int:
        """Calculate duration in days for one rotation cycle."""
        duration_map = {
            self.ROTATION_DAILY: 1,
            self.ROTATION_WEEKLY: 7,
            self.ROTATION_BIWEEKLY: 14,
            self.ROTATION_MONTHLY: 30,
        }
        
        if self.rotation_type == self.ROTATION_CUSTOM:
            # For custom, interval is in days
            return self.rotation_interval
        
        return duration_map.get(self.rotation_type, 7)

    def _get_active_override(self, check_date: date) -> "ScheduleOverride":
        """Get active override for a given date, if any."""
        return self.overrides.filter(
            is_active=True,
            start_date__lte=check_date,
            end_date__gte=check_date
        ).first()


class ScheduleMember(models.Model):
    """
    Represents a member in a rotation schedule.
    Members are ordered and each has a duration they hold the rotation.
    """
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    schedule = models.ForeignKey(
        Schedule,
        on_delete=models.CASCADE,
        related_name='schedule_members'
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='schedule_memberships'
    )
    order = models.PositiveIntegerField(
        default=1,
        help_text='Position in rotation (1 = first, 2 = second, etc.)'
    )
    duration_days = models.PositiveIntegerField(
        default=7,
        help_text='Number of days this member holds the rotation (default: 7 days)'
    )
    is_backup = models.BooleanField(
        default=False,
        help_text='Mark as backup if regular member is unavailable'
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = 'vfmDigitalSystem'
        unique_together = (('schedule', 'order'), ('schedule', 'user'))
        ordering = ['schedule', 'order']
        verbose_name = 'Schedule member'
        verbose_name_plural = 'Schedule members'

    def clean(self):
        """Validate member configuration."""
        if self.order < 1:
            raise ValidationError("Member order must be at least 1")
        if self.duration_days < 1:
            raise ValidationError("Duration must be at least 1 day")

    def __str__(self):
        return f"{self.schedule.name} — {self.user} (#{self.order})"

    def get_next_member(self):
        """Get the next member in this schedule's rotation."""
        return self.schedule.get_next_member(self)

    def delete(self, *args, **kwargs):
        """When a member is removed, regenerate instances for the schedule."""
        schedule = self.schedule
        super().delete(*args, **kwargs)
        # Regenerate instances after member is deleted
        try:
            if schedule.auto_rotate and schedule.schedule_members.exists():
                ScheduleInstance.objects.filter(schedule=schedule).delete()
                generate_schedule_instances(schedule)
        except Exception:
            pass


class ScheduleInstance(models.Model):
    """A persisted occurrence of a schedule period for audit and reference.

    Each instance represents one contiguous period in the rotation assigned
    to a specific ScheduleMember (and thus a user). Storing these makes it
    easy to audit who was scheduled on which exact dates and to link
    overrides to concrete instances without mutating the rotation.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    schedule = models.ForeignKey(
        Schedule,
        on_delete=models.CASCADE,
        related_name='instances'
    )
    member = models.ForeignKey(
        ScheduleMember,
        on_delete=models.CASCADE,
        related_name='instances'
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='schedule_instances'
    )
    start_date = models.DateField()
    end_date = models.DateField()
    period_index = models.PositiveIntegerField(default=0, help_text='Index of this period in the rotation sequence')
    rotation_type = models.CharField(max_length=20, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = 'vfmDigitalSystem'
        ordering = ['schedule', 'start_date']

    def __str__(self):
        return f"{self.schedule.name} · {self.user.get_full_name()} ({self.start_date} → {self.end_date})"


def generate_schedule_instances(schedule, horizon_days: int = 84):
    """Generate and persist ScheduleInstance rows for the given schedule.

    Args:
        schedule: Schedule instance to expand.
        horizon_days: How many days forward from schedule.start_date to generate.

    This will not duplicate existing exact-period instances and will stop at
    `schedule.end_date` if set, or after `horizon_days` from `schedule.start_date`.
    """
    members = list(schedule.schedule_members.select_related('user').order_by('order'))
    if not members:
        return 0

    limit_date = None
    if schedule.end_date:
        limit_date = schedule.end_date
    else:
        limit_date = schedule.start_date + timedelta(days=horizon_days - 1)

    created_count = 0
    current_date = schedule.start_date
    period_index = 0
    member_idx = 0

    while current_date <= limit_date:
        member = members[member_idx % len(members)]
        duration = max(1, member.duration_days)
        period_end = current_date + timedelta(days=duration - 1)
        if period_end > limit_date:
            period_end = limit_date

        # Avoid exact-duplicate instance creation
        exists = ScheduleInstance.objects.filter(
            schedule=schedule,
            member=member,
            start_date=current_date,
            end_date=period_end
        ).exists()

        if not exists:
            ScheduleInstance.objects.create(
                schedule=schedule,
                member=member,
                user=member.user,
                start_date=current_date,
                end_date=period_end,
                period_index=period_index,
                rotation_type=schedule.rotation_type,
            )
            created_count += 1

        # advance
        period_index += 1
        current_date = period_end + timedelta(days=1)
        member_idx += 1

    return created_count


class OverriddenInstance(models.Model):
    """Represents a replacement for part or all of a persisted ScheduleInstance.

    OverriddenInstance links a `ScheduleInstance` to a `ScheduleOverride` and
    records the replacement user and the exact date-range affected. Keeping
    these separate allows us to never mutate the original persisted schedule
    instances while representing overrides for display and auditing.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    schedule_instance = models.ForeignKey(
        ScheduleInstance,
        on_delete=models.CASCADE,
        related_name='overrides_segments'
    )
    override = models.ForeignKey(
        'ScheduleOverride',
        on_delete=models.CASCADE,
        related_name='overridden_segments',
        null=True,
        blank=True
    )
    replacement_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='+',
        help_text='User taking over for this instance segment'
    )
    start_date = models.DateField()
    end_date = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = 'vfmDigitalSystem'
        ordering = ['schedule_instance', 'start_date']

    def __str__(self):
        return (
            f"Overridden: {self.schedule_instance.schedule.name} · {self.replacement_user.get_full_name()} "
            f"({self.start_date} → {self.end_date})"
        )


class ScheduleOverride(models.Model):
    """
    Temporary override for a schedule member (e.g., vacation, sick leave).
    Replaces the scheduled member with a replacement for the specified period.
    """
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    schedule = models.ForeignKey(
        Schedule,
        on_delete=models.CASCADE,
        related_name='overrides'
    )
    original_member = models.ForeignKey(
        ScheduleMember,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='overrides',
        help_text='The member being overridden (leave blank for proactive overrides)'
    )
    original_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='+',
        null=True,
        blank=True,
        help_text='The user originally scheduled (for audit trail)'
    )
    replacement_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='+',
        help_text='User taking over the duty'
    )
    start_date = models.DateField()
    end_date = models.DateField()
    reason = models.CharField(
        max_length=200,
        blank=True,
        help_text='Reason for override (e.g., "Vacation", "Sick leave")'
    )
    is_active = models.BooleanField(
        default=True,
        help_text='Disable to deactivate without deleting'
    )
    # Soft-delete fields
    deleted_at = models.DateTimeField(null=True, blank=True, help_text='When this override was soft-deleted')
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='overrides_deleted',
        help_text='User who soft-deleted this override'
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        help_text='Admin who created this override'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    affected_instances = models.ManyToManyField(
        'ScheduleInstance',
        blank=True,
        related_name='overrides',
        help_text='Optional links to the persisted schedule instances that this override affects'
    )

    class Meta:
        app_label = 'vfmDigitalSystem'
        ordering = ['-start_date']
        verbose_name = 'Schedule override'
        verbose_name_plural = 'Schedule overrides'
        indexes = [
            models.Index(fields=['schedule', 'start_date', 'end_date']),
            models.Index(fields=['is_active', 'start_date']),
        ]

    def clean(self):
        """Validate override configuration."""
        if self.end_date < self.start_date:
            raise ValidationError("End date must be after start date")
        
        # Check for overlapping active overrides for same original user
        if self.is_active and self.original_user:
            overlapping = ScheduleOverride.objects.filter(
                schedule=self.schedule,
                original_user=self.original_user,
                is_active=True,
                start_date__lte=self.end_date,
                end_date__gte=self.start_date,
            ).exclude(pk=self.pk)
            
            if overlapping.exists():
                raise ValidationError(
                    f"Overlapping override exists for {self.original_user} "
                    f"during {self.start_date} to {self.end_date}"
                )

    def __str__(self):
        return (
            f"Override {self.replacement_user} for {self.schedule.name} "
            f"({self.start_date} → {self.end_date})"
        )

    @property
    def duration_days(self) -> int:
        """Calculate override duration in days."""
        return (self.end_date - self.start_date).days + 1


class ScheduleSwap(models.Model):
    """
    Audit trail for schedule instance swaps.
    Records when two instances are swapped (users exchange schedules for a period).
    """
    
    STATUS_COMPLETED = 'completed'
    STATUS_PENDING = 'pending'
    STATUS_CANCELLED = 'cancelled'
    
    STATUS_CHOICES = [
        (STATUS_COMPLETED, 'Completed'),
        (STATUS_PENDING, 'Pending'),
        (STATUS_CANCELLED, 'Cancelled'),
    ]
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    schedule = models.ForeignKey(
        Schedule,
        on_delete=models.CASCADE,
        related_name='swaps'
    )
    instance_a = models.ForeignKey(
        'ScheduleInstance',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='swaps_as_a',
        help_text='First schedule instance'
    )
    instance_b = models.ForeignKey(
        'ScheduleInstance',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='swaps_as_b',
        help_text='Second schedule instance'
    )
    user_a = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='swaps_initiated',
        help_text='User who initiated the swap'
    )
    user_b = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        help_text='User swapping with'
    )
    reason = models.TextField(
        blank=True,
        help_text='Reason for the swap'
    )
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_COMPLETED,
        help_text='Swap status'
    )
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        help_text='Admin or user who executed the swap'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        app_label = 'vfmDigitalSystem'
        ordering = ['-created_at']
        verbose_name = 'Schedule swap'
        verbose_name_plural = 'Schedule swaps'
        indexes = [
            models.Index(fields=['schedule', 'created_at']),
            models.Index(fields=['status']),
        ]
    
    def __str__(self):
        if self.instance_a and self.instance_b:
            return (
                f"Swap: {self.instance_a.user.get_full_name()} ↔ "
                f"{self.instance_b.user.get_full_name()} "
                f"({self.instance_a.start_date} – {self.instance_a.end_date})"
            )
        return f"Swap #{self.id}"
    
    def execute_swap(self):
        """
        Execute the swap by swapping users and members between the two instances.
        """
        if not self.instance_a or not self.instance_b:
            raise ValidationError("Both instances must be set to execute a swap")
        
        if self.status != self.STATUS_PENDING and self.status != self.STATUS_COMPLETED:
            raise ValidationError(f"Cannot execute swap with status {self.status}")
        
        # Swap users and members
        user_a_temp = self.instance_a.user
        member_a_temp = self.instance_a.member
        
        self.instance_a.user = self.instance_b.user
        self.instance_a.member = self.instance_b.member
        self.instance_a.save()
        
        self.instance_b.user = user_a_temp
        self.instance_b.member = member_a_temp
        self.instance_b.save()
        
        self.status = self.STATUS_COMPLETED
        self.save()
        
        return True


class ActivityLog(models.Model):
    """
    Tracks activities for the recent activity feed.
    Automatically created when schedule events occur.
    """
    
    ACTIVITY_TYPES = [
        ('schedule_created', 'Schedule Created'),
        ('schedule_updated', 'Schedule Updated'),
        ('schedule_deleted', 'Schedule Deleted'),
        ('schedule_rotated', 'Schedule Rotated'),
        ('member_added', 'Member Added'),
        ('member_removed', 'Member Removed'),
        ('override_created', 'Override Created'),
        ('override_ended', 'Override Ended'),
        ('swap_approved', 'Shift Swap Approved'),
        ('swap_requested', 'Shift Swap Requested'),
        ('schedule_paused', 'Schedule Paused'),
        ('schedule_resumed', 'Schedule Resumed'),
    ]
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    activity_type = models.CharField(max_length=50, choices=ACTIVITY_TYPES)
    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    schedule = models.ForeignKey(
        Schedule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='activities'
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='schedule_activities'
    )
    metadata = models.JSONField(
        default=dict,
        blank=True,
        help_text='Additional data about the activity'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        app_label = 'vfmDigitalSystem'
        ordering = ['-created_at']
        verbose_name = 'Activity Log'
        verbose_name_plural = 'Activity Logs'
        indexes = [
            models.Index(fields=['-created_at']),
            models.Index(fields=['activity_type', '-created_at']),
        ]
    
    def __str__(self):
        return f"{self.title} - {self.created_at.strftime('%Y-%m-%d %H:%M')}"
    
    @classmethod
    def log_schedule_created(cls, schedule, user=None):
        """Log when a schedule is created."""
        return cls.objects.create(
            activity_type='schedule_created',
            title='Schedule Created',
            description=f'"{schedule.name}" schedule created',
            schedule=schedule,
            user=user,
            metadata={'schedule_name': schedule.name, 'rotation_type': schedule.rotation_type}
        )
    
    @classmethod
    def log_override_created(cls, override, user=None):
        """Log when an override is created."""
        return cls.objects.create(
            activity_type='override_created',
            title='Override Created',
            description=f'{override.replacement_user.get_full_name()} replaces {override.original_user.get_full_name() if override.original_user else "scheduled member"} · {override.start_date.strftime("%b %d")} - {override.end_date.strftime("%d, %Y")}',
            schedule=override.schedule,
            user=user,
            metadata={
                'replacement': override.replacement_user.get_full_name(),
                'original': override.original_user.get_full_name() if override.original_user else None,
                'start_date': override.start_date.isoformat(),
                'end_date': override.end_date.isoformat(),
            }
        )
    
    @classmethod
    def log_schedule_rotated(cls, schedule, to_member, user=None):
        """Log when a schedule rotates to a new member."""
        return cls.objects.create(
            activity_type='schedule_rotated',
            title='Schedule Rotated',
            description=f'"{schedule.name}" rotated to {to_member.user.get_full_name()} · {schedule.rotation_type}',
            schedule=schedule,
            user=user,
            metadata={
                'member': to_member.user.get_full_name(),
                'rotation_type': schedule.rotation_type,
            }
        )


# =========================================================
# INCIDENT REPORT MODELS
# =========================================================
# Models for managing incident reports with financial
# and reputational impact tracking.


class IncidentReport(models.Model):
    """
    Model for storing incident reports with financial and reputational impact tracking.
    """
    
    IMPACT_HIGH = 'High'
    IMPACT_MEDIUM = 'Medium'
    IMPACT_LOW = 'Low'
    
    IMPACT_CHOICES = [
        (IMPACT_HIGH, 'High'),
        (IMPACT_MEDIUM, 'Medium'),
        (IMPACT_LOW, 'Low'),
    ]
    
    STATUS_DRAFT = 'draft'
    STATUS_SUBMITTED = 'submitted'
    STATUS_UNDER_REVIEW = 'under_review'
    STATUS_RESOLVED = 'resolved'
    
    STATUS_CHOICES = [
        (STATUS_DRAFT, 'Draft'),
        (STATUS_SUBMITTED, 'Submitted'),
        (STATUS_UNDER_REVIEW, 'Under Review'),
        (STATUS_RESOLVED, 'Resolved'),
    ]
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ir_ref_no = models.CharField(
        max_length=50,
        unique=True,
        help_text='Incident Report reference number automatically allocated by the system on submission'
    )
    report_date = models.DateField()
    branch_department = models.CharField(
        max_length=100,
        help_text='Branch or Department where incident occurred'
    )
    incident_description = models.TextField(
        help_text='Detailed description of the incident'
    )
    corrective_actions = models.TextField(
        blank=True,
        help_text='Corrective or preventive actions taken'
    )
    signature_data = models.TextField(
        blank=True,
        help_text='Base64 encoded signature image captured during submission'
    )
    evidence_image_data = models.TextField(
        blank=True,
        help_text='Base64 encoded evidence screenshot pasted or uploaded during submission'
    )
    signatory_name = models.CharField(
        max_length=150,
        blank=True,
        help_text='Name of the person signing the report'
    )
    notes = models.TextField(
        blank=True,
        help_text='Additional notes or remarks for the incident report'
    )
    
    # Financial Impact Fields
    potential_loss_local = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        help_text='Potential loss in local currency'
    )
    potential_loss_foreign = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        help_text='Potential loss in foreign currency'
    )
    actual_loss_local = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        help_text='Actual loss in local currency'
    )
    actual_loss_foreign = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        help_text='Actual loss in foreign currency'
    )
    amount_recovered_local = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        help_text='Amount recovered in local currency'
    )
    amount_recovered_foreign = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=0,
        help_text='Amount recovered in foreign currency'
    )
    
    # Reputational Risk
    reputational_risk_level = models.CharField(
        max_length=10,
        choices=IMPACT_CHOICES,
        default=IMPACT_MEDIUM,
        help_text='Level of reputational risk'
    )
    reputational_risk_description = models.TextField(
        blank=True,
        help_text='Description of reputational impact'
    )
    
    # Status and Metadata
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_DRAFT,
        help_text='Current status of the incident report'
    )
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='incident_reports',
        help_text='User who submitted the report'
    )
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    submitted_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text='Date/time when report was submitted'
    )
    is_trashed = models.BooleanField(default=False)
    trashed_at = models.DateTimeField(null=True, blank=True)
    
    class Meta:
        app_label = 'vfmDigitalSystem'
        ordering = ['-created_at']
        verbose_name = 'Incident Report'
        verbose_name_plural = 'Incident Reports'
        indexes = [
            models.Index(fields=['-created_at']),
            models.Index(fields=['status', '-created_at']),
            models.Index(fields=['is_trashed', '-created_at']),
            models.Index(fields=['report_date']),
        ]
    
    def __str__(self):
        return f"{self.ir_ref_no} - {self.branch_department} ({self.report_date})"
    
    def save(self, *args, **kwargs):
        """Auto-generate IR reference number if not provided."""
        if not self.ir_ref_no:
            # Generate reference number based on date and ID
            import uuid
            short_id = str(uuid.uuid4())[:8].upper()
            self.ir_ref_no = f"IR-{self.report_date.strftime('%Y%m%d')}-{short_id}"
        super().save(*args, **kwargs)
    
    @classmethod
    def log_swap_approved(cls, member_a, member_b, swap_date, user=None):
        """Log when a shift swap is approved."""
        return cls.objects.create(
            activity_type='swap_approved',
            title='Shift Swap Approved',
            description=f'{member_a.user.get_full_name()} ↔ {member_b.user.get_full_name()} swap approved',
            schedule=member_a.schedule,
            user=user,
            metadata={
                'member_a': member_a.user.get_full_name(),
                'member_b': member_b.user.get_full_name(),
                'swap_date': swap_date.isoformat(),
            }
        )
    
    def to_dict(self):
        """Convert to dictionary for API response."""
        return {
            'id': str(self.id),
            'activity_type': self.activity_type,
            'title': self.title,
            'description': self.description,
            'schedule': {
                'id': str(self.schedule.id),
                'name': self.schedule.name,
            } if self.schedule else None,
            'user': {
                'id': str(self.user.id),
                'full_name': self.user.get_full_name(),
            } if self.user else None,
            'created_at': self.created_at.isoformat(),
            'created_at_relative': self.get_relative_time(),
            'metadata': self.metadata,
        }
    
    def get_relative_time(self):
        """Get human-readable relative time."""
        from django.utils import timezone
        from datetime import timedelta
        
        now = timezone.now()
        diff = now - self.created_at
        
        if diff < timedelta(minutes=1):
            return 'Just now'
        elif diff < timedelta(hours=1):
            minutes = diff.seconds // 60
            return f'{minutes} minute{"s" if minutes != 1 else ""} ago'
        elif diff < timedelta(days=1):
            hours = diff.seconds // 3600
            return f'{hours} hour{"s" if hours != 1 else ""} ago'
        elif diff < timedelta(days=2):
            return 'Yesterday'
        elif diff < timedelta(days=7):
            days = diff.days
            return f'{days} day{"s" if days != 1 else ""} ago'
        else:
            return self.created_at.strftime('%b %d')

    def can_be_trashed(self):
        """Return True when this report is eligible to be moved to trash.

        Reports older than 1 day are not allowed to be trashed.
        """
        try:
            return (timezone.now() - self.created_at) <= timedelta(days=1)
        except Exception:
            return False


# Automatically generate schedule instances when a Schedule is first created.
@receiver(post_save, sender=Schedule)
def create_instances_on_schedule_save(sender, instance, created, **kwargs):
    if not created:
        return

    # Only auto-generate when auto_rotate is enabled and has members
    try:
        if getattr(instance, 'auto_rotate', True):
            # Ensure schedule has members before generating instances
            if instance.schedule_members.exists():
                try:
                    generate_schedule_instances(instance)
                except Exception:
                    # Non-fatal: do not block schedule creation if generation fails
                    pass
    except Exception:
        pass


# Regenerate schedule instances when a member is added or removed.
@receiver(post_save, sender=ScheduleMember)
def regenerate_instances_on_member_change(sender, instance, created, **kwargs):
    """
    When a ScheduleMember is added or modified, regenerate all instances for the schedule
    to ensure they include all members and reflect the current rotation.
    """
    try:
        schedule = instance.schedule
        if getattr(schedule, 'auto_rotate', True):
            # Delete existing instances and regenerate to include the new/modified member
            try:
                # Clear out old instances for this schedule and regenerate cleanly
                ScheduleInstance.objects.filter(schedule=schedule).delete()
                generate_schedule_instances(schedule)
            except Exception:
                # Non-fatal: do not block member creation
                pass
    except Exception:
        pass
