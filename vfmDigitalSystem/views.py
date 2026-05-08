from django.shortcuts import render
from userManagement.decorators import app_view
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from datetime import datetime, timedelta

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
