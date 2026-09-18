from pathlib import Path

from django.conf import settings
from django.shortcuts import render
from django.http import FileResponse
from django.contrib.auth.decorators import login_required
from userManagement.modelsComponents.app import App


@login_required
def home(request):
    """
    Home view that displays apps based on app access assignments.
    Apps are visible if assigned directly to the user or to one of the user's roles.
    """
    # Get all active apps from the database
    all_apps = App.objects.filter(is_active=True).order_by('order', 'name')
    
    # Filter apps based on app access assignments
    accessible_apps = [
        app for app in all_apps
        if request.user.has_app_access(app.slug)
    ]
    
    context = {
        'apps': accessible_apps,
    }
    return render(request, 'vfmSuite/home.html', context)


def favicon(request):
    """Serve the VFM suite favicon using the project logo PNG."""
    base_dir = Path(settings.BASE_DIR)
    candidates = [
        base_dir / "staticfiles" / "vfmBatchProcessing" / "assets" / "images" / "logo.png",
        base_dir / "static" / "vfmBatchProcessing" / "assets" / "images" / "logo.png",
    ]

    for candidate in candidates:
        if candidate.exists():
            return FileResponse(open(candidate, "rb"), content_type="image/png")

    return FileResponse(open(base_dir / "staticfiles" / "vfmBatchProcessing" / "assets" / "images" / "logo.png", "rb"), content_type="image/png")


def custom_404(request, exception):
    return render(request, 'errors/404-error.html', status=404)


def custom_403(request, exception=None):
    return render(request, 'errors/403-error.html', status=403)

def custom_500(request):
    return render(request, 'errors/500-error.html', status=500)

def csrf_failure(request, reason=''):
    return render(request, 'errors/403-error.html', {
        'reason': reason,
    }, status=403)
