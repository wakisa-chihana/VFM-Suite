from django.contrib import admin
from django.http import JsonResponse
from django.urls import path, include

from vfmSuite.views import favicon, home


def health_check(request):
    return JsonResponse({"status": "ok"})


# at the bottom of urls.py
handler500 = "vfmSuite.views.custom_500"
handler403 = "vfmSuite.views.custom_403"
handler404 = "vfmSuite.views.custom_404"

urlpatterns = [
    path("health/", health_check, name="health_check"),

    path("favicon.ico", favicon, name="favicon"),

    path("admin.vfmsuite/", admin.site.urls),

    path(
        "accounts/",
        include("django.contrib.auth.urls"),
    ),

    path(
        "",
        include("userManagement.urls"),
    ),

    path(
        "vfmSuite/",
        home,
        name="vfmSuite_home",
    ),

    path(
        "vfmDigitalSystem/",
        include(
            (
                "vfmDigitalSystem.urls",
                "vfmDigitalSystem",
            ),
            namespace="vfmDigitalSystem",
        ),
    ),

    path(
        "vfmBatchProcessing/",
        include("vfmBatchProcessing.urls"),
    ),
]