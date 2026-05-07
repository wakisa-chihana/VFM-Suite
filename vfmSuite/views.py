from django.shortcuts import render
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


def custom_404(request, exception):
    return render(request, 'errors/404-error.html', status=404)
