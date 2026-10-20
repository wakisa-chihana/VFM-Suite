"""
ASGI config for vfmSuite project.
It exposes the ASGI callable as a module-level variable named ``application``.
"""

import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "vfmSuite.settings")

from django.core.asgi import get_asgi_application

django_asgi_app = get_asgi_application()

from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
import vfmBatchProcessing.routing
import vfmDigitalSystem.cob_automations.routing
from vfmSuite.logging_utils import AccessLogMiddleware

application = ProtocolTypeRouter({
    "http": django_asgi_app,
    "websocket": AuthMiddlewareStack(
        URLRouter(
            vfmBatchProcessing.routing.websocket_urlpatterns
            + vfmDigitalSystem.cob_automations.routing.websocket_urlpatterns
        )
    ),
})

# outermost wrapper: times every http request and logs ws connect/disconnect
application = AccessLogMiddleware(application)