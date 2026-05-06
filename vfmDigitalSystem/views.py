from django.shortcuts import render
from django.http import HttpResponseForbidden
from userManagement.decorators import require_permission



def dashboard(request):
    return render(request, 'vfmDigitalSystem/dashboard.html')

