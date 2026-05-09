from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_http_methods
from userManagement.decorators import app_view
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.db.models import Q, Prefetch
from django.db import transaction
from datetime import datetime, timedelta, date
from .models import Schedule, ScheduleMember, ScheduleOverride, ScheduleInstance, OverriddenInstance
from .forms import ScheduleForm, ScheduleMemberForm, ScheduleOverrideForm
import json

try:
    import holidays
except ImportError:  # pragma: no cover - handled at runtime if the package is missing
    holidays = None

@app_view(
    app_slug='digital-system',
    app_name='Digital System',
    app_description='COB operations and workflows',
    icon='fas fa-chart-line',
    url_name='dashboard',
    color_from='from-blue-500',
    color_to='to-blue-600',
    order=0,
)
def dashboard(request):
    return render(request, 'vfmDigitalSystem/dashboard.html')

@login_required
def schedules(request):
    return render(request, 'vfmDigitalSystem/schedules.html')


def _resolve_schedule_coverage(schedule, start_date, end_date):
    """Resolve which scheduled member covers each day in the requested range.
    
    Properly handles variable duration_days per member by simulating the rotation
    sequence from schedule.start_date forward.
    """
    # Prefer persisted ScheduleInstance rows if they exist for this schedule
    instances = ScheduleInstance.objects.filter(
        schedule=schedule,
        start_date__lte=end_date,
        end_date__gte=start_date
    ).select_related('member', 'user').order_by('start_date')

    if instances.exists():
        # Include any explicit overridden segments, but never mutate the base
        # ScheduleInstance rows. OverriddenInstance rows will represent
        # replacements for specific sub-ranges and are displayed alongside
        # the original scheduled instance for auditing and clarity.
        overridden_qs = OverriddenInstance.objects.filter(
            schedule_instance__in=instances,
            start_date__lte=end_date,
            end_date__gte=start_date
        ).select_related('replacement_user', 'schedule_instance', 'override').order_by('start_date')

        overrides_by_instance = {}
        for o in overridden_qs:
            overrides_by_instance.setdefault(str(o.schedule_instance_id), []).append(o)

        coverage = []
        for inst in instances:
            inst_start = max(inst.start_date, start_date)
            inst_end = min(inst.end_date, end_date)
            if inst_start > inst_end:
                continue

            inst_overrides = overrides_by_instance.get(str(inst.id), [])
            if not inst_overrides:
                coverage.append({
                    'member_id': str(inst.member.id),
                    'user_id': str(inst.user.id),
                    'user_name': inst.user.get_full_name(),
                    'start_date': inst_start.isoformat(),
                    'end_date': inst_end.isoformat(),
                    'duration_days': (inst_end - inst_start).days + 1,
                    'instance_id': str(inst.id),
                    'is_override_segment': False,
                })
                continue

            # There are one or more override segments for this instance.
            cursor = inst_start
            for seg in inst_overrides:
                seg_start = max(seg.start_date, inst_start)
                seg_end = min(seg.end_date, inst_end)
                if cursor < seg_start:
                    coverage.append({
                        'member_id': str(inst.member.id),
                        'user_id': str(inst.user.id),
                        'user_name': inst.user.get_full_name(),
                        'start_date': cursor.isoformat(),
                        'end_date': (seg_start - timedelta(days=1)).isoformat(),
                        'duration_days': ((seg_start - timedelta(days=1)) - cursor).days + 1,
                        'instance_id': str(inst.id),
                        'is_override_segment': False,
                    })

                # For the overridden range, include both the original and the replacement
                coverage.append({
                    'member_id': str(inst.member.id),
                    'user_id': str(inst.user.id),
                    'user_name': inst.user.get_full_name(),
                    'start_date': seg_start.isoformat(),
                    'end_date': seg_end.isoformat(),
                    'duration_days': (seg_end - seg_start).days + 1,
                    'instance_id': str(inst.id),
                    'is_override_segment': True,
                    'override_id': str(seg.override.id) if seg.override else None,
                })

                coverage.append({
                    'member_id': str(inst.member.id),
                    'user_id': str(seg.replacement_user.id),
                    'user_name': seg.replacement_user.get_full_name(),
                    'start_date': seg_start.isoformat(),
                    'end_date': seg_end.isoformat(),
                    'duration_days': (seg_end - seg_start).days + 1,
                    'instance_id': str(inst.id),
                    'is_override_segment': True,
                    'override_id': str(seg.override.id) if seg.override else None,
                })

                cursor = seg_end + timedelta(days=1)

            if cursor <= inst_end:
                coverage.append({
                    'member_id': str(inst.member.id),
                    'user_id': str(inst.user.id),
                    'user_name': inst.user.get_full_name(),
                    'start_date': cursor.isoformat(),
                    'end_date': inst_end.isoformat(),
                    'duration_days': (inst_end - cursor).days + 1,
                    'instance_id': str(inst.id),
                    'is_override_segment': False,
                })

        return coverage

    members = list(schedule.schedule_members.select_related('user').order_by('order'))
    if not members:
        return []
    
    # Build a map of each date to the member covering it
    date_to_member = {}
    current_date = schedule.start_date
    member_index = 0
    
    # Simulate rotation until we reach end_date
    while current_date <= end_date:
        member = members[member_index % len(members)]
        duration = member.duration_days or schedule._get_rotation_duration()
        
        # This member covers current_date through current_date + duration - 1
        for day_offset in range(duration):
            day = current_date + timedelta(days=day_offset)
            if day <= end_date:
                date_to_member[day] = member
        
        # Advance to next member's start date
        current_date += timedelta(days=duration)
        member_index += 1
    
    # Now compress contiguous date ranges within the query window
    coverage = []
    current_member = None
    range_start = None
    
    for check_date in (start_date + timedelta(days=n) for n in range((end_date - start_date).days + 1)):
        member = date_to_member.get(check_date)
        
        # If no member for this date (before schedule start), skip
        if member is None:
            if current_member is not None:
                # Flush previous range
                coverage.append({
                    'member_id': str(current_member.id),
                    'user_id': str(current_member.user.id),
                    'user_name': current_member.user.get_full_name(),
                    'start_date': range_start.isoformat(),
                    'end_date': (check_date - timedelta(days=1)).isoformat(),
                    'duration_days': ((check_date - timedelta(days=1)) - range_start).days + 1,
                })
            current_member = None
            range_start = None
            continue
        
        # If member changed, flush previous range and start new one
        if current_member and member.id != current_member.id:
            coverage.append({
                'member_id': str(current_member.id),
                'user_id': str(current_member.user.id),
                'user_name': current_member.user.get_full_name(),
                'start_date': range_start.isoformat(),
                'end_date': (check_date - timedelta(days=1)).isoformat(),
                'duration_days': ((check_date - timedelta(days=1)) - range_start).days + 1,
            })
            current_member = None
            range_start = None
        
        # Start new range if needed
        if current_member is None:
            current_member = member
            range_start = check_date
    
    # Flush final range
    if current_member is not None and range_start is not None:
        coverage.append({
            'member_id': str(current_member.id),
            'user_id': str(current_member.user.id),
            'user_name': current_member.user.get_full_name(),
            'start_date': range_start.isoformat(),
            'end_date': end_date.isoformat(),
            'duration_days': (end_date - range_start).days + 1,
        })
    
    return coverage

