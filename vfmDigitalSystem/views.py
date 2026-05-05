from django.shortcuts import render
from django.http import HttpResponseForbidden
from userManagement.decorators import require_permission




@require_permission("dashboard.view", "View Dashboard")
def dashboard(request):
    return render(request, 'vfmDigitalSystem/dashboard.html')


@require_permission("inventory.view", "View Inventory")
def inventory(request):
    return render(request, 'vfmDigitalSystem/inventory.html')


@require_permission("products.create", "Create Products")
def create_product(request):
    return render(request, 'vfmDigitalSystem/create-product.html')


@require_permission("reports.view", "View Reports")
def reports(request):
    return render(request, 'vfmDigitalSystem/reports.html')


@require_permission("docs.view", "View Documentation")
def docs(request):
    return render(request, 'vfmDigitalSystem/docs.html')
