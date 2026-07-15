"""
URL configuration for vfmSuite project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.contrib import admin
from django.urls import path, include
from vfmSuite.views import favicon, home

handler404 = 'vfmSuite.views.custom_404'

urlpatterns = [
    path("favicon.ico", favicon, name="favicon"),
    path("admin.vfmsuite/", admin.site.urls),
    # Include Django's auth URL patterns so password reset views are available
    path('accounts/', include('django.contrib.auth.urls')),
    path("", include("userManagement.urls")),
    path(
        "vfmSuite/",
        home,
        name="vfmSuite_home",
    ),
    path("vfmDigitalSystem/", include(("vfmDigitalSystem.urls", "vfmDigitalSystem"), namespace="vfmDigitalSystem")),
    path("vfmBatchProcessing/", include("vfmBatchProcessing.urls")),
]
