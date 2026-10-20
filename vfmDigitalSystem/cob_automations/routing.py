from django.urls import re_path

from .persistent_consumer import COBRunConsumer

websocket_urlpatterns = [
    re_path(
        r"^ws/cob/run/(?P<environment>live|training)/$",
        COBRunConsumer.as_asgi(),
    ),
]
