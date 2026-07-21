from django.urls import path
from . import views

urlpatterns = [
    path('', views.signin, name='signin'),
    path('ajax/', views.signin_ajax, name='signin_ajax'),
    path('signout/', views.signout, name='signout'),
    path('change-password/', views.force_password_change, name='force_password_change'),
    path('mfa/', views.mfa_verify, name='mfa_verify'),
    path('mfa/resend/', views.mfa_resend, name='mfa_resend'),
    path('admin-mfa/', views.admin_mfa_verify, name='admin_mfa_verify'),
]