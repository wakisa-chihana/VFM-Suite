from functools import wraps
from django.http import HttpResponseForbidden
from userManagement.models import Permission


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
                return HttpResponseForbidden("Login required to access this page")
            
            # Check if user has the required permission
            if not request.user.has_permission(permission_code):
                return HttpResponseForbidden(
                    f"You don't have permission: '{permission_name or permission_code}'"
                )
            
            # User has permission, call the view function
            return view_func(request, *args, **kwargs)
        
        return wrapper
    return decorator
