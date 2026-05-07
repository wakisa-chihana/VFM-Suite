from django.urls import path
from . import views

urlpatterns = [
        path('', views.dashboard, name='dashboard'),
        path('schedules/', views.schedules, name='schedules'),
    
]
