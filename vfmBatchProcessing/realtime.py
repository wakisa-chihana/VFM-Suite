import logging
from django.utils import timezone

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

logger = logging.getLogger(__name__)

AUTHORISER_BATCH_GROUP = "authoriser_batches"
BATCH_UPDATES_GROUP = "batch_updates"


def _event_change(message, change=None):
    if change:
        return change
    return "deleted" if "delete" in str(message).lower() else "updated"


def _broadcast_group(group_name, batch_id, message, *, change=None, model=None):
    channel_layer = get_channel_layer()
    if not channel_layer:
        logger.warning("Channel layer is not configured; skipped batch update broadcast for %s", batch_id)
        return

    try:
        async_to_sync(channel_layer.group_send)(
            group_name,
            {
                "type": "batch.updated",
                "batch_id": str(batch_id),
                "message": message,
                "change": _event_change(message, change),
                "model": model or "Batch",
                "version": int(timezone.now().timestamp() * 1000),
                "sent_at": timezone.now().isoformat(),
            },
        )
    except Exception:
        logger.exception("Failed to broadcast batch update for %s", batch_id)


def broadcast_batch_update(batch_id, message="Batch list changed", *, change=None, model=None):
    """Notify connected normal-user batch screens to refresh their paginated list."""
    _broadcast_group(BATCH_UPDATES_GROUP, batch_id, message, change=change, model=model)


def broadcast_authoriser_batch_update(batch_id, message="Batch list changed", *, change=None, model=None):
    """Notify connected authoriser screens to refresh their paginated list."""
    _broadcast_group(AUTHORISER_BATCH_GROUP, batch_id, message, change=change, model=model)
    broadcast_batch_update(batch_id, message, change=change, model=model)
