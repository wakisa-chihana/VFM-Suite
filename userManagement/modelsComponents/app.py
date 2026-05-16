import uuid
from django.db import models


class App(models.Model):
    """
    Represents an application available in VFM Suite.
    Each app is displayed to users who have the {app.slug}.view permission.
    """
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120, help_text="Display name (e.g., 'Digital System')")
    slug = models.SlugField(max_length=120, unique=True, db_index=True, help_text="URL identifier (e.g., 'dashboard')")
    description = models.TextField(blank=True, help_text="Short description of the app")
    icon = models.CharField(max_length=100, help_text="FontAwesome icon class (e.g., 'fas fa-chart-line')")
    
    # URL routing
    url_name = models.CharField(max_length=100, help_text="Django URL name for the app")
    
    # Color styling (Tailwind gradient classes)
    color_from = models.CharField(max_length=50, default="from-orange-500", help_text="Starting gradient color")
    color_to = models.CharField(max_length=50, default="to-orange-600", help_text="Ending gradient color")
    
    # Display and management
    is_active = models.BooleanField(default=True, help_text="Inactive apps won't be shown to users")
    order = models.PositiveIntegerField(default=0, db_index=True, help_text="Display order (lower = earlier)")
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        app_label = "userManagement"
        ordering = ["order", "name"]
        verbose_name = "App"
        verbose_name_plural = "Apps"
    
    def __str__(self) -> str:
        return self.name
