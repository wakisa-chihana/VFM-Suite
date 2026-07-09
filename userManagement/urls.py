from django.urls import path
from . import views

urlpatterns = [
    path('', views.signin, name='signin'),
    path('ajax/', views.signin_ajax, name='signin_ajax'),
    path('signout/', views.signout, name='signout'),
]