@login_required
def get_holidays(request):
    """
    Return Malawi public holidays as JSON for the calendar.
    """
    try:
        if holidays is None:
            return JsonResponse(
                {'success': False, 'error': 'Holiday support package is not installed.'},
                status=500,
            )

        year = int(request.GET.get('year', datetime.now().year))
        country = request.GET.get('country', 'MW').upper()

        holiday_calendar = holidays.country_holidays(country, years=[year])

        holiday_events = []
        for holiday_date, holiday_name in holiday_calendar.items():
            holiday_events.append({
                'title': f'{holiday_name}',
                'start': holiday_date.isoformat(),
                'end': (holiday_date + timedelta(days=1)).isoformat(),
                'backgroundColor': '#6c757d',
                'borderColor': '#6c757d',
                'textColor': '#fff',
                'display': 'background',
                'extendedProps': {
                    'type': 'Holiday',
                    'description': holiday_name,
                    'country': country,
                    'year': year,
                }
            })

        return JsonResponse({'success': True, 'holidays': holiday_events})

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


# ========================
# SCHEDULE API ENDPOINTS
# ========================

@login_required
@require_http_methods(["GET"])
def api_schedules_list(request):
    """Fetch schedules with optional status filter and current member details."""
    try:
        status = (request.GET.get('status') or 'active').lower()

        def get_display_current_member(schedule, as_of_date):
            members = list(schedule.members())
            if not members:
                return None

            if as_of_date < schedule.start_date:
                return members[0]

            if hasattr(schedule, 'end_date') and schedule.end_date and as_of_date > schedule.end_date:
                return None

            override = schedule._get_active_override(as_of_date)
            if override:
                return members[0]

            days_elapsed = (as_of_date - schedule.start_date).days
            days_per_rotation = schedule._get_rotation_duration()
            current_index = (days_elapsed // days_per_rotation) % len(members)
            return members[current_index]

        schedules = Schedule.objects.all().prefetch_related(
            'schedule_members__user',
            'overrides'
        )

        if status == 'active':
            schedules = schedules.filter(is_active=True)
        elif status in ('inactive', 'paused'):
            schedules = schedules.filter(is_active=False)

        schedules = schedules.order_by('name')

        data = []
        today = date.today()

        for schedule in schedules:
            current_member = schedule.get_current_member(today) if schedule.is_active else get_display_current_member(schedule, today)
            next_member = schedule.get_next_member(current_member) if current_member else None
            next_rotation = schedule.get_next_rotation_date(today)
            is_completed = schedule.is_completed

            data.append({
                'id': str(schedule.id),
                'name': schedule.name,
                'description': schedule.description,
                    'start_date': schedule.start_date.isoformat(),
                    'end_date': schedule.end_date.isoformat() if getattr(schedule, 'end_date', None) else None,
                    'rotation_type': schedule.get_rotation_type_display(),
                'is_active': schedule.is_active,
                'is_completed': is_completed,
                'is_edit_locked': schedule.is_edit_locked(),
                'current_member': {
                    'id': str(current_member.id) if current_member else None,
                    'user': {
                        'id': str(current_member.user.id),
                        'username': current_member.user.username,
                        'full_name': current_member.user.get_full_name(),
                    } if current_member else None,
                    'order': current_member.order if current_member else None,
                    'duration_days': current_member.duration_days if current_member else None,
                } if current_member else None,
                'next_member': {
                    'id': str(next_member.id) if next_member else None,
                    'user': {
                        'id': str(next_member.user.id),
                        'username': next_member.user.username,
                        'full_name': next_member.user.get_full_name(),
                    } if next_member else None,
                } if next_member else None,
                'next_rotation_date': next_rotation.isoformat() if next_rotation else None,
                'member_count': schedule.get_member_count(),
            })

        return JsonResponse({'success': True, 'schedules': data})

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedule_create(request):
    """Create a new schedule with initial members."""
    try:
        data = json.loads(request.body)
        
        # Create schedule
        form = ScheduleForm(data)
        if not form.is_valid():
            return JsonResponse({
                'success': False,
                'errors': form.errors
            }, status=400)

        schedule = form.save()

        from .models import ActivityLog
        ActivityLog.log_schedule_created(schedule, user=request.user)

        # Add members if provided
        members_data = data.get('members', [])
        saved_members = 0
        for member_data in members_data:
            member_form = ScheduleMemberForm(
                member_data,
                schedule=schedule
            )
            if member_form.is_valid():
                member_form.instance.schedule = schedule
                member_form.save()
                saved_members += 1
            else:
                # Log validation errors for debugging
                import logging
                logger = logging.getLogger(__name__)
                logger.warning(f'Member form validation failed for schedule {schedule.id}: {member_form.errors}')
        
        if not saved_members and members_data:
            return JsonResponse({
                'success': False,
                'error': f'Failed to add members: no valid members could be saved. Check that all users have Digital System app access.',
                'member_errors': [str(m) for m in members_data]
            }, status=400)

        return JsonResponse({
            'success': True,
            'message': f'Schedule "{schedule.name}" created successfully',
            'schedule': {
                'id': str(schedule.id),
                'name': schedule.name,
            }
        })

    except json.JSONDecodeError:
        return JsonResponse({
            'success': False,
            'error': 'Invalid JSON format'
        }, status=400)
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET", "POST"])
def api_schedule_detail(request, schedule_id):
    """Get schedule details or update a schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)

        if request.method == 'GET':
            members = schedule.schedule_members.all().select_related('user')
            current_member = schedule.get_current_member(date.today())
            next_member = schedule.get_next_member(current_member) if current_member else None
            members_data = [{
                'id': str(m.id),
                'user': {
                    'id': str(m.user.id),
                    'username': m.user.username,
                    'full_name': m.user.get_full_name(),
                },
                'order': m.order,
                'duration_days': m.duration_days,
                'is_backup': m.is_backup,
            } for m in members]

            return JsonResponse({
                'success': True,
                'schedule': {
                    'id': str(schedule.id),
                    'name': schedule.name,
                    'description': schedule.description,
                    'start_date': schedule.start_date.isoformat(),
                    'end_date': schedule.end_date.isoformat() if getattr(schedule, 'end_date', None) else None,
                    'rotation_type': schedule.rotation_type,
                    'rotation_interval': schedule.rotation_interval,
                    'auto_rotate': schedule.auto_rotate,
                    'skip_weekends': schedule.skip_weekends,
                    'skip_holidays': schedule.skip_holidays,
                    'holiday_country': schedule.holiday_country,
                    'is_active': schedule.is_active,
                    'is_completed': schedule.is_completed,
                    'is_edit_locked': schedule.is_edit_locked(),
                    'current_member': {
                        'id': str(current_member.id),
                        'user': {
                            'id': str(current_member.user.id),
                            'username': current_member.user.username,
                            'full_name': current_member.user.get_full_name(),
                        },
                        'order': current_member.order,
                        'duration_days': current_member.duration_days,
                    } if current_member else None,
                    'next_member': {
                        'id': str(next_member.id),
                        'user': {
                            'id': str(next_member.user.id),
                            'username': next_member.user.username,
                            'full_name': next_member.user.get_full_name(),
                        },
                        'order': next_member.order,
                        'duration_days': next_member.duration_days,
                    } if next_member else None,
                    'members': members_data,
                }
            })

        elif request.method == 'POST':
            data = json.loads(request.body)

            if schedule.is_edit_locked():
                return JsonResponse({
                    'success': False,
                    'error': 'This schedule has ended and can no longer be edited.'
                }, status=400)

            form = ScheduleForm(data, instance=schedule)
            if not form.is_valid():
                return JsonResponse({
                    'success': False,
                    'errors': form.errors
                }, status=400)

            members_data = data.get('members', None)
            validated_member_forms = []

            if members_data is not None:
                if not isinstance(members_data, list) or len(members_data) == 0:
                    return JsonResponse({
                        'success': False,
                        'error': 'At least one team member is required'
                    }, status=400)

                for idx, member_data in enumerate(members_data, start=1):
                    payload = {
                        'user': member_data.get('user'),
                        'order': member_data.get('order') or idx,
                        'duration_days': member_data.get('duration_days') or 7,
                        'is_backup': bool(member_data.get('is_backup', False)),
                    }
                    member_form = ScheduleMemberForm(payload, schedule=schedule)
                    if not member_form.is_valid():
                        return JsonResponse({
                            'success': False,
                            'error': f'Invalid member at position {idx}',
                            'member_errors': member_form.errors,
                        }, status=400)
                    validated_member_forms.append(member_form)

            with transaction.atomic():
                schedule = form.save()

                if members_data is not None:
                    schedule.schedule_members.all().delete()
                    for member_form in validated_member_forms:
                        member = member_form.save(commit=False)
                        member.schedule = schedule
                        member.save()

                from .models import ActivityLog
                ActivityLog.objects.create(
                    activity_type='schedule_updated',
                    title='Schedule Updated',
                    description=f'"{schedule.name}" schedule updated',
                    schedule=schedule,
                    user=request.user,
                    metadata={
                        'schedule_name': schedule.name,
                        'member_count': schedule.get_member_count(),
                    }
                )

            return JsonResponse({
                'success': True,
                'message': 'Schedule updated successfully'
            })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedule_pause(request, schedule_id):
    """Pause (deactivate) a schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)

        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be modified.'
            }, status=400)

        if not schedule.is_active:
            return JsonResponse({
                'success': True,
                'message': f'Schedule "{schedule.name}" is already paused',
            })

        schedule.is_active = False
        schedule.save(update_fields=['is_active', 'updated_at'])

        from .models import ActivityLog
        ActivityLog.objects.create(
            activity_type='schedule_paused',
            title='Schedule Paused',
            description=f'"{schedule.name}" has been paused',
            schedule=schedule,
            user=request.user,
            metadata={'schedule_name': schedule.name}
        )

        return JsonResponse({
            'success': True,
            'message': f'Schedule "{schedule.name}" paused successfully',
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedule_resume(request, schedule_id):
    """Resume a paused schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)

        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be modified.'
            }, status=400)

        if schedule.is_active:
            return JsonResponse({
                'success': True,
                'message': f'Schedule "{schedule.name}" is already active',
            })

        schedule.is_active = True
        schedule.save(update_fields=['is_active', 'updated_at'])

        from .models import ActivityLog
        ActivityLog.objects.create(
            activity_type='schedule_resumed',
            title='Schedule Resumed',
            description=f'"{schedule.name}" has been resumed',
            schedule=schedule,
            user=request.user,
            metadata={'schedule_name': schedule.name}
        )

        return JsonResponse({
            'success': True,
            'message': f'Schedule "{schedule.name}" resumed successfully',
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST", "DELETE"])
def api_schedule_delete(request, schedule_id):
    """Delete a schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be deleted.'
            }, status=400)
        schedule_name = schedule.name

        from .models import ActivityLog
        ActivityLog.objects.create(
            activity_type='schedule_deleted',
            title='Schedule Deleted',
            description=f'"{schedule_name}" schedule deleted',
            schedule=None,
            user=request.user,
            metadata={'schedule_name': schedule_name}
        )

        schedule.delete()

        return JsonResponse({
            'success': True,
            'message': f'Schedule "{schedule_name}" deleted successfully',
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedule_member_add(request, schedule_id):
    """Add a member to a schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be edited.'
            }, status=400)
        data = json.loads(request.body)

        form = ScheduleMemberForm(data, schedule=schedule)
        if form.is_valid():
            member = form.save(commit=False)
            member.schedule = schedule
            member.save()

            return JsonResponse({
                'success': True,
                'message': f'{member.user.get_full_name()} added to schedule',
                'member': {
                    'id': str(member.id),
                    'user': {
                        'id': str(member.user.id),
                        'username': member.user.username,
                        'full_name': member.user.get_full_name(),
                    },
                    'order': member.order,
                    'duration_days': member.duration_days,
                    'is_backup': member.is_backup,
                }
            })
        else:
            return JsonResponse({
                'success': False,
                'errors': form.errors
            }, status=400)

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["DELETE", "POST"])
def api_schedule_member_remove(request, schedule_id, member_id):
    """Remove a member from a schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be edited.'
            }, status=400)
        member = get_object_or_404(ScheduleMember, id=member_id, schedule=schedule)

        user_name = member.user.get_full_name()
        member.delete()

        return JsonResponse({
            'success': True,
            'message': f'{user_name} removed from schedule'
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedule_override_create(request, schedule_id):
    """Create a temporary override for a schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be edited.'
            }, status=400)
        data = json.loads(request.body)
        data['schedule'] = schedule.id

        # If original user is not explicitly provided, derive it from the selected date range.
        if not data.get('original_user') and data.get('start_date') and data.get('end_date'):
            try:
                start_date = datetime.fromisoformat(data['start_date']).date()
                end_date = datetime.fromisoformat(data['end_date']).date()
                coverage = _resolve_schedule_coverage(schedule, start_date, end_date)
                if coverage:
                    data['original_user'] = coverage[0]['user_id']
                    data['original_member'] = coverage[0]['member_id']
            except ValueError:
                pass

        # Ensure the model instance has `schedule` set before validation so
        # model.clean() and overlap checks can reference it safely.
        form = ScheduleOverrideForm(data, instance=ScheduleOverride(schedule=schedule), schedule=schedule)
        if form.is_valid():
            override = form.save(commit=False)
            override.schedule = schedule
            override.created_by = request.user
            override.save()

            # Link to any persisted ScheduleInstance rows that overlap
            try:
                overlapping_instances = ScheduleInstance.objects.filter(
                    schedule=schedule,
                    start_date__lte=override.end_date,
                    end_date__gte=override.start_date,
                )
                if overlapping_instances.exists():
                    override.affected_instances.set(overlapping_instances)

                    # Create OverriddenInstance rows for the exact overlapping ranges
                    for inst in overlapping_instances:
                        seg_start = max(inst.start_date, override.start_date)
                        seg_end = min(inst.end_date, override.end_date)
                        if seg_start <= seg_end:
                            try:
                                OverriddenInstance.objects.create(
                                    schedule_instance=inst,
                                    override=override,
                                    replacement_user=override.replacement_user,
                                    start_date=seg_start,
                                    end_date=seg_end,
                                )
                            except Exception:
                                # Non-fatal: continue
                                pass
            except Exception:
                # Non-fatal: continue even if instance linkage fails
                pass

            duration = override.duration_days

            return JsonResponse({
                'success': True,
                'message': f'Override created: {override.replacement_user.get_full_name()} '
                          f'({duration} days)',
                'override': {
                    'id': str(override.id),
                    'replacement_user': {
                        'id': str(override.replacement_user.id),
                        'full_name': override.replacement_user.get_full_name(),
                    },
                    'start_date': override.start_date.isoformat(),
                    'end_date': override.end_date.isoformat(),
                    'reason': override.reason,
                    'is_active': override.is_active,
                    'duration_days': duration,
                }
            })
        else:
            return JsonResponse({
                'success': False,
                'errors': form.errors
            }, status=400)

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def api_schedule_override_preview(request, schedule_id):
    """Preview which scheduled users are covered by an override date range."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        start_date_raw = request.GET.get('start_date')
        end_date_raw = request.GET.get('end_date')

        if not start_date_raw or not end_date_raw:
            return JsonResponse({'success': False, 'error': 'Start and end dates are required.'}, status=400)

        try:
            start_date = datetime.fromisoformat(start_date_raw).date()
            end_date = datetime.fromisoformat(end_date_raw).date()
        except ValueError:
            return JsonResponse({'success': False, 'error': 'Invalid date format.'}, status=400)

        if end_date < start_date:
            return JsonResponse({'success': False, 'error': 'End date must be on or after start date.'}, status=400)

        coverage = _resolve_schedule_coverage(schedule, start_date, end_date)
        unique_users = []
        seen_user_ids = set()
        for item in coverage:
            if item['user_id'] in seen_user_ids:
                continue
            seen_user_ids.add(item['user_id'])
            unique_users.append({
                'user_id': item['user_id'],
                'user_name': item['user_name'],
            })

        # Compute days covered per user and choose a primary user (most days)
        days_by_user = {}
        for item in coverage:
            uid = item['user_id']
            days_by_user[uid] = days_by_user.get(uid, 0) + item.get('duration_days', 0)

        primary_user = None
        if days_by_user:
            primary_user = max(days_by_user.items(), key=lambda x: x[1])[0]

        # Attach counts to unique_users for client convenience
        for u in unique_users:
            u['covered_days'] = days_by_user.get(u['user_id'], 0)

        return JsonResponse({
            'success': True,
            'coverage': coverage,
            'users': unique_users,
            'multiple_users': len(unique_users) > 1,
            'primary_user': primary_user,
            'days_by_user': days_by_user,
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["DELETE", "POST"])
def api_schedule_override_delete(request, schedule_id, override_id):
    """Delete or deactivate an override."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be edited.'
            }, status=400)
        override = get_object_or_404(ScheduleOverride, id=override_id, schedule=schedule)

        # Delete or just mark as inactive
        action = request.GET.get('action', 'delete')  # 'delete' or 'deactivate'
        
        if action == 'deactivate':
            override.is_active = False
            override.save()
            message = 'Override deactivated'
        else:
            override.delete()
            message = 'Override deleted'

        return JsonResponse({
            'success': True,
            'message': message
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def api_active_overrides_count(request):
    """Get count of currently active schedule overrides."""
    try:
        from django.utils import timezone
        from datetime import timedelta
        
        today = timezone.now().date()
        
        # Count overrides that are active today
        active_overrides = ScheduleOverride.objects.filter(
            start_date__lte=today,
            end_date__gte=today,
            is_active=True
        ).count()
        
        return JsonResponse({
            'success': True,
            'count': active_overrides
        })
    
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_swap_request(request):
    """Request or apply a schedule-period swap between two members in the same schedule."""
    try:
        from .models import ActivityLog

        data = json.loads(request.body)
        member_a_id = data.get('member_a')
        member_b_id = data.get('member_b')
        swap_date_raw = data.get('swap_date')
        duration_days = int(data.get('duration_days') or 0)
        requires_approval = bool(data.get('requires_approval', True))

        if not member_a_id or not member_b_id:
            return JsonResponse({'success': False, 'error': 'Both User A and User B are required.'}, status=400)

        if member_a_id == member_b_id:
            return JsonResponse({'success': False, 'error': 'User A and User B must be different.'}, status=400)

        if not swap_date_raw:
            return JsonResponse({'success': False, 'error': 'Swap date is required.'}, status=400)

        try:
            swap_date = datetime.fromisoformat(swap_date_raw).date()
        except ValueError:
            return JsonResponse({'success': False, 'error': 'Invalid swap date format.'}, status=400)

        if duration_days < 1:
            return JsonResponse({'success': False, 'error': 'Duration must be at least 1 day.'}, status=400)

        if duration_days > 31:
            return JsonResponse({'success': False, 'error': 'Duration cannot exceed 31 days.'}, status=400)

        member_a = get_object_or_404(ScheduleMember.objects.select_related('user', 'schedule'), id=member_a_id)
        member_b = get_object_or_404(ScheduleMember.objects.select_related('user', 'schedule'), id=member_b_id)

        if member_a.schedule_id != member_b.schedule_id:
            return JsonResponse({
                'success': False,
                'error': 'Swap must be between members in the same schedule.'
            }, status=400)

        end_date = swap_date + timedelta(days=duration_days - 1)

        if requires_approval:
            ActivityLog.objects.create(
                activity_type='swap_requested',
                title='Shift Swap Requested',
                description=(
                    f'{member_a.user.get_full_name()} ↔ {member_b.user.get_full_name()} '
                    f'requested ({swap_date.isoformat()} to {end_date.isoformat()})'
                ),
                schedule=member_a.schedule,
                user=request.user,
                metadata={
                    'member_a_id': str(member_a.id),
                    'member_b_id': str(member_b.id),
                    'member_a_name': member_a.user.get_full_name(),
                    'member_b_name': member_b.user.get_full_name(),
                    'swap_date': swap_date.isoformat(),
                    'end_date': end_date.isoformat(),
                    'duration_days': duration_days,
                    'requires_approval': True,
                }
            )

            return JsonResponse({
                'success': True,
                'message': 'Swap request submitted and pending approval.',
            })

        # Auto-apply the schedule-period swap by creating reciprocal overrides for the same window.
        override_a = ScheduleOverride.objects.create(
            schedule=member_a.schedule,
            original_member=member_a,
            original_user=member_a.user,
            replacement_user=member_b.user,
            start_date=swap_date,
            end_date=end_date,
            reason='Shift Swap',
            is_active=True,
            created_by=request.user,
        )

        override_b = ScheduleOverride.objects.create(
            schedule=member_b.schedule,
            original_member=member_b,
            original_user=member_b.user,
            replacement_user=member_a.user,
            start_date=swap_date,
            end_date=end_date,
            reason='Shift Swap',
            is_active=True,
            created_by=request.user,
        )

        ActivityLog.log_swap_approved(member_a, member_b, swap_date, user=request.user)

        return JsonResponse({
            'success': True,
            'message': 'Shift period swap applied successfully.',
            'swap': {
                'member_a': member_a.user.get_full_name(),
                'member_b': member_b.user.get_full_name(),
                'swap_date': swap_date.isoformat(),
                'end_date': end_date.isoformat(),
                'duration_days': duration_days,
                'requires_approval': False,
                'overrides': [str(override_a.id), str(override_b.id)],
            }
        })

    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'error': 'Invalid JSON format'}, status=400)
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def api_schedule_rotation_preview(request, schedule_id):
    """Get upcoming rotation schedule for the next 90 days."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
        
        if not schedule.is_active:
            return JsonResponse({
                'success': False,
                'error': 'Schedule is inactive'
            }, status=400)

        rotation_preview = []
        start_date = date.today()
        end_date = start_date + timedelta(days=90)

        current_date = start_date
        while current_date <= end_date:
            member = schedule.get_current_member(current_date)
            
            # Check for override
            override = schedule._get_active_override(current_date)
            if override:
                replacement = override.replacement_user
                rotation_preview.append({
                    'date': current_date.isoformat(),
                    'user': replacement.get_full_name(),
                    'type': 'override',
                    'is_holiday': schedule.is_holiday(current_date),
                })
            elif member:
                rotation_preview.append({
                    'date': current_date.isoformat(),
                    'user': member.user.get_full_name(),
                    'type': 'regular',
                    'is_holiday': schedule.is_holiday(current_date),
                })

            current_date += timedelta(days=1)

        return JsonResponse({
            'success': True,
            'preview': rotation_preview
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedule_rotate_now(request, schedule_id):
    """Manually trigger rotation to the next member."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)

        if schedule.is_edit_locked():
            return JsonResponse({
                'success': False,
                'error': 'This schedule has ended and can no longer be modified.'
            }, status=400)
        
        current = schedule.get_current_member()
        next_member = schedule.get_next_member(current)

        if not next_member:
            return JsonResponse({
                'success': False,
                'error': 'No next member available'
            }, status=400)

        return JsonResponse({
            'success': True,
            'message': f'Rotation to {next_member.user.get_full_name()} triggered',
            'next_member': {
                'id': str(next_member.id),
                'full_name': next_member.user.get_full_name(),
            }
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def api_users(request):
    """Fetch users who have access to the Digital System app or have staff permissions."""
    try:
        from userManagement.models import User
        from userManagement.modelsComponents.app import App
        
        # Get the Digital System app
        digital_system_app = App.objects.filter(slug='digital-system').first()
        
        if digital_system_app:
            # Get users assigned to the Digital System app directly or via roles, and are active
            users = User.objects.filter(
                Q(apps=digital_system_app) | Q(roles__apps=digital_system_app) | Q(is_staff=True),
                is_active=True
            ).distinct().order_by('first_name', 'last_name').values(
                'id', 'first_name', 'last_name', 'username', 'email'
            )
        else:
            # If app doesn't exist, return all active staff users (fallback)
            users = User.objects.filter(is_active=True).order_by(
                'first_name', 'last_name'
            ).values('id', 'first_name', 'last_name', 'username', 'email')

        data = [
            {
                'id': str(user['id']),
                'first_name': user['first_name'],
                'last_name': user['last_name'],
                'username': user['username'],
                'email': user.get('email', ''),
                'full_name': f"{user['first_name']} {user['last_name']}",
            }
            for user in users
        ]

        return JsonResponse({
            'success': True,
            'users': data,
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def api_activity_log(request):
    """Fetch recent activity logs for the activity feed."""
    try:
        from .models import ActivityLog
        from django.utils import timezone
        from datetime import timedelta
        
        # Restrict to the last 24 hours by default.
        hours = int(request.GET.get('hours', 24))
        hours = max(1, min(hours, 72))
        cutoff = timezone.now() - timedelta(hours=hours)
        
        # Fetch recent activities
        activities = ActivityLog.objects.select_related(
            'schedule', 'user'
        ).filter(created_at__gte=cutoff).order_by('-created_at')
        
        data = [activity.to_dict() for activity in activities]
        
        return JsonResponse({
            'success': True,
            'activities': data,
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["GET"])
def api_calendar_events(request):
    """Fetch calendar events from all active schedules."""
    try:
        from datetime import datetime, timedelta
        
        # Get date range from query params
        start_date_str = request.GET.get('start')
        end_date_str = request.GET.get('end')
        
        if start_date_str:
            start_date = datetime.fromisoformat(start_date_str).date()
        else:
            start_date = date.today() - timedelta(days=30)
            
        if end_date_str:
            end_date = datetime.fromisoformat(end_date_str).date()
        else:
            end_date = start_date + timedelta(days=90)
        
        # Get all active schedules
        schedules = Schedule.objects.filter(is_active=True).prefetch_related(
            'schedule_members__user',
            'overrides'
        )
        
        events = []
        color_map = {
            'daily': '#E66239',
            'weekly': '#198754',
            'biweekly': '#0dcaf0',
            'monthly': '#6f42c1',
            'custom': '#fd7e14',
        }

        for schedule in schedules:
            instances = list(
                ScheduleInstance.objects.filter(
                    schedule=schedule,
                    start_date__lte=end_date,
                    end_date__gte=start_date,
                ).select_related('member', 'user').order_by('start_date', 'period_index')
            )
            if not instances:
                continue

            overridden_segments = list(
                OverriddenInstance.objects.filter(
                    schedule_instance__schedule=schedule,
                    start_date__lte=end_date,
                    end_date__gte=start_date,
                ).select_related('schedule_instance', 'replacement_user', 'override').order_by('start_date', 'created_at')
            )

            overrides_by_instance = {}
            for segment in overridden_segments:
                overrides_by_instance.setdefault(str(segment.schedule_instance_id), []).append(segment)

            for instance in instances:
                instance_start = max(instance.start_date, start_date)
                instance_end = min(instance.end_date, end_date)
                if instance_start > instance_end:
                    continue

                rotation_key = (instance.rotation_type or schedule.rotation_type or '').lower()
                if rotation_key not in color_map:
                    display_key = schedule.get_rotation_type_display().lower() if hasattr(schedule, 'get_rotation_type_display') else ''
                    display_key = ''.join(c for c in display_key if c.isalnum())
                    if display_key in color_map:
                        rotation_key = display_key
                    else:
                        rotation_key = ''.join(c for c in rotation_key if c.isalnum())

                try:
                    import hashlib

                    def hsl_to_hex(h, s, l):
                        s /= 100.0
                        l /= 100.0
                        c = (1 - abs(2 * l - 1)) * s
                        x = c * (1 - abs((h / 60.0) % 2 - 1))
                        m = l - c / 2.0
                        if h < 60:
                            r1, g1, b1 = c, x, 0
                        elif h < 120:
                            r1, g1, b1 = x, c, 0
                        elif h < 180:
                            r1, g1, b1 = 0, c, x
                        elif h < 240:
                            r1, g1, b1 = 0, x, c
                        elif h < 300:
                            r1, g1, b1 = x, 0, c
                        else:
                            r1, g1, b1 = c, 0, x
                        r = int((r1 + m) * 255)
                        g = int((g1 + m) * 255)
                        b = int((b1 + m) * 255)
                        return '#{:02x}{:02x}{:02x}'.format(r, g, b)

                    digest = hashlib.md5(str(instance.user_id).encode('utf-8')).hexdigest()
                    hue = int(digest[:8], 16) % 360
                    base_color = hsl_to_hex(hue, 65, 48)
                except Exception:
                    base_color = color_map.get(rotation_key, '#E66239')

                instance_segments = overrides_by_instance.get(str(instance.id), [])
                if not instance_segments:
                    events.append({
                        'id': f'schedule_instance_{instance.id}',
                        'title': instance.user.get_full_name(),
                        'start': instance_start.isoformat(),
                        'end': (instance_end + timedelta(days=1)).isoformat(),
                        'backgroundColor': base_color,
                        'borderColor': base_color,
                        'textColor': '#fff',
                        'extendedProps': {
                            'operator': instance.user.get_full_name(),
                            'role': f'#{instance.member.order} in rotation',
                            'type': 'COB',
                            'status': 'Scheduled',
                            'schedule': schedule.name,
                            'duration': instance.member.duration_days,
                            'instance_id': str(instance.id),
                        }
                    })
                    continue

                cursor = instance_start
                for segment in instance_segments:
                    seg_start = max(segment.start_date, instance_start)
                    seg_end = min(segment.end_date, instance_end)
                    if seg_start > seg_end:
                        continue

                    if cursor < seg_start:
                        events.append({
                            'id': f'schedule_instance_{instance.id}_{cursor.isoformat()}',
                            'title': instance.user.get_full_name(),
                            'start': cursor.isoformat(),
                            'end': seg_start.isoformat(),
                            'backgroundColor': base_color,
                            'borderColor': base_color,
                            'textColor': '#fff',
                            'extendedProps': {
                                'operator': instance.user.get_full_name(),
                                'role': f'#{instance.member.order} in rotation',
                                'type': 'COB',
                                'status': 'Scheduled',
                                'schedule': schedule.name,
                                'duration': instance.member.duration_days,
                                'instance_id': str(instance.id),
                            }
                        })

                    original_user = instance.user
                    events.append({
                        'id': f'override_covered_{segment.id}',
                        'title': f'{original_user.get_full_name()} (Covered)',
                        'start': seg_start.isoformat(),
                        'end': (seg_end + timedelta(days=1)).isoformat(),
                        'backgroundColor': '#e9ecef',
                        'borderColor': '#adb5bd',
                        'textColor': '#6c757d',
                        'extendedProps': {
                            'operator': original_user.get_full_name(),
                            'role': 'Originally Scheduled',
                            'type': 'Covered by Override',
                            'status': 'Covered',
                            'schedule': schedule.name,
                            'covered_by': segment.replacement_user.get_full_name(),
                            'instance_id': str(instance.id),
                            'override_id': str(segment.override.id) if segment.override else None,
                        }
                    })

                    events.append({
                        'id': f'override_{segment.id}',
                        'title': f'{segment.replacement_user.get_full_name()} (Override)',
                        'start': seg_start.isoformat(),
                        'end': (seg_end + timedelta(days=1)).isoformat(),
                        'backgroundColor': '#ffc107',
                        'borderColor': '#d4a500',
                        'textColor': '#212529',
                        'extendedProps': {
                            'operator': segment.replacement_user.get_full_name(),
                            'role': 'Override Replacement',
                            'type': 'Temporary Override',
                            'status': 'Active',
                            'schedule': schedule.name,
                            'covering_for': original_user.get_full_name(),
                            'instance_id': str(instance.id),
                            'override_id': str(segment.override.id) if segment.override else None,
                        }
                    })

                    cursor = seg_end + timedelta(days=1)

                if cursor <= instance_end:
                    events.append({
                        'id': f'schedule_instance_{instance.id}_{cursor.isoformat()}',
                        'title': instance.user.get_full_name(),
                        'start': cursor.isoformat(),
                        'end': (instance_end + timedelta(days=1)).isoformat(),
                        'backgroundColor': base_color,
                        'borderColor': base_color,
                        'textColor': '#fff',
                        'extendedProps': {
                            'operator': instance.user.get_full_name(),
                            'role': f'#{instance.member.order} in rotation',
                            'type': 'COB',
                            'status': 'Scheduled',
                            'schedule': schedule.name,
                            'duration': instance.member.duration_days,
                            'instance_id': str(instance.id),
                        }
                    })
        
        # Also add holidays if requested
        if request.GET.get('include_holidays', 'false').lower() == 'true':
            try:
                import holidays as holidays_lib
                if holidays_lib:
                    country = request.GET.get('holiday_country', 'MW').upper()
                    # Get all years covered in the date range
                    years_to_check = set(range(start_date.year, end_date.year + 1))
                    
                    holiday_calendar = holidays_lib.country_holidays(country, years=list(years_to_check))
                    
                    for holiday_date, holiday_name in holiday_calendar.items():
                        if start_date <= holiday_date <= end_date:
                            events.append({
                                'id': f'holiday_{holiday_date}',
                                'title': holiday_name,
                                'start': holiday_date.isoformat(),
                                'end': (holiday_date + timedelta(days=1)).isoformat(),
                                'backgroundColor': '#6c757d',
                                'borderColor': '#5a6268',
                                'textColor': '#fff',
                                'extendedProps': {
                                    'type': 'Holiday',
                                    'description': holiday_name,
                                    'country': country,
                                }
                            })
            except Exception as e:
                print(f'Error loading holidays: {e}')
                pass
        
        return JsonResponse({
            'success': True,
            'events': events,
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)
