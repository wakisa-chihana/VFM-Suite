from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from userManagement.models import User
from .models import Schedule, ScheduleMember, ScheduleOverride, IncidentReport


class ScheduleForm(forms.ModelForm):
    """Form for creating and editing schedules."""
    
    class Meta:
        model = Schedule
        fields = [
            'name', 'description', 'start_date', 'rotation_type',
            'end_date',
            'rotation_interval', 'auto_rotate', 'skip_weekends',
            'skip_holidays', 'holiday_country', 'eod_support_officer', 'is_active'
        ]
        widgets = {
            'name': forms.TextInput(attrs={
                'class': 'form-control form-control-sm small',
                'placeholder': 'e.g., Evening COB Duty',
                'required': True,
            }),
            'description': forms.Textarea(attrs={
                'class': 'form-control form-control-sm small',
                'rows': 2,
                'placeholder': 'Optional description of the schedule',
            }),
            'start_date': forms.DateInput(attrs={
                'class': 'form-control form-control-sm small',
                'type': 'date',
                'required': True,
            }),
            'end_date': forms.DateInput(attrs={
                'class': 'form-control form-control-sm small',
                'type': 'date',
                'required': True,
            }),
            'rotation_type': forms.Select(attrs={
                'class': 'form-select form-select-sm small',
                'id': 'modalRotationType',
                'required': True,
            }),
            'rotation_interval': forms.NumberInput(attrs={
                'class': 'form-control form-control-sm small',
                'min': 1,
                'value': 1,
                'id': 'customDaysInput',
            }),
            'auto_rotate': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
            'skip_weekends': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
            'skip_holidays': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
            'holiday_country': forms.TextInput(attrs={
                'class': 'form-control form-control-sm small',
                'placeholder': 'e.g., US, GB, ZA',
                'maxlength': 10,
            }),
            'eod_support_officer': forms.Select(attrs={
                'class': 'form-select form-select-sm small',
            }),
            'is_active': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
        }

    def clean_name(self):
        name = self.cleaned_data.get('name')
        if not name or not name.strip():
            raise ValidationError("Schedule name is required")
        return name.strip()

    def clean(self):
        cleaned_data = super().clean()
        rotation_type = cleaned_data.get('rotation_type')
        rotation_interval = cleaned_data.get('rotation_interval')
        start_date = cleaned_data.get('start_date')
        end_date = cleaned_data.get('end_date')
        
        errors = {}
        
        # For custom rotation type, rotation_interval is required
        if rotation_type == 'custom' and not rotation_interval:
            errors['rotation_interval'] = "Rotation interval is required for custom rotation type."
        
        if not end_date:
            errors['end_date'] = "End date is required."

        # Validate date order: start_date must not be after end_date
        if start_date and end_date:
            if end_date < start_date:
                errors['end_date'] = "End date must be on or after the start date."
                if 'start_date' not in errors:
                    errors['start_date'] = "Start date must be on or before the end date."
        
        if errors:
            raise ValidationError(errors)

        return cleaned_data
    
    def clean_rotation_interval(self):
        interval = self.cleaned_data.get('rotation_interval')
        if interval and interval < 1:
            raise ValidationError("Rotation interval must be at least 1")
        return interval or 1  # Default to 1 if not specified


