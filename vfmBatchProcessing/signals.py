from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.db import transaction

from .models import Batch, BatchApprovalGroup, BatchApprovalMember, BatchTransaction
from .realtime import broadcast_authoriser_batch_update, broadcast_batch_update


def _broadcast_after_commit(batch_id, message, *, authorisers=True, users=True):
    def send():
        if authorisers:
            broadcast_authoriser_batch_update(batch_id, message)
        if users and not authorisers:
            broadcast_batch_update(batch_id, message)
    transaction.on_commit(send)


@receiver(post_save, sender=Batch)
def batch_saved_realtime(sender, instance, created, **kwargs):
    _broadcast_after_commit(instance.id, 'Batch created' if created else 'Batch updated')


@receiver(post_delete, sender=Batch)
def batch_deleted_realtime(sender, instance, **kwargs):
    _broadcast_after_commit(instance.id, 'Batch deleted')


@receiver(post_save, sender=BatchApprovalGroup)
@receiver(post_delete, sender=BatchApprovalGroup)
def batch_approval_group_changed_realtime(sender, instance, **kwargs):
    _broadcast_after_commit(instance.batch_id, 'Batch approval groups updated')


@receiver(post_save, sender=BatchApprovalMember)
@receiver(post_delete, sender=BatchApprovalMember)
def batch_approval_member_changed_realtime(sender, instance, **kwargs):
    batch_id = getattr(instance.approval_group, 'batch_id', None)
    if batch_id:
        _broadcast_after_commit(batch_id, 'Batch approval status updated')


@receiver(post_save, sender=BatchTransaction)
@receiver(post_delete, sender=BatchTransaction)
def batch_transaction_changed_realtime(sender, instance, **kwargs):
    _broadcast_after_commit(instance.batch_id, 'Batch transactions updated')
