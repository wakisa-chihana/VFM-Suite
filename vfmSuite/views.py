from django.shortcuts import render
from django.http import HttpResponse
from django.contrib.auth.decorators import login_required
from django.views.decorators.csrf import csrf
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
    """Return a tiny inline SVG favicon to avoid noisy browser 404s in dev/prod."""
    svg = '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="14" fill="#0f6b3f"/><path fill="#fff" d="M15 18h10l7 22 7-22h10L37 50H27z"/></svg>'''
    return HttpResponse(svg, content_type='image/svg+xml')


def custom_404(request, exception):
    return render(request, 'errors/404-error.html', status=404)


def custom_403(request, exception=None):
    return render(request, 'errors/403-error.html', status=403)


@csrf
def csrf_failure(request, reason=''):
    return render(request, 'errors/403-error.html', {
        'reason': reason,
    }, status=403)
