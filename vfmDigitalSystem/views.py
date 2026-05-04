from django.shortcuts import render

def dashboard(request):
    return render(request, 'vfmDigitalSystem/dashboard.html')


def inventory(request):
    return render(request, 'vfmDigitalSystem/inventory.html')