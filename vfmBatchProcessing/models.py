# models.py - Complete version with all models

import uuid
import logging
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator, FileExtensionValidator
from django.db import models
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)


# Add to your models.py

class BatchApprover(models.Model):
    """
    Simple model to track which users are approvers.
    If a user is in this table, they go to approver dashboard.
    If not, they go to normal user dashboard.
    """
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, 
        on_delete=models.CASCADE, 
        related_name='approver_profile'
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, 
        on_delete=models.PROTECT, 
        related_name='created_approvers',
        null=True,
        blank=True
    )
    
    class Meta:
        db_table = 'batch_approvers'
        verbose_name = "Batch Approver"
        verbose_name_plural = "Batch Approvers"
    
    def __str__(self):
        return f"Approver: {self.user.get_full_name() or self.user.username}"
class Batch(models.Model):
    """
    Represents a batch of financial transactions.
    """
    
    class PaymentType(models.TextChoices):
        SALARY = 'salary', 'Salary & Wages Payment'
        STAFF_LOAN = 'staff_loan', 'Staff Loan Disbursement'
        LOAN_DISBURSEMENT = 'loan_disbursement', 'Client Loan Disbursement'
        GROUP_LOAN = 'group_loan', 'Group Loan Disbursement'
        BUSINESS_LOAN = 'business_loan', 'Business Loan Disbursement'
        SUPPLIER = 'supplier', 'Supplier & Vendor Payment'
        COMMISSION = 'commission', 'Commission & Incentive Payment'
        REFUND = 'refund', 'Customer Refund'
        SAVINGS_WITHDRAWAL = 'savings_withdrawal', 'Savings Withdrawal Payment'
        CUSTOMER_SETTLEMENT = 'customer_settlement', 'Customer Settlement Payment'
        OPERATIONAL = 'operational', 'Operational Expense Payment'
        UTILITY = 'utility', 'Utility & Bills Payment'
        OTHER = 'other', 'Other Payment Type'
    
    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        PENDING_APPROVAL = 'pending_approval', 'Pending Approval'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'
        PROCESSED = 'processed', 'Processed'
        CANCELLED = 'cancelled', 'Cancelled'
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200, default='Untitled Batch')
    reference_number = models.CharField(max_length=50, unique=True, blank=True)
    payment_type = models.CharField(
        max_length=50,
        choices=PaymentType.choices,
        blank=True,
        default='',
    )
    total_amount = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0.00'))
    description = models.TextField(blank=True)
    
    original_filename = models.CharField(max_length=255, blank=True)
    file_size = models.PositiveIntegerField(default=0)
    file_hash = models.CharField(max_length=64, blank=True)
    csv_content = models.BinaryField(blank=True, null=True)

    total_transactions = models.PositiveIntegerField(default=0)
    valid_transactions = models.PositiveIntegerField(default=0)
    invalid_transactions = models.PositiveIntegerField(default=0)
    
    status = models.CharField(max_length=50, choices=Status.choices, default=Status.DRAFT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='batches')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    
    class Meta:
        db_table = 'batches'
        ordering = ['-created_at']
    
    def __str__(self):
        return f"{self.reference_number} - {self.name}"
    
    def save(self, *args, **kwargs):
        if not self.reference_number:
            import random
            import string
            date_str = timezone.now().strftime('%Y%m%d')
            random_suffix = ''.join(random.choices(string.digits, k=6))
            self.reference_number = f"BATCH-{date_str}-{random_suffix}"
        
        if self.csv_content and not self.file_size:
            self.file_size = len(self.csv_content)
        
        super().save(*args, **kwargs)
    
    def update_statistics(self):
        """Update batch statistics from related transactions"""
        self.total_transactions = self.transactions.count()
        self.total_amount = self.transactions.aggregate(total=models.Sum('amount'))['total'] or Decimal('0.00')
        self.valid_transactions = self.transactions.filter(is_valid=True).count()
        self.invalid_transactions = self.transactions.filter(is_valid=False).count()
        self.save(update_fields=['total_transactions', 'total_amount', 'valid_transactions', 'invalid_transactions'])
    
    def can_user_approve(self, user):
        """Check if user is in approval members for this batch"""
        return BatchApprovalMember.objects.filter(
            approval_group__batch=self,
            user=user,
            has_approved=False
        ).exists()
    
    def submit_for_approval(self, user):
        """Submit batch for approval"""
        if self.status != self.Status.DRAFT:
            raise ValueError(f"Cannot submit batch with status {self.status}")
        
        self.status = self.Status.PENDING_APPROVAL
        self.submitted_at = timezone.now()
        self.save()
    
    def approve(self, user):
        """Approve batch"""
        if self.status != self.Status.PENDING_APPROVAL:
            raise ValueError(f"Cannot approve batch with status {self.status}")
        
        self.status = self.Status.APPROVED
        self.save()

    def update_approval_status(self):
        """Promote the batch to approved once every approval group is complete."""
        with transaction.atomic():
            batch = Batch.objects.select_for_update().get(pk=self.pk)
            
            # Re-lock all groups to ensure we have the latest state
            groups = list(BatchApprovalGroup.objects.filter(batch=batch).select_for_update())
            
            logger.info(f"Batch {batch.id} update_approval_status: {len(groups)} groups | current status={batch.status}")

            if not groups:
                logger.warning(f"Batch {batch.id} has no approval groups")
                return False

            # Check if all groups have their required approvals
            group_statuses = [(g.id, g.is_approved) for g in groups]
            logger.info(f"Batch {batch.id} group statuses: {group_statuses}")
            
            all_groups_approved = all(group.is_approved for group in groups)
            
            logger.info(f"Batch {batch.id} all_groups_approved={all_groups_approved}")
            
            if not all_groups_approved:
                logger.info(f"Batch {batch.id} not all groups approved, returning")
                return False

            # If batch is pending approval and all groups are done, approve it
            if batch.status == Batch.Status.PENDING_APPROVAL:
                batch.status = Batch.Status.APPROVED
                batch.save(update_fields=['status', 'updated_at'])
                logger.info(f"Batch {batch.id} TRANSITIONED to APPROVED")
                return True
            else:
                logger.info(f"Batch {batch.id} not in PENDING_APPROVAL status, current={batch.status}")
                return False
    
    def reject(self, user):
        """Reject batch"""
        if self.status != self.Status.PENDING_APPROVAL:
            raise ValueError(f"Cannot reject batch with status {self.status}")
        
        self.status = self.Status.REJECTED
        self.save()
    
    def process_batch(self, user):
        """Process batch"""
        if self.status != self.Status.APPROVED:
            raise ValueError(f"Cannot process batch with status {self.status}")
        
        self.status = self.Status.PROCESSED
        self.processed_at = timezone.now()
        self.save()
    
    @property
    def approval_progress(self):
        groups = self.approval_groups.all()
        if not groups:
            return None
        
        total_groups = groups.count()
        completed_groups = groups.filter(is_approved=True).count()
        
        return {
            'total_groups': total_groups,
            'completed_groups': completed_groups,
            'percentage': (completed_groups / total_groups * 100) if total_groups > 0 else 0
        }


