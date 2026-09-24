from django.urls import path
from . import views

urlpatterns = [
    path('', views.signin, name='signin'),
    path('ajax/', views.signin_ajax, name='signin_ajax'),
    path('session-takeover/', views.session_takeover, name='session_takeover'),
    path('signout/', views.signout, name='signout'),
    path('change-password/', views.force_password_change, name='force_password_change'),
    path('forgot-password/', views.forgot_password, name='forgot_password'),
    path('forgot-password/verify/', views.forgot_password_verify, name='forgot_password_verify'),
    path('forgot-password/resend/', views.forgot_password_resend, name='forgot_password_resend'),
    path('mfa/', views.mfa_verify, name='mfa_verify'),
    path('mfa/resend/', views.mfa_resend, name='mfa_resend'),
    path('admin-mfa/', views.admin_mfa_verify, name='admin_mfa_verify'),
]
