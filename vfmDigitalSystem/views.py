from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.http import HttpResponseForbidden
from userManagement.decorators import require_permission


@login_required
def dashboard(request):
    return render(request, 'vfmDigitalSystem/dashboard.html')

@login_required
def schedules(request):
    return render(request, 'vfmDigitalSystem/schedules.html')
