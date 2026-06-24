from django.urls import re_path

from . import consumers


websocket_urlpatterns = [
    re_path(
        r"^ws/vfmBatchProcessing/batches/$",
        consumers.BatchUpdateConsumer.as_asgi(),
    ),
    re_path(
        r"^ws/vfmBatchProcessing/authoriser/batches/$",
        consumers.AuthoriserBatchConsumer.as_asgi(),
    ),
]
