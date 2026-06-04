from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from userManagement.decorators import app_view


@login_required
@app_view(
    app_slug='batch-processing',
    app_name='Batch Processing',
    app_description='Batch operations and payment workflows',
    icon='fas fa-layer-group',
    url_name='vfmBatchProcessing:dashboard',
    color_from='from-purple-500',
    color_to='to-purple-600',
    order=1,
)
def dashboard(request):
    return render(request, 'vfmBatchProcessing/dashboard.html')