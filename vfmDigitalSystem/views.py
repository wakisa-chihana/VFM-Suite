from django.shortcuts import render
from userManagement.decorators import app_view
from django.contrib.auth.decorators import login_required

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

@app_view(
    app_slug='digital-system',
    app_name='Digital System',
    app_description='COB operations and workflows',
    icon='fas fa-calendar-alt',
    url_name='schedules',
    color_from='from-green-500',
    color_to='to-green-600',
    order=1,
)
@login_required
def schedules(request):
    return render(request, 'vfmDigitalSystem/schedules.html')
