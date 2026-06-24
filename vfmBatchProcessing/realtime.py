import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

logger = logging.getLogger(__name__)

AUTHORISER_BATCH_GROUP = "authoriser_batches"
BATCH_UPDATES_GROUP = "batch_updates"


def _broadcast_group(group_name, batch_id, message):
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
                "change": "deleted" if "delete" in str(message).lower() else "updated",
            },
        )
    except Exception:
        logger.exception("Failed to broadcast batch update for %s", batch_id)


def broadcast_batch_update(batch_id, message="Batch list changed"):
    """Notify connected normal-user batch screens to refresh their paginated list."""
    _broadcast_group(BATCH_UPDATES_GROUP, batch_id, message)


def broadcast_authoriser_batch_update(batch_id, message="Batch list changed"):
    """Notify connected authoriser screens to refresh their paginated list."""
    _broadcast_group(AUTHORISER_BATCH_GROUP, batch_id, message)
    broadcast_batch_update(batch_id, message)
