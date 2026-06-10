from functools import wraps
from django.shortcuts import render
from userManagement.models import Permission
from userManagement.modelsComponents.app import App


def require_permission(permission_code, permission_name=None):
    """
    Decorator that:
    1. Auto-creates permission in database on first request (lazy)
    2. Checks user has permission before calling function
    
    Usage:
        @require_permission("inventory.view", "View Inventory")
        def inventory(request):
            ...
    
    Args:
        permission_code: Machine-readable code (e.g., "inventory.view")
        permission_name: Human-readable name (optional, auto-generated if not provided)
    """
    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            # Auto-create permission on first request (lazy initialization)
            # This avoids database access during Django import/startup
            perm, created = Permission.objects.get_or_create(
                code=permission_code,
                defaults={
                    "name": permission_name or permission_code.replace(".", " ").title(),
                    "category": permission_code.split(".")[0],
                    "description": f"Permission for {view_func.__name__} view",
                }
            )
            
            # Check if user is authenticated
            if not request.user.is_authenticated:
                return render(request, 'errors/403-error.html', {
                    'error_detail': 'Login required to access this page'
                }, status=403)
            
            # Check if user has the required permission
            if not request.user.has_permission(permission_code):
                return render(request, 'errors/403-error.html', {
                    'error_detail': f"You don't have permission: '{permission_name or permission_code}'"
                }, status=403)
            
            # User has permission, call the view function
            return view_func(request, *args, **kwargs)
        
        return wrapper
    return decorator


def app_view(
    app_slug,
    app_name=None,
    app_description="",
    icon="fas fa-cube",
    url_name=None,
    color_from="from-orange-500",
    color_to="to-orange-600",
    order=0,
):
    """
    Decorator that:
    1. Auto-creates an app record in the database on first request (lazy)
    2. Checks user has access to the app before calling the view
    """
    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            # Auto-create app on first request (lazy initialization)
            app, created = App.objects.get_or_create(
                slug=app_slug,
                defaults={
                    "name": app_name or app_slug.replace("_", " ").title(),
                    "description": app_description,
                    "icon": icon,
                    "url_name": url_name or view_func.__name__,
                    "color_from": color_from,
                    "color_to": color_to,
                    "order": order,
                    "is_active": True,
                },
            )
            if not created and app.url_name != (url_name or view_func.__name__):
                app.url_name = url_name or view_func.__name__
                app.save(update_fields=['url_name'])
            
            if not request.user.is_authenticated:
                return render(request, 'errors/403-error.html', {
                    'error_detail': 'Login required to access this app'
                }, status=403)

            if not request.user.has_app_access(app_slug):
                return render(request, 'errors/403-error.html', {
                    'error_detail': f"You don't have access to '{app_name or app_slug}'"
                }, status=403)

            return view_func(request, *args, **kwargs)

        return wrapper

    return decorator

