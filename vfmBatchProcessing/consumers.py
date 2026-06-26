import json

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.utils import timezone

from .models import BatchApprover


def event_timestamp():
    return timezone.now().isoformat()


def realtime_payload(event):
    return {
        "type": "batch.updated",
        "batchId": event.get("batch_id"),
        "message": event.get("message", "Batch list changed"),
        "change": event.get("change", "updated"),
        "model": event.get("model", "Batch"),
        "version": event.get("version"),
        "sentAt": event.get("sent_at"),
    }


class BatchUpdateConsumer(AsyncWebsocketConsumer):
    """Push lightweight batch-list invalidation events to authenticated users."""

    group_name = "batch_updates"

    async def connect(self):
        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            await self.close(code=4401)
            return

        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()
        await self.send(text_data=json.dumps({"type": "connected", "sentAt": event_timestamp()}))

    async def disconnect(self, close_code):
        if self.channel_layer:
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def batch_updated(self, event):
        await self.send(text_data=json.dumps(realtime_payload(event)))


class AuthoriserBatchConsumer(AsyncWebsocketConsumer):
    """Push lightweight batch-list invalidation events to authorised approvers."""

    group_name = "authoriser_batches"

    async def connect(self):
        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            await self.close(code=4401)
            return
        if not await self._is_approver(user):
            await self.close(code=4403)
            return

        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()
        await self.send(text_data=json.dumps({"type": "connected", "sentAt": event_timestamp()}))

    async def disconnect(self, close_code):
        if self.channel_layer:
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def batch_updated(self, event):
        await self.send(text_data=json.dumps(realtime_payload(event)))

    async def _is_approver(self, user):
        return await user_is_active_batch_approver(user.id)


@database_sync_to_async
def user_is_active_batch_approver(user_id):
    return BatchApprover.objects.filter(user_id=user_id, is_active=True).exists()
