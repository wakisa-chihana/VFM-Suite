from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.http import HttpResponseForbidden
from userManagement.decorators import require_permission


@login_required
def dashboard(request):
    return render(request, 'vfmDigitalSystem/dashboard.html')

