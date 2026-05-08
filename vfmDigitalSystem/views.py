from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_http_methods
from userManagement.decorators import app_view
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.db.models import Q, Prefetch
from datetime import datetime, timedelta, date
from .models import Schedule, ScheduleMember, ScheduleOverride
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
    """Fetch all active schedules with their current member."""
    try:
        schedules = Schedule.objects.filter(
            is_active=True
        ).prefetch_related(
            'schedule_members__user',
            'overrides'
        ).order_by('name')

        data = []
        today = date.today()

        for schedule in schedules:
            current_member = schedule.get_current_member(today)
            next_member = schedule.get_next_member(current_member) if current_member else None
            next_rotation = schedule.get_next_rotation_date(today)

            data.append({
                'id': str(schedule.id),
                'name': schedule.name,
                'description': schedule.description,
                    'start_date': schedule.start_date.isoformat(),
                    'end_date': schedule.end_date.isoformat() if getattr(schedule, 'end_date', None) else None,
                    'rotation_type': schedule.get_rotation_type_display(),
                'is_active': schedule.is_active,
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
                    'members': members_data,
                }
            })

        elif request.method == 'POST':
            data = json.loads(request.body)
            form = ScheduleForm(data, instance=schedule)
            if form.is_valid():
                schedule = form.save()
                return JsonResponse({
                    'success': True,
                    'message': 'Schedule updated successfully'
                })
            else:
                return JsonResponse({
                    'success': False,
                    'errors': form.errors
                }, status=400)

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_http_methods(["POST"])
def api_schedule_member_add(request, schedule_id):
    """Add a member to a schedule."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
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
        data = json.loads(request.body)
        data['schedule'] = schedule.id

        form = ScheduleOverrideForm(data, schedule=schedule)
        if form.is_valid():
            override = form.save(commit=False)
            override.schedule = schedule
            override.created_by = request.user
            override.save()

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
@require_http_methods(["DELETE", "POST"])
def api_schedule_override_delete(request, schedule_id, override_id):
    """Delete or deactivate an override."""
    try:
        schedule = get_object_or_404(Schedule, id=schedule_id)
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
@require_http_methods(["POST"])
def api_swap_request(request):
    """Request or apply a temporary COB swap between two schedule members."""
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

        # Auto-apply swap by creating reciprocal temporary overrides.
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
            'message': 'Shift swap applied successfully.',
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
        
        # Get the number of activities to return (default 10)
        limit = int(request.GET.get('limit', 10))
        limit = min(limit, 50)  # Cap at 50
        
        # Fetch recent activities
        activities = ActivityLog.objects.select_related(
            'schedule', 'user'
        ).order_by('-created_at')[:limit]
        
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

        # Palette used to assign a stable, per-user color so each person
        # is visually distinct across schedules. Deterministic selection
        # uses md5(user_id) to index into the palette.
        user_color_palette = [
            '#E66239', '#198754', '#0dcaf0', '#6f42c1', '#fd7e14',
            '#20c997', '#0d6efd', '#6610f2', '#6c757d'
        ]
        
        for schedule in schedules:
            members = list(schedule.schedule_members.select_related('user').order_by('order'))
            if not members:
                continue

            # Respect schedule bounds.
            schedule_start = schedule.start_date
            schedule_end = getattr(schedule, 'end_date', None) or end_date

            # Generate events for this schedule
            current_date = max(schedule_start, start_date)
            member_index = 0

            while current_date <= min(end_date, schedule_end):
                member = members[member_index % len(members)]
                
                # Check for override on this date
                override = schedule._get_active_override(current_date)
                
                if override:
                    # Override event
                    events.append({
                        'id': f'override_{override.id}_{current_date}',
                        'title': f'{override.replacement_user.get_full_name()} (Override)',
                        'start': current_date.isoformat(),
                        'end': (current_date + timedelta(days=1)).isoformat(),
                        'backgroundColor': '#ffc107',
                        'borderColor': '#d4a500',
                        'textColor': '#212529',
                        'extendedProps': {
                            'operator': override.replacement_user.get_full_name(),
                            'role': 'Override Replacement',
                            'type': 'Temporary Override',
                            'status': 'Active',
                            'schedule': schedule.name,
                        }
                    })
                    current_date += timedelta(days=1)
                    continue
                
                # Regular schedule event
                duration = member.duration_days or schedule._get_rotation_duration()
                event_end = current_date + timedelta(days=duration)
                
                # Only add if the event overlaps with our date range
                if event_end > start_date:
                    # Normalize rotation_type to a key we expect in color_map.
                    # Some DB values or legacy records may contain display labels
                    # (e.g. 'Weekly', 'Bi-weekly') so try several fallbacks.
                    rotation_key = (schedule.rotation_type or '').lower()
                    if rotation_key not in color_map:
                        # Try normalized display label (remove non-alphanumeric)
                        display_key = schedule.get_rotation_type_display().lower() if hasattr(schedule, 'get_rotation_type_display') else ''
                        display_key = ''.join(c for c in display_key if c.isalnum())
                        if display_key in color_map:
                            rotation_key = display_key
                        else:
                            # Try removing hyphens/underscores from stored value
                            alt_key = ''.join(c for c in rotation_key if c.isalnum())
                            if alt_key in color_map:
                                rotation_key = alt_key

                    # Choose a stable color per user (distinct per person).
                    try:
                        # Deterministically generate a visually distinct color per user
                        # by hashing the user id to a hue value and converting HSL->hex.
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

                        uid = str(member.user.id)
                        digest = hashlib.md5(uid.encode('utf-8')).hexdigest()
                        # Use part of the digest to get a stable integer, map to hue 0-359
                        hue = int(digest[:8], 16) % 360
                        # Use moderate saturation/lightness for good contrast
                        color = hsl_to_hex(hue, 65, 48)
                    except Exception:
                        # Fallback to schedule-based color if anything fails
                        color = color_map.get(rotation_key, '#E66239')
                    events.append({
                        'id': f'schedule_{schedule.id}_{member.id}_{current_date}',
                        'title': member.user.get_full_name(),
                        'start': current_date.isoformat(),
                        'end': min(event_end, schedule_end + timedelta(days=1), end_date + timedelta(days=1)).isoformat(),
                        'backgroundColor': color,
                        'borderColor': color,
                        'textColor': '#fff',
                        'extendedProps': {
                            'operator': member.user.get_full_name(),
                            'role': f'#{member.order} in rotation',
                            'type': 'COB',
                            'status': 'Scheduled',
                            'schedule': schedule.name,
                            'duration': duration,
                        }
                    })
                
                # Move to next rotation
                current_date += timedelta(days=duration)
                member_index += 1
        
        # Also add holidays if requested
        if request.GET.get('include_holidays', 'false').lower() == 'true':
            try:
                import holidays as holidays_lib
                if holidays_lib:
                    country = request.GET.get('holiday_country', 'MW').upper()
                    year = start_date.year
                    holiday_calendar = holidays_lib.country_holidays(country, years=[year])
                    
                    for holiday_date, holiday_name in holiday_calendar.items():
                        if start_date <= holiday_date <= end_date:
                            events.append({
                                'id': f'holiday_{holiday_date}',
                                'title': holiday_name,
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
                                }
                            })
            except:
                pass
        
        return JsonResponse({
            'success': True,
            'events': events,
        })

    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)
