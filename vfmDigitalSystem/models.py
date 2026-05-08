import uuid
from datetime import date, timedelta
from django.conf import settings
from django.db import models
from django.utils import timezone
from django.core.exceptions import ValidationError

try:
    import holidays
except ImportError:
    holidays = None


# ---------------------------------------------------------------------------
# Schedule models
# - Schedule: defines a rotation (name, start date, rotation type)
# - ScheduleMember: ordered members in the rotation with duration (days)
# - ScheduleOverride: temporary replacement for a schedule member
# - ActivityLog: tracks activities for the recent activity feed
# ---------------------------------------------------------------------------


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
        if self.skip_holidays and holidays is None:
            raise ValidationError(
                "skip_holidays requires the 'holidays' package. "
                "Install it with: pip install holidays"
            )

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



