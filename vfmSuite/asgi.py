"""
ASGI config for vfmSuite project.

It exposes the ASGI callable as a module-level variable named ``application``.
"""

import os

from channels.auth import AuthMiddlewareStack
from channels.routing import ProtocolTypeRouter, URLRouter
from django.core.asgi import get_asgi_application

import vfmBatchProcessing.routing

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "vfmSuite.settings")

django_asgi_app = get_asgi_application()

application = ProtocolTypeRouter({
    "http": django_asgi_app,
    "websocket": AuthMiddlewareStack(
        URLRouter(vfmBatchProcessing.routing.websocket_urlpatterns)
    ),
})