class ScheduleMemberForm(forms.ModelForm):
    """Form for adding members to a schedule."""
    
    user = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True),
        widget=forms.Select(attrs={
            'class': 'form-select form-select-sm small',
            'required': True,
        }),
        help_text="Only active users with system access are available"
    )

    class Meta:
        model = ScheduleMember
        fields = ['user', 'order', 'duration_days', 'is_backup']
        widgets = {
            'order': forms.NumberInput(attrs={
                'class': 'form-control form-control-sm small',
                'min': 1,
                'required': True,
            }),
            'duration_days': forms.NumberInput(attrs={
                'class': 'form-control form-control-sm small',
                'min': 1,
                'value': 7,
                'required': True,
            }),
            'is_backup': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
        }

    def __init__(self, *args, schedule=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.schedule = schedule
        
        # Get the Digital System app for filtering
        from userManagement.modelsComponents.app import App
        digital_system_app = App.objects.filter(slug='digital-system').first()
        
        # Filter users to only show those with Digital System app access or staff
        # Must match the api_users endpoint filter for consistency
        if digital_system_app:
            user_queryset = User.objects.filter(
                Q(apps=digital_system_app) | Q(roles__apps=digital_system_app) | Q(is_staff=True),
                is_active=True
            )

            # Preserve editability for members that already belong to this schedule,
            # even if their current app access was later removed.
            if self.schedule:
                user_queryset = user_queryset | User.objects.filter(
                    schedule_memberships__schedule=self.schedule,
                )

            self.fields['user'].queryset = user_queryset.distinct()
        else:
            # Fallback: show all active users if app doesn't exist
            self.fields['user'].queryset = User.objects.filter(is_active=True).distinct()

    def clean(self):
        cleaned_data = super().clean()
        user = cleaned_data.get('user')
        order = cleaned_data.get('order')

        if order and order < 1:
            raise ValidationError("Member order must be at least 1")

        # Check for duplicate user in same schedule
        if self.schedule and user:
            # Get the instance pk safely (None if creating new instance)
            instance_pk = getattr(self.instance, 'pk', None)
            queryset = ScheduleMember.objects.filter(
                schedule=self.schedule,
                user=user
            )
            if instance_pk:
                queryset = queryset.exclude(pk=instance_pk)
            if queryset.exists():
                raise ValidationError(
                    f"{user} is already a member of this schedule"
                )

        return cleaned_data


class ScheduleOverrideForm(forms.ModelForm):
    """Form for creating temporary schedule overrides."""
    
    original_member = forms.ModelChoiceField(
        queryset=ScheduleMember.objects.all(),
        required=False,
        widget=forms.Select(attrs={
            'class': 'form-select form-select-sm small',
        }),
        help_text="Leave blank for proactive overrides"
    )
    
    replacement_user = forms.ModelChoiceField(
        queryset=User.objects.filter(is_active=True),
        widget=forms.Select(attrs={
            'class': 'form-select form-select-sm small',
            'required': True,
        }),
        help_text="User taking over the duty"
    )

    class Meta:
        model = ScheduleOverride
        fields = [
            'original_member', 'original_user', 'replacement_user',
            'start_date', 'end_date', 'reason', 'is_active'
        ]
        widgets = {
            'original_user': forms.Select(attrs={
                'class': 'form-select form-select-sm small',
            }),
            'start_date': forms.DateInput(attrs={
                'class': 'form-control form-control-sm small',
                'type': 'date',
                'required': True,
            }),
            'end_date': forms.DateInput(attrs={
                'class': 'form-control form-control-sm small',
                'type': 'date',
                'required': True,
            }),
            'reason': forms.Select(attrs={
                'class': 'form-select form-select-sm small',
            }),
            'is_active': forms.CheckboxInput(attrs={
                'class': 'form-check-input',
            }),
        }

    def __init__(self, *args, schedule=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.schedule = schedule
        
        if schedule:
            # Filter members to only those in this schedule
            self.fields['original_member'].queryset = ScheduleMember.objects.filter(
                schedule=schedule
            ).select_related('user')
            
            # Filter users to only those with system access
            self.fields['replacement_user'].queryset = User.objects.filter(
                Q(is_active=True) & (Q(user_roles__isnull=False) | Q(apps__isnull=False))
            ).distinct()

    def clean(self):
        cleaned_data = super().clean()
        start_date = cleaned_data.get('start_date')
        end_date = cleaned_data.get('end_date')
        is_active = cleaned_data.get('is_active', True)
        original_user = cleaned_data.get('original_user')

        # Validate date range
        if start_date and end_date:
            if end_date < start_date:
                raise ValidationError(
                    "End date must be after or equal to start date"
                )

        # Check for overlapping active overrides
        if is_active and self.schedule and original_user:
            instance_pk = getattr(self.instance, 'pk', None)
            overlapping = ScheduleOverride.objects.filter(
                schedule=self.schedule,
                original_user=original_user,
                is_active=True,
                start_date__lte=end_date,
                end_date__gte=start_date,
            )
            if instance_pk:
                overlapping = overlapping.exclude(pk=instance_pk)

            if overlapping.exists():
                raise ValidationError(
                    {
                        '__all__': (
                            f"Overlapping active override exists for {original_user}. "
                            f"Please adjust the dates or deactivate the existing override."
                        )
                    }
                )

        # Return the cleaned data for further processing
        return cleaned_data
        


class IncidentReportForm(forms.ModelForm):
    """Form for creating and editing incident reports."""

    signature_data = forms.CharField(
        required=True,
        widget=forms.HiddenInput(attrs={'id': 'id_signature_data'}),
        error_messages={'required': 'Signature is required before submitting the report.'}
    )
    
    class Meta:
        model = IncidentReport
        fields = [
            'report_date', 'branch_department', 'incident_description',
            'corrective_actions', 'potential_loss_local', 'potential_loss_foreign',
            'actual_loss_local', 'actual_loss_foreign', 'amount_recovered_local',
            'amount_recovered_foreign', 'reputational_risk_level',
            'signature_data',
            'evidence_image_data',
            'notes',
            'reputational_risk_description'
        ]
        widgets = {
            'report_date': forms.DateInput(attrs={
                'class': 'form-control form-control-sm',
                'type': 'date',
                'required': True,
            }),
            'branch_department': forms.Select(attrs={
                'class': 'form-select form-select-sm',
                'required': True,
            }),
            'incident_description': forms.Textarea(attrs={
                'class': 'form-control form-control-sm',
                'rows': 6,
                'placeholder': 'Include date/time incident occurred or was discovered',
                'required': True,
            }),
            'corrective_actions': forms.Textarea(attrs={
                'class': 'form-control form-control-sm',
                'rows': 6,
                'placeholder': 'Describe corrective or preventive actions taken',
            }),
            'potential_loss_local': forms.NumberInput(attrs={
                'class': 'form-control form-control-sm',
                'step': '0.01',
                'placeholder': '0.00',
            }),
            'potential_loss_foreign': forms.NumberInput(attrs={
                'class': 'form-control form-control-sm',
                'step': '0.01',
                'placeholder': '0.00',
            }),
            'actual_loss_local': forms.NumberInput(attrs={
                'class': 'form-control form-control-sm',
                'step': '0.01',
                'placeholder': '0.00',
            }),
            'actual_loss_foreign': forms.NumberInput(attrs={
                'class': 'form-control form-control-sm',
                'step': '0.01',
                'placeholder': '0.00',
            }),
            'amount_recovered_local': forms.NumberInput(attrs={
                'class': 'form-control form-control-sm',
                'step': '0.01',
                'placeholder': '0.00',
            }),
            'amount_recovered_foreign': forms.NumberInput(attrs={
                'class': 'form-control form-control-sm',
                'step': '0.01',
                'placeholder': '0.00',
            }),
            'reputational_risk_level': forms.Select(attrs={
                'class': 'form-select form-select-sm',
                'required': True,
            }),
            'reputational_risk_description': forms.Textarea(attrs={
                'class': 'form-control form-control-sm',
                'rows': 4,
                'placeholder': 'Describe the reputational impact',
            }),
            'signature_data': forms.HiddenInput(attrs={'id': 'id_signature_data'}),
            'evidence_image_data': forms.HiddenInput(attrs={'id': 'id_evidence_image_data'}),
            'notes': forms.Textarea(attrs={
                'class': 'form-control form-control-sm',
                'rows': 3,
                'placeholder': 'Add any supporting notes or remarks',
            }),
        }
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Customize branch/department field to use a Select widget with predefined choices
        self.fields['branch_department'] = forms.ChoiceField(
            choices=[
                ('', '-- Select Branch / Department --'),
                ('ICT', 'ICT'),
                ('Finance', 'Finance'),
                ('Operations', 'Operations'),
                ('Risk Management', 'Risk Management'),
                ('HR', 'Human Resources'),
                ('Legal', 'Legal'),
                ('Compliance', 'Compliance'),
                ('Other', 'Other'),
            ],
            widget=forms.Select(attrs={
                'class': 'form-select form-select-sm',
                'required': True,
            })
        )
    
    def clean(self):
        cleaned_data = super().clean()
        report_date = cleaned_data.get('report_date')
        incident_description = cleaned_data.get('incident_description')
        signature_data = cleaned_data.get('signature_data')
        
        if not report_date:
            raise ValidationError("Report date is required")
        
        if not incident_description or not incident_description.strip():
            raise ValidationError("Incident description is required")

        if not signature_data:
            raise ValidationError("Signature is required before submitting the report")

        if not str(signature_data).startswith('data:image/'):
            raise ValidationError("Invalid signature format. Please re-add your signature.")
        
        return cleaned_data


class BulkScheduleMemberForm(forms.Form):
    """Form for bulk adding multiple members to a schedule."""
    
    members = forms.CharField(
        widget=forms.Textarea(attrs={
            'class': 'form-control form-control-sm small',
            'rows': 8,
            'placeholder': 'username,order,duration_days,is_backup\nmichael_chen,1,7,false\nsarah_johnson,2,7,false',
            'required': True,
        }),
        help_text="CSV format: username, order, duration_days (optional), is_backup (optional)"
    )

    def clean_members(self):
        members_text = self.cleaned_data.get('members', '').strip()
        if not members_text:
            raise ValidationError("Members list cannot be empty")
        return members_text
