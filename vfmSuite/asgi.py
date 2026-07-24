"""
ASGI config for vfmSuite project.
It exposes the ASGI callable as a module-level variable named ``application``.
"""

import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "vfmSuite.settings")

from django.core.asgi import get_asgi_application
from django.contrib.staticfiles.handlers import ASGIStaticFilesHandler

django_asgi_app = get_asgi_application()

from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
import vfmBatchProcessing.routing

application = ProtocolTypeRouter({
    "http": ASGIStaticFilesHandler(django_asgi_app),

    "websocket": AuthMiddlewareStack(
        URLRouter(
            vfmBatchProcessing.routing.websocket_urlpatterns
        )
    ),
})