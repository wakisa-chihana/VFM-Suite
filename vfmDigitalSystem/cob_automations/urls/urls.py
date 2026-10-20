from django.urls import path

from .. import views

urlpatterns = [
    path("cob-automation/configuration/", views.configuration, name="cob_automation_config"),
    path(
        "cob-automation/configuration/connection/",
        views.save_connection,
        name="cob_automation_save_connection",
    ),
    path(
        "cob-automation/configuration/connection/test/",
        views.test_connection,
        name="cob_automation_test_connection",
    ),
]