class BatchTransaction(models.Model):
    """
    Individual transaction from CSV.
    Format: source_account, beneficiary_account, amount, reference
    """
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='transactions')
    
    source_account = models.CharField(max_length=50, db_index=True)
    beneficiary_account = models.CharField(max_length=50, db_index=True)
    amount = models.DecimalField(max_digits=20, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    reference = models.CharField(max_length=100, db_index=True)
    
    beneficiary_name = models.CharField(max_length=200, blank=True)
    narration = models.TextField(blank=True)
    
    row_number = models.PositiveIntegerField()
    is_valid = models.BooleanField(default=True)
    validation_errors = models.JSONField(default=list, blank=True)
    
    validated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='validated_transactions')
    validated_at = models.DateTimeField(null=True, blank=True)
    
    status = models.CharField(max_length=20, default='pending', choices=[
        ('pending', 'Pending'),
        ('processing', 'Processing'),
        ('completed', 'Completed'),
        ('failed', 'Failed'),
    ])
    processing_message = models.CharField(max_length=500, blank=True)
    processed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='processed_transactions')
    processed_at = models.DateTimeField(null=True, blank=True)
    
    external_reference = models.CharField(max_length=100, blank=True)
    reconciliation_status = models.CharField(max_length=20, default='pending', choices=[
        ('pending', 'Pending'),
        ('matched', 'Matched'),
        ('reconciled', 'Reconciled'),
        ('failed', 'Failed')
    ])
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        db_table = 'batch_transactions'
        ordering = ['batch', 'row_number']
        unique_together = [['batch', 'row_number']]
        indexes = [
            models.Index(fields=['batch', 'is_valid']),
            models.Index(fields=['batch', 'status']),
            models.Index(fields=['source_account']),
            models.Index(fields=['beneficiary_account']),
            models.Index(fields=['reference']),
            models.Index(fields=['reconciliation_status']),
        ]
    
    def __str__(self):
        return f"{self.batch.reference_number} - Row {self.row_number}: {self.reference}"
    
    def validate_transaction(self):
        errors = []
        
        if self.amount <= 0:
            errors.append("Amount must be greater than zero")
        
        if not self.source_account:
            errors.append("Source account is required")
        
        if not self.beneficiary_account:
            errors.append("Beneficiary account is required")
        
        if not self.reference:
            errors.append("Reference is required")
        
        self.validation_errors = errors
        self.is_valid = len(errors) == 0
        self.save(update_fields=['is_valid', 'validation_errors'])
        return self.is_valid


