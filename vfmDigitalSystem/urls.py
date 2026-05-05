from django.urls import path
from . import views

urlpatterns = [
        path('', views.dashboard, name='dashboard'),
    path('inventory/', views.inventory, name='inventory'),
    path('create-product/', views.create_product, name='create_product'),
    path('reports/', views.reports, name='reports'),
    path('docs/', views.docs, name='docs'),
]
