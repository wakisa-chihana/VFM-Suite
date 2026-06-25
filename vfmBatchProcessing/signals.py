from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import (
    Batch,
    BatchApprovalGroup,
    BatchApprovalMember,
    BatchSupportingDocument,
    BatchT24ResultRecord,
    BatchT24Submission,
    BatchTransaction,
)
from .realtime import broadcast_authoriser_batch_update, broadcast_batch_update


def _broadcast_after_commit(batch_id, message, *, authorisers=True, users=True, change=None, model=None):
    def send():
        if authorisers:
            broadcast_authoriser_batch_update(batch_id, message, change=change, model=model)
        if users and not authorisers:
            broadcast_batch_update(batch_id, message, change=change, model=model)

    transaction.on_commit(send)


def _change(created=False, deleted=False):
    if deleted:
        return 'deleted'
    if created:
        return 'created'
    return 'updated'


@receiver(post_save, sender=Batch)
def batch_saved_realtime(sender, instance, created, **kwargs):
    _broadcast_after_commit(
        instance.id,
        'Batch created' if created else 'Batch updated',
        change=_change(created=created),
        model='Batch',
    )


@receiver(post_delete, sender=Batch)
def batch_deleted_realtime(sender, instance, **kwargs):
    _broadcast_after_commit(instance.id, 'Batch deleted', change='deleted', model='Batch')


@receiver(post_save, sender=BatchApprovalGroup)
@receiver(post_delete, sender=BatchApprovalGroup)
def batch_approval_group_changed_realtime(sender, instance, **kwargs):
    _broadcast_after_commit(instance.batch_id, 'Batch approval groups updated', model='BatchApprovalGroup')


@receiver(post_save, sender=BatchApprovalMember)
@receiver(post_delete, sender=BatchApprovalMember)
def batch_approval_member_changed_realtime(sender, instance, **kwargs):
    batch_id = getattr(instance.approval_group, 'batch_id', None)
    if batch_id:
        _broadcast_after_commit(batch_id, 'Batch approval status updated', model='BatchApprovalMember')


@receiver(post_save, sender=BatchTransaction)
@receiver(post_delete, sender=BatchTransaction)
def batch_transaction_changed_realtime(sender, instance, **kwargs):
    _broadcast_after_commit(instance.batch_id, 'Batch transactions updated', model='BatchTransaction')


@receiver(post_save, sender=BatchT24Submission)
@receiver(post_delete, sender=BatchT24Submission)
def batch_t24_submission_changed_realtime(sender, instance, **kwargs):
    _broadcast_after_commit(instance.batch_id, 'Batch T24 submission updated', model='BatchT24Submission')


@receiver(post_save, sender=BatchT24ResultRecord)
@receiver(post_delete, sender=BatchT24ResultRecord)
def batch_t24_result_changed_realtime(sender, instance, **kwargs):
    _broadcast_after_commit(instance.batch_id, 'Batch T24 results updated', model='BatchT24ResultRecord')


@receiver(post_save, sender=BatchSupportingDocument)
@receiver(post_delete, sender=BatchSupportingDocument)
def batch_supporting_document_changed_realtime(sender, instance, **kwargs):
    _broadcast_after_commit(instance.batch_id, 'Batch documents updated', model='BatchSupportingDocument')