class BatchApprovalGroup(models.Model):
    """
    Approval group (e.g., "Finance Team", "Management Team")
    """
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='approval_groups')
    group_order = models.PositiveIntegerField()
    group_name = models.CharField(max_length=100)
    required_approvals = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1), MaxValueValidator(10)])
    
    is_approved = models.BooleanField(default=False)
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='approved_groups')
    
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='created_approval_groups')
    
    class Meta:
        db_table = 'batch_approval_groups'
        ordering = ['batch', 'group_order']
        unique_together = [['batch', 'group_order']]
    
    def __str__(self):
        return f"{self.batch.reference_number} - {self.group_name}"
    
    @property
    def approvals_count(self):
        return self.members.filter(has_approved=True).count()
    
    @property
    def can_proceed(self):
        return self.approvals_count >= self.required_approvals
    
    def check_and_update_status(self):
        """Check if this group has met its approval requirement and mark as approved if so.
        Always calls batch.update_approval_status() to check if batch can transition to approved."""
        with transaction.atomic():
            group = BatchApprovalGroup.objects.select_for_update().get(pk=self.pk)
            approvals = group.approvals_count
            required = group.required_approvals
            
            logger.info(f"Group {group.id} check_and_update_status: {approvals}/{required} | is_approved={group.is_approved}")
            
            # If this group hasn't reached its minimum yet, mark it as approved now if it does
            if not group.is_approved and approvals >= required:
                group.is_approved = True
                group.approved_at = timezone.now()
                group.save(update_fields=['is_approved', 'approved_at'])
                logger.info(f"Group {group.id} marked as APPROVED")
            
            # Always check if the batch can transition to approved
            # This handles the case where one group just reached its minimum,
            # and now all groups might be complete
            logger.info(f"Group {group.id} calling batch.update_approval_status()")
            group.batch.update_approval_status()


class BatchApprovalMember(models.Model):
    """
    Individual approver within a group.
    If a user is in this table, they can approve the batch.
    """
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    approval_group = models.ForeignKey(BatchApprovalGroup, on_delete=models.CASCADE, related_name='members')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='batch_approval_members')
    
    has_approved = models.BooleanField(default=False)
    approved_at = models.DateTimeField(null=True, blank=True)
    comments = models.TextField(blank=True)
    
    delegated_to = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='delegated_approvals')
    delegated_at = models.DateTimeField(null=True, blank=True)
    delegated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='delegations_made')
    
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        db_table = 'batch_approval_members'
        unique_together = [['approval_group', 'user']]
        indexes = [
            models.Index(fields=['user', 'has_approved']),
            models.Index(fields=['approval_group', 'has_approved']),
        ]
    
    def __str__(self):
        return f"{self.approval_group.group_name} - {self.user.get_full_name()}"

    @property
    def full_name(self):
        return self.user.get_full_name()

    @property
    def initials(self):
        full_name = self.full_name
        name_parts = full_name.split() if full_name else []
        return ''.join(p[0] for p in name_parts if p) if name_parts else ''

    @property
    def title(self):
        try:
            from userManagement.modelsComponents.userRole import UserRole
            active_role = UserRole.objects.filter(
                user=self.user
            ).filter(
                models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=timezone.now())
            ).select_related('role').order_by('-assigned_at').first()
            if active_role and active_role.role:
                return active_role.role.name
        except Exception:
            pass

        role_obj = self.user.roles.first()
        return role_obj.name if role_obj else ''

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
    
    def approve(self, user, comments=''):
        """Record approval from this member"""
        with transaction.atomic():
            member = BatchApprovalMember.objects.select_for_update().select_related('approval_group__batch', 'user').get(pk=self.pk)

            if member.has_approved:
                logger.info(f"Member {member.id} already approved, skipping")
                return False

            if user != member.user:
                raise PermissionError(f"User {user} is not authorized to approve for {member.user}")

            member.has_approved = True
            member.approved_at = timezone.now()
            member.comments = comments
            member.save(update_fields=['has_approved', 'approved_at', 'comments'])
            
            logger.info(f"Member {member.id} approved | Group: {member.approval_group.id} | Batch: {member.approval_group.batch.id}")

            # Get the approval group and check if group is complete
            group = member.approval_group
            group.check_and_update_status()
            return True


