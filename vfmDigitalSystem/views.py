from django.shortcuts import render
from django.http import HttpResponseForbidden
from userManagement.decorators import require_permission



@require_permission("dashboard.view", "View Dashboard")
def dashboard(request):
    return render(request, 'vfmDigitalSystem/dashboard.html')

