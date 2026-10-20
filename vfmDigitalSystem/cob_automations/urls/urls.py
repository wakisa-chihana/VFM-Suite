from django.urls import path

from .. import views

urlpatterns = [
    path("cob-automation/configuration/", views.configuration, name="cob_automation_config"),
    path(
        "cob-automation/configuration/save/",
        views.save_configuration,
        name="cob_automation_save_config",
    ),
    path(
        "cob-automation/configuration/connection/test/",
        views.test_connection,
        name="cob_automation_test_connection",
    ),
]