class BatchSupportingDocument(models.Model):
    """
    Supporting documents attached to a batch
    """
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='supporting_documents')
    label = models.CharField(max_length=200)
    original_filename = models.CharField(max_length=255)
    file_size = models.PositiveIntegerField(default=0)
    file_type = models.CharField(max_length=20)
    file_hash = models.CharField(max_length=64, blank=True)
    document_data = models.BinaryField(blank=True, null=True)
    
    version = models.PositiveIntegerField(default=1)
    
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='uploaded_documents')
    uploaded_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        db_table = 'batch_supporting_documents'
        ordering = ['-uploaded_at']
        indexes = [
            models.Index(fields=['batch', 'uploaded_at']),
            models.Index(fields=['uploaded_by']),
        ]
    
    def __str__(self):
        return f"{self.batch.reference_number} - {self.label}"
    
    def save(self, *args, **kwargs):
        if self.document_data and not self.file_size:
            self.file_size = len(self.document_data)
            if not self.file_type and self.original_filename:
                self.file_type = self.original_filename.rsplit('.', 1)[-1].lower()
        super().save(*args, **kwargs)


class BatchAuditLog(models.Model):
    """
    Audit trail for all batch actions
    """
    
    class Action(models.TextChoices):
        CREATE = 'create', 'Batch Created'
        UPDATE = 'update', 'Batch Updated'
        SUBMIT = 'submit', 'Batch Submitted'
        APPROVE_GROUP = 'approve_group', 'Group Approved'
        APPROVE_MEMBER = 'approve_member', 'Member Approved'
        APPROVE = 'approve', 'Batch Approved'
        REJECT = 'reject', 'Batch Rejected'
        PROCESS = 'process', 'Batch Processed'
        UPLOAD_DOCUMENT = 'upload_document', 'Document Uploaded'
        DELETE_DOCUMENT = 'delete_document', 'Document Deleted'
        DOWNLOAD_CSV = 'download_csv', 'CSV Downloaded'
        VALIDATE_TRANSACTION = 'validate_transaction', 'Transaction Validated'
        PROCESS_TRANSACTION = 'process_transaction', 'Transaction Processed'
        CANCEL = 'cancel', 'Batch Cancelled'
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='audit_logs')
    action = models.CharField(max_length=50, choices=Action.choices)
    performed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='batch_audit_logs')
    performed_at = models.DateTimeField(auto_now_add=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=500, blank=True)
    session_id = models.CharField(max_length=100, blank=True)
    request_id = models.UUIDField(default=uuid.uuid4, editable=False)
    details = models.JSONField(default=dict, blank=True)
    previous_state = models.JSONField(default=dict, blank=True)
    new_state = models.JSONField(default=dict, blank=True)
    
    is_reviewed = models.BooleanField(default=False)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='reviewed_logs')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_comments = models.TextField(blank=True)
    
    class Meta:
        db_table = 'batch_audit_logs'
        ordering = ['-performed_at']
        indexes = [
            models.Index(fields=['batch', '-performed_at']),
            models.Index(fields=['performed_by', '-performed_at']),
            models.Index(fields=['action', 'performed_at']),
            models.Index(fields=['request_id']),
            models.Index(fields=['performed_at']),
        ]
    
    def __str__(self):
        return f"{self.batch.reference_number} - {self.get_action_display()} by {self.performed_by}"
    
    @classmethod
    def log_action(cls, batch, action, performed_by, ip_address=None, user_agent=None, 
                   session_id=None, details=None, previous_state=None, new_state=None):
        return cls.objects.create(
            batch=batch,
            action=action,
            performed_by=performed_by,
            ip_address=ip_address or '',
            user_agent=user_agent or '',
            session_id=session_id or '',
            details=details or {},
            previous_state=previous_state or {},
            new_state=new_state or {}
        )


class BatchComment(models.Model):
    """
    Comments and discussions on batches
    """
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='comments')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='batch_comments')
    comment = models.TextField()
    
    parent = models.ForeignKey('self', on_delete=models.CASCADE, null=True, blank=True, related_name='replies')
    mentioned_users = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name='mentioned_in_comments')
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    edited_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='edited_comments')
    edited_at = models.DateTimeField(null=True, blank=True)
    is_deleted = models.BooleanField(default=False)
    deleted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='deleted_comments')
    deleted_at = models.DateTimeField(null=True, blank=True)
    
    class Meta:
        db_table = 'batch_comments'
        ordering = ['created_at']
        indexes = [
            models.Index(fields=['batch', 'created_at']),
            models.Index(fields=['user', 'created_at']),
            models.Index(fields=['parent']),
        ]
    
    def __str__(self):
        return f"Comment by {self.user} on {self.batch.reference_number}"
    
    def edit(self, new_comment, user):
        old_comment = self.comment
        self.comment = new_comment
        self.edited_by = user
        self.edited_at = timezone.now()
        self.save()
    
    def soft_delete(self, user):
        self.is_deleted = True
        self.deleted_by = user
        self.deleted_at = timezone.now()
        self.save()