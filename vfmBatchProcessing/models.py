# models.py - Complete version with all models

import uuid
import logging
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator, FileExtensionValidator
from django.db import models
from django.db import transaction
from django.db.models.functions import Lower
from django.utils import timezone

logger = logging.getLogger(__name__)

class RejectionType(models.TextChoices):
        CORRECTION = 'correction', 'Returned for Correction'
        FINAL = 'final', 'Fully Rejected'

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
    is_reviewer = models.BooleanField(
        'Reviewer',
        default=False,
        help_text='Reviewers remain in the approver roster but are not attached to new batches by default.',
    )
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

    # Keep rejection outcomes alongside the other Batch state enums.  The
    # rejection workflow, dashboard, and services all reference this as
    # ``Batch.RejectionType``.
    RejectionType = RejectionType

    class PaymentType(models.TextChoices):
        BATCH_PAYMENT_VOUCHER = 'batch_payment_voucher', 'Payment Voucher'
        MOBILE_FEE_CHARGES    = 'mobile_fee_charges',    'Mobile fee charges'
        SALARY              = 'salary',              'Salary & Wages Payment'
        STAFF_LOAN          = 'staff_loan',          'Staff Loan Disbursement'
        LOAN_DISBURSEMENT   = 'loan_disbursement',   'Client Loan Disbursement'
        GROUP_LOAN          = 'group_loan',          'Group Loan Disbursement'
        BUSINESS_LOAN       = 'business_loan',       'Business Loan Disbursement'
        SUPPLIER            = 'supplier',            'Supplier & Vendor Payment'
        COMMISSION          = 'commission',          'Commission & Incentive Payment'
        REFUND              = 'refund',              'Customer Refund'
        SAVINGS_WITHDRAWAL  = 'savings_withdrawal',  'Savings Withdrawal Payment'
        CUSTOMER_SETTLEMENT = 'customer_settlement', 'Customer Settlement Payment'
        OPERATIONAL         = 'operational',         'Operational Expense Payment'
        UTILITY             = 'utility',             'Utility & Bills Payment'
        OTHER               = 'other',               'Other Payment Type'

    class Status(models.TextChoices):
        DRAFT            = 'draft',            'Draft'
        PENDING_APPROVAL = 'pending_approval', 'Pending Approval'
        # PROCESSING is the intermediate state set atomically by
        # send_batch_to_t24() before any network call is made.
        # It acts as the DB-level lock that prevents double-sending:
        # any concurrent request that reads PROCESSING will be rejected
        # immediately by _claim_batch_for_processing().
        PROCESSING       = 'processing',       'Processing'
        PENDING_RETRY    = 'pending_retry',    'Pending Retry'
        APPROVED         = 'approved',         'Approved'
        REJECTED         = 'rejected',         'Rejected'
        PROCESSED        = 'processed',        'Processed'
        COMPLETED        = 'completed',        'Completed'
        FAILED           = 'failed',           'Failed'
        CANCELLED        = 'cancelled',        'Cancelled'

    class ApprovalWorkflowState(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        PENDING = 'pending', 'Pending Approval'
        FULLY_APPROVED = 'fully_approved', 'Fully Approved'
        REJECTED = 'rejected', 'Rejected'
        CANCELLED = 'cancelled', 'Cancelled'

    class ProcessingWorkflowState(models.TextChoices):
        PROCESSING = 'processing', 'Processing'
        COMPLETED = 'completed', 'Completed'
        FAILED = 'failed', 'Failed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=300, default='Untitled Batch')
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
    original_upload_content = models.BinaryField(blank=True, null=True)
    original_upload_hash = models.CharField(max_length=64, blank=True)

    total_transactions = models.PositiveIntegerField(default=0)
    valid_transactions = models.PositiveIntegerField(default=0)
    invalid_transactions = models.PositiveIntegerField(default=0)

    status = models.CharField(max_length=50, choices=Status.choices, default=Status.DRAFT)
    approval_workflow_state = models.CharField(
        max_length=30,
        choices=ApprovalWorkflowState.choices,
        default=ApprovalWorkflowState.DRAFT,
        db_index=True,
    )
    processing_workflow_state = models.CharField(
        max_length=30,
        choices=ProcessingWorkflowState.choices,
        default=ProcessingWorkflowState.PROCESSING,
        db_index=True,
    )
    t24_last_error = models.TextField(blank=True, default='')
    t24_last_error_at = models.DateTimeField(null=True, blank=True)
    t24_retry_count = models.PositiveSmallIntegerField(default=0)
    t24_next_retry_at = models.DateTimeField(null=True, blank=True)
    t24_submission_queued_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='batches')
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='updated_batches',
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    last_approval_reminder_sent_at = models.DateTimeField(null=True, blank=True)
    approval_reminder_count = models.PositiveIntegerField(default=0)
    rejection_reason = models.TextField(blank=True, default='')
    rejection_type = models.CharField(max_length=20, choices=RejectionType.choices, blank=True, default='')
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='rejected_batches',
    )
    rejection_count = models.PositiveIntegerField(default=0)
    # -------------------------------------------------------------------------
    # T24 tracking fields
    # -------------------------------------------------------------------------
    # t24_csv_filename: the exact CSV filename written to BATCHPROCESS/ on the T24
    #   server. Persisted to the DB AFTER the upload succeeds so retries do not
    #   block on a filename that was never actually sent.
    #
    # t24_submitted_at: timestamp of when the CSV file was generated and sent.
    #   Useful for audit and for diagnosing stuck batches.
    #
    # Both fields are written by t24_integration._save_csv_filename().
    # -------------------------------------------------------------------------
    t24_csv_filename = models.CharField(
        max_length=255,
        blank=True,
        default='',
        help_text=(
            'CSV filename uploaded to T24 BATCHPROCESS/. '
            'Recorded after successful upload.'
        ),
    )
    t24_submitted_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text='Timestamp when the CSV file was submitted to T24.',
    )

    class Meta:
        db_table = 'batches'
        ordering = ['-created_at']
        indexes = [
            # Supports the batch-list page's default newest-first page scan.
            models.Index(fields=['-created_at'], name='batches_created_8c824_idx'),
            models.Index(fields=['status', '-created_at']),
            # Supports its payment-type filter, and the combined status +
            # payment-type filter, while preserving newest-first pagination.
            models.Index(fields=['payment_type', '-created_at'], name='batches_payment_5831c_idx'),
            models.Index(fields=['status', 'payment_type', '-created_at'], name='batches_status_pmt_8a16e_idx'),
            models.Index(fields=['created_by', 'status']),
            models.Index(fields=['approval_workflow_state', '-created_at']),
            models.Index(fields=['t24_next_retry_at']),
            models.Index(fields=['processing_workflow_state']),
            models.Index(fields=['updated_at']),
        ]
        constraints = [
            models.UniqueConstraint(Lower('name'), name='unique_batch_name_ci'),
        ]

    def __str__(self):
        return f"{self.reference_number} - {self.name}"

    def save(self, *args, **kwargs):
        from vfmSuite.middleware import get_current_user

        current_user = get_current_user()
        if current_user is not None and current_user.is_authenticated:
            self.updated_by = current_user
        elif self._state.adding and not self.updated_by_id and self.created_by_id:
            self.updated_by_id = self.created_by_id

        update_fields = kwargs.get('update_fields')
        if update_fields is not None:
            update_fields = set(update_fields)
            if update_fields:
                kwargs['update_fields'] = update_fields | {'updated_by'}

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
        """Update batch statistics from related transactions."""
        self.total_transactions = self.transactions.count()
        self.total_amount = self.transactions.aggregate(
            total=models.Sum('amount')
        )['total'] or Decimal('0.00')
        self.valid_transactions = self.transactions.filter(is_valid=True).count()
        self.invalid_transactions = self.transactions.filter(is_valid=False).count()
        self.save(update_fields=[
            'total_transactions', 'total_amount',
            'valid_transactions', 'invalid_transactions',
        ])

    def can_user_approve(self, user):
        """Check if user is in approval members for this batch."""
        return BatchApprovalMember.objects.filter(
            approval_group__batch=self,
            user=user,
            has_approved=False
        ).exists()

    def submit_for_approval(self, user):
        """Submit batch for approval."""
        if self.status != self.Status.DRAFT:
            raise ValueError(f"Cannot submit batch with status {self.status}")
        self.status = self.Status.PENDING_APPROVAL
        self.approval_workflow_state = self.ApprovalWorkflowState.PENDING
        self.processing_workflow_state = self.ProcessingWorkflowState.PROCESSING
        self.submitted_at = timezone.now()
        self.save()

    def approve(self, user):
        """
        Direct approve (bypasses T24 gate — use only for admin overrides).
        Normal approval flow goes through update_approval_status().
        """
        if self.status not in (self.Status.PENDING_APPROVAL, self.Status.PROCESSING):
            raise ValueError(f"Cannot approve batch with status {self.status}")
        self.status = self.Status.APPROVED
        self.save()

    def update_approval_status(self):
        """
        Promote the batch to APPROVED once every approval group is complete.

        Everything runs inside the caller's existing atomic block (opened by
        BatchApprovalMember.approve).  The final status transition uses a
        conditional UPDATE so only one concurrent caller can ever claim the
        batch — the row-count check makes the claim atomic and prevents both
        double-promotion and double T24 submission.
        """
        from django.db import transaction as db_transaction

        # Re-fetch the batch and all groups under the existing lock so we see
        # the freshest data written by this transaction.
        batch = Batch.objects.select_for_update().get(pk=self.pk)
        groups = list(
            BatchApprovalGroup.objects.select_for_update().filter(batch=batch)
        )

        logger.info(
            "Batch %s update_approval_status: %d groups | current status=%s",
            batch.id, len(groups), batch.status,
        )

        if not groups:
            logger.warning("Batch %s has no approval groups", batch.id)
            return False

        # Repair any stale group flags from actual approval counts.
        for group in groups:
            group_complete = group.approvals_count >= group.required_approvals
            if group.is_approved != group_complete:
                group.is_approved = group_complete
                group.approved_at = timezone.now() if group_complete else None
                group.save(update_fields=['is_approved', 'approved_at'])

        all_groups_approved = all(
            g.approvals_count >= g.required_approvals for g in groups
        )

        logger.info("Batch %s all_groups_approved=%s", batch.id, all_groups_approved)

        if not all_groups_approved:
            logger.info("Batch %s not all groups approved, returning", batch.id)
            return False

        if batch.status != Batch.Status.PENDING_APPROVAL:
            logger.info(
                "Batch %s not in PENDING_APPROVAL (current=%s), skipping",
                batch.id, batch.status,
            )
            return False

        # Atomic claim: only the first caller whose UPDATE touches a row wins.
        # Any concurrent call that already set t24_submission_queued_at will
        # match 0 rows and return False without queuing a second T24 task.
        now = timezone.now()
        claimed = Batch.objects.filter(
            pk=batch.pk,
            status=Batch.Status.PENDING_APPROVAL,
            t24_submission_queued_at__isnull=True,
        ).update(
            status=Batch.Status.APPROVED,
            approval_workflow_state=Batch.ApprovalWorkflowState.FULLY_APPROVED,
            processing_workflow_state=Batch.ProcessingWorkflowState.PROCESSING,
            t24_submission_queued_at=now,
            processed_at=now,
            updated_at=now,
        )

        if not claimed:
            logger.info(
                "Batch %s T24 submission already claimed by a concurrent request; skipping.",
                batch.id,
            )
            return False

        batch_id        = batch.id
        batch_reference = batch.reference_number

        from .realtime import broadcast_authoriser_batch_update
        from .tasks import submit_approved_batch_to_t24
        db_transaction.on_commit(
            lambda batch_id=batch_id: broadcast_authoriser_batch_update(
                batch_id, 'Batch fully approved; T24 submission queued'
            )
        )
        db_transaction.on_commit(
            lambda batch_id=batch_id: submit_approved_batch_to_t24.delay(str(batch_id))
        )

        logger.info("Batch %s TRANSITIONED to APPROVED; T24 submission queued.", batch_id)
        return True

    def reject(self, user, reason='', rejection_type=None):
        """
        rejection_type=CORRECTION: sends the batch back as an editable DRAFT,
            with approvals cleared for a fresh approval cycle on resubmission.
        rejection_type=FINAL: batch is permanently closed as CANCELLED —
            can never be edited or resubmitted.
        """
        if self.status not in (self.Status.PENDING_APPROVAL, self.Status.PROCESSING):
            raise ValueError(f"Cannot reject batch with status {self.status}")

        rejection_type = rejection_type or self.RejectionType.CORRECTION
        if rejection_type not in self.RejectionType.values:
            raise ValueError(f"Invalid rejection_type: {rejection_type}")

        self.rejection_reason = reason
        self.rejection_type = rejection_type
        self.rejected_at = timezone.now()
        self.rejected_by = user
        self.rejection_count = (self.rejection_count or 0) + 1

        if rejection_type == self.RejectionType.CORRECTION:
            self.status = self.Status.DRAFT
            self.approval_workflow_state = self.ApprovalWorkflowState.DRAFT
            self.processing_workflow_state = self.ProcessingWorkflowState.PROCESSING
            self.submitted_at = None
            BatchApprovalMember.objects.filter(approval_group__batch=self).update(
                has_approved=False, approved_at=None, comments='',
            )
            BatchApprovalGroup.objects.filter(batch=self).update(
                is_approved=False, approved_at=None,
            )
        else:
            self.status = self.Status.CANCELLED
            self.approval_workflow_state = self.ApprovalWorkflowState.REJECTED
            self.processing_workflow_state = self.ProcessingWorkflowState.FAILED

        self.save(update_fields=[
            'status', 'approval_workflow_state', 'processing_workflow_state',
            'rejection_reason', 'rejection_type', 'rejected_at', 'rejected_by',
            'rejection_count', 'submitted_at', 'updated_at',
        ])

    def process_batch(self, user):
        """Mark batch as processed after APPROVED."""
        if self.status != self.Status.APPROVED:
            raise ValueError(f"Cannot process batch with status {self.status}")
        self.status = self.Status.PROCESSED
        self.processing_workflow_state = self.ProcessingWorkflowState.COMPLETED
        self.processed_at = timezone.now()
        self.save()

    @property
    def approval_progress(self):
        groups = self.approval_groups.all()
        if not groups:
            return None
        total_groups     = groups.count()
        completed_groups = groups.filter(is_approved=True).count()
        return {
            'total_groups':     total_groups,
            'completed_groups': completed_groups,
            'percentage':       (completed_groups / total_groups * 100) if total_groups > 0 else 0,
        }


class BatchT24Submission(models.Model):
    """Durable audit record for each CSV submission attempt sent to T24."""

    class Status(models.TextChoices):
        CREATED = 'created', 'Created'
        UPLOADED = 'uploaded', 'Uploaded'
        RESULTS_APPLIED = 'results_applied', 'Results Applied'
        FAILED = 'failed', 'Failed'
        MANUAL_REVIEW = 'manual_review', 'Manual Review Required'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='t24_submissions')
    csv_filename = models.CharField(max_length=255, db_index=True)
    remote_path = models.CharField(max_length=500, blank=True)
    csv_sha256 = models.CharField(max_length=64, db_index=True)
    csv_message = models.TextField(help_text='Exact CSV payload submitted to T24.')
    transaction_count = models.PositiveIntegerField(default=0)
    status = models.CharField(max_length=30, choices=Status.choices, default=Status.CREATED)
    uploaded_at = models.DateTimeField(null=True, blank=True)
    results_received_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    error_message = models.TextField(blank=True)
    results_content = models.TextField(blank=True)
    results_file_data = models.BinaryField(blank=True, null=True)
    results_filename = models.CharField(max_length=255, blank=True)
    results_sha256 = models.CharField(max_length=64, blank=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'batch_t24_submissions'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['batch', '-created_at']),
            models.Index(fields=['status', 'uploaded_at']),
            models.Index(fields=['csv_filename']),
        ]
        constraints = [
            models.UniqueConstraint(fields=['batch'], name='unique_t24_submission_per_batch'),
        ]

    def __str__(self):
        return f"{self.batch.reference_number} - {self.csv_filename} ({self.status})"


class BatchT24ResultRecord(models.Model):
    """One parsed row from a T24 Results_for__<csv filename> result file."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='t24_result_records')
    submission = models.ForeignKey(BatchT24Submission, on_delete=models.CASCADE, related_name='result_records', null=True, blank=True)
    source_transaction = models.ForeignKey('BatchTransaction', on_delete=models.SET_NULL, related_name='t24_result_records', null=True, blank=True)
    result_file_name = models.CharField(max_length=255)
    row_number = models.PositiveIntegerField()
    raw_line = models.TextField()
    ft_id = models.CharField(max_length=100, db_index=True)
    status = models.CharField(max_length=20, default='success', db_index=True)
    success = models.BooleanField(default=False)
    error_message = models.TextField(blank=True)
    transaction_type = models.CharField(max_length=50, blank=True)
    debit_acct_no = models.CharField(max_length=50, blank=True)
    currency_mkt_dr = models.CharField(max_length=20, blank=True)
    debit_currency = models.CharField(max_length=10, blank=True)
    debit_amount = models.CharField(max_length=50, blank=True)
    debit_value_date = models.CharField(max_length=20, blank=True)
    debit_their_ref = models.CharField(max_length=120, blank=True)
    credit_their_ref = models.CharField(max_length=120, blank=True)
    credit_acct_no = models.CharField(max_length=50, blank=True)
    currency_mkt_cr = models.CharField(max_length=20, blank=True)
    credit_currency = models.CharField(max_length=10, blank=True)
    credit_value_date = models.CharField(max_length=20, blank=True)
    processing_date = models.CharField(max_length=20, blank=True)
    ordering_bank = models.CharField(max_length=80, blank=True)
    charge_com_display = models.CharField(max_length=20, blank=True)
    commission_code = models.CharField(max_length=50, blank=True)
    charge_code = models.CharField(max_length=50, blank=True)
    profit_centre_dept = models.CharField(max_length=50, blank=True)
    return_to_dept = models.CharField(max_length=20, blank=True)
    fed_funds = models.CharField(max_length=20, blank=True)
    position_type = models.CharField(max_length=30, blank=True)
    dr_full_name = models.CharField(max_length=255, blank=True)
    dr_work_bal = models.CharField(max_length=80, blank=True)
    cr_full_name = models.CharField(max_length=255, blank=True)
    cr_work_bal = models.CharField(max_length=80, blank=True)
    acct_type = models.CharField(max_length=100, blank=True)
    amount_debited = models.CharField(max_length=80, blank=True)
    amount_credited = models.CharField(max_length=80, blank=True)
    credit_amount = models.CharField(max_length=80, blank=True)
    credit_comp_code = models.CharField(max_length=50, blank=True)
    debit_comp_code = models.CharField(max_length=50, blank=True)
    loc_amt_debited = models.CharField(max_length=80, blank=True)
    loc_amt_credited = models.CharField(max_length=80, blank=True)
    cust_group_level = models.CharField(max_length=50, blank=True)
    credit_customer = models.CharField(max_length=80, blank=True)
    dr_advice_reqd_y_n = models.CharField(max_length=20, blank=True)
    cr_advice_reqd_y_n = models.CharField(max_length=20, blank=True)
    tot_rec_comm = models.CharField(max_length=80, blank=True)
    tot_rec_comm_lcl = models.CharField(max_length=80, blank=True)
    tot_rec_chg = models.CharField(max_length=80, blank=True)
    tot_rec_chg_lcl = models.CharField(max_length=80, blank=True)
    rate_fixing = models.CharField(max_length=20, blank=True)
    tot_rec_chg_crccy = models.CharField(max_length=80, blank=True)
    tot_snd_chg_crccy = models.CharField(max_length=80, blank=True)
    auth_date = models.CharField(max_length=20, blank=True)
    stmt_nos = models.CharField(max_length=120, blank=True)
    stmt_nos_2 = models.CharField(max_length=120, blank=True)
    curr_no = models.CharField(max_length=20, blank=True)
    inputter = models.CharField(max_length=255, blank=True)
    date_time = models.CharField(max_length=50, blank=True)
    authoriser = models.CharField(max_length=255, blank=True)
    co_code = models.CharField(max_length=50, blank=True)
    dept_code = models.CharField(max_length=50, blank=True)
    extra_fields = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'batch_t24_result_records'
        ordering = ['batch', 'row_number']
        constraints = [
            models.UniqueConstraint(fields=['batch', 'result_file_name', 'row_number'], name='uniq_t24_result_batch_file_row'),
            models.UniqueConstraint(fields=['batch', 'ft_id'], name='uniq_t24_result_batch_ft_id'),
        ]
        indexes = [
            models.Index(fields=['batch', 'row_number']),
            models.Index(fields=['batch', 'success'], name='batch_t24_rec_suc_19fca_idx'),
            models.Index(fields=['result_file_name']),
            models.Index(fields=['credit_acct_no']),
            models.Index(fields=['debit_their_ref']),
        ]

    def __str__(self):
        return f"{self.batch.reference_number} row {self.row_number}: {self.ft_id}"


class BatchTransaction(models.Model):
    """
    Individual transaction from CSV.
    Format: source_account, credited_account, amount, reference
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='transactions')

    source_account      = models.CharField(max_length=50, db_index=True)
    credited_account = models.CharField(max_length=50, db_index=True, db_column='beneficiary_account')
    amount              = models.DecimalField(
        max_digits=20, decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    reference = models.CharField(max_length=100, db_index=True)

    beneficiary_name = models.CharField(max_length=200, blank=True)
    narration        = models.TextField(blank=True)

    row_number        = models.PositiveIntegerField()
    is_valid          = models.BooleanField(default=True)
    validation_errors = models.JSONField(default=list, blank=True)

    validated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True, related_name='validated_transactions',
    )
    validated_at = models.DateTimeField(null=True, blank=True)

    status = models.CharField(max_length=20, default='pending', choices=[
        ('pending',    'Pending'),
        ('processing', 'Processing'),
        ('completed',  'Completed'),
        ('failed',     'Failed'),
    ])
    processing_message = models.CharField(max_length=500, blank=True)
    processed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True, related_name='processed_transactions',
    )
    processed_at = models.DateTimeField(null=True, blank=True)

    external_reference   = models.CharField(max_length=100, blank=True)
    reconciliation_status = models.CharField(max_length=20, default='pending', choices=[
        ('pending',    'Pending'),
        ('matched',    'Matched'),
        ('reconciled', 'Reconciled'),
        ('failed',     'Failed'),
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
            models.Index(fields=['credited_account']),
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
        if not self.credited_account:
            errors.append("Credited account is required")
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
    group_name = models.CharField(max_length=1000)
    is_automatic_roster = models.BooleanField(
        default=False,
        editable=False,
        help_text='Identifies the approval group maintained from the active Batch Approver roster.',
    )
    required_approvals = models.PositiveIntegerField(
        default=1, validators=[MinValueValidator(1), MaxValueValidator(10)]
    )

    is_approved = models.BooleanField(default=False)
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True, related_name='approved_groups',
    )

    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name='created_approval_groups',
    )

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
        """
        Mark this group approved if it has reached its minimum, then ask the
        batch whether it can now transition to APPROVED (via T24).

        Must be called from within an existing atomic block so the group flag
        update and the batch promotion are part of the same transaction.
        """
        group = BatchApprovalGroup.objects.select_for_update().get(pk=self.pk)
        approvals = group.approvals_count
        required  = group.required_approvals

        logger.info(
            "Group %s check_and_update_status: %s/%s | is_approved=%s",
            group.id, approvals, required, group.is_approved,
        )

        if not group.is_approved and approvals >= required:
            group.is_approved = True
            group.approved_at = timezone.now()
            group.save(update_fields=['is_approved', 'approved_at'])
            logger.info("Group %s marked as APPROVED", group.id)

        logger.info("Group %s calling batch.update_approval_status()", group.id)
        group.batch.update_approval_status()


class BatchApprovalMember(models.Model):
    """
    Individual approver within a group.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    approval_group = models.ForeignKey(
        BatchApprovalGroup, on_delete=models.CASCADE, related_name='members'
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name='batch_approval_members',
    )

    has_approved = models.BooleanField(default=False)
    approved_at  = models.DateTimeField(null=True, blank=True)
    comments     = models.TextField(blank=True)

    delegated_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True, related_name='delegated_approvals',
    )
    delegated_at = models.DateTimeField(null=True, blank=True)
    delegated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True, related_name='delegations_made',
    )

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
        full_name  = self.full_name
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

    def approve(self, user, comments='', request=None):
        """
        Record approval from this member and immediately check whether the
        group / batch can now be promoted — all inside a single atomic block
        so there is no window between the member save and the status check.
        """
        with transaction.atomic():
            member = (
                BatchApprovalMember.objects
                .select_for_update()
                .select_related('approval_group__batch', 'user')
                .get(pk=self.pk)
            )

            if member.has_approved:
                logger.info("Member %s already approved, skipping", member.id)
                return False

            if user != member.user:
                raise PermissionError(
                    f"User {user} is not authorized to approve for {member.user}"
                )

            member.has_approved = True
            member.approved_at  = timezone.now()
            member.comments     = comments
            member.save(update_fields=['has_approved', 'approved_at', 'comments'])

            group    = member.approval_group
            batch    = group.batch
            batch_id = group.batch_id
            BatchAuditLog.log_action(
                batch=batch,
                action=BatchAuditLog.Action.APPROVE_MEMBER,
                performed_by=user,
                ip_address=(request.META.get('REMOTE_ADDR') if request else None),
                user_agent=(request.META.get('HTTP_USER_AGENT', '')[:500] if request else ''),
                session_id=(request.session.session_key if request and hasattr(request, 'session') else ''),
                details={
                    'approval_member_id': str(member.id),
                    'approval_group_id': str(group.id),
                    'approval_group_name': group.group_name,
                    'comments': comments,
                },
                previous_state={'has_approved': False},
                new_state={'has_approved': True, 'approved_at': member.approved_at.isoformat()},
            )
            logger.info(
                "Member %s approved | Group: %s | Batch: %s",
                member.id, group.id, batch_id,
            )

            # Run group/batch status checks inside the same transaction so the
            # member save and the promotion are atomic — no race window.
            group.check_and_update_status()

        return True


class BatchSupportingDocument(models.Model):
    """
    Supporting documents attached to a batch.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='supporting_documents')
    label             = models.CharField(max_length=200)
    original_filename = models.CharField(max_length=255)
    file_size         = models.PositiveIntegerField(default=0)
    file_type         = models.CharField(max_length=20)
    file_hash         = models.CharField(max_length=64, blank=True)
    document_data     = models.BinaryField(blank=True, null=True)

    version = models.PositiveIntegerField(default=1)

    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name='uploaded_documents',
    )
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
    Audit trail for all batch actions.
    """

    class Action(models.TextChoices):
        CREATE               = 'create',               'Batch Created'
        UPDATE               = 'update',               'Batch Updated'
        SUBMIT               = 'submit',               'Batch Submitted'
        APPROVE_GROUP        = 'approve_group',        'Group Approved'
        APPROVE_MEMBER       = 'approve_member',       'Member Approved'
        APPROVE              = 'approve',              'Batch Approved'
        REJECT               = 'reject',               'Batch Rejected'
        PROCESS              = 'process',              'Batch Processed'
        UPLOAD_DOCUMENT      = 'upload_document',      'Document Uploaded'
        DELETE_DOCUMENT      = 'delete_document',      'Document Deleted'
        DOWNLOAD_CSV         = 'download_csv',         'CSV Downloaded'
        VALIDATE_TRANSACTION = 'validate_transaction', 'Transaction Validated'
        PROCESS_TRANSACTION  = 'process_transaction',  'Transaction Processed'
        CANCEL               = 'cancel',               'Batch Cancelled'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch        = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='audit_logs')
    action       = models.CharField(max_length=50, choices=Action.choices)
    performed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name='batch_audit_logs',
    )
    performed_at = models.DateTimeField(auto_now_add=True)
    ip_address   = models.GenericIPAddressField(null=True, blank=True)
    user_agent   = models.CharField(max_length=500, blank=True)
    session_id   = models.CharField(max_length=100, blank=True)
    request_id   = models.UUIDField(default=uuid.uuid4, editable=False)
    details        = models.JSONField(default=dict, blank=True)
    previous_state = models.JSONField(default=dict, blank=True)
    new_state      = models.JSONField(default=dict, blank=True)

    is_reviewed     = models.BooleanField(default=False)
    reviewed_by     = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True, related_name='reviewed_logs',
    )
    reviewed_at      = models.DateTimeField(null=True, blank=True)
    review_comments  = models.TextField(blank=True)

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
        return (
            f"{self.batch.reference_number} - "
            f"{self.get_action_display()} by {self.performed_by}"
        )

    @classmethod
    def log_action(cls, batch, action, performed_by, ip_address=None, user_agent=None,
                   session_id=None, details=None, previous_state=None, new_state=None):
        return cls.objects.create(
            batch          = batch,
            action         = action,
            performed_by   = performed_by,
            ip_address     = ip_address or '',
            user_agent     = user_agent or '',
            session_id     = session_id or '',
            details        = details or {},
            previous_state = previous_state or {},
            new_state      = new_state or {},
        )


class BatchNotification(models.Model):
    """In-app notification shown in the batch-processing header."""

    class NotificationType(models.TextChoices):
        INFO = 'info', 'Info'
        SUCCESS = 'success', 'Success'
        WARNING = 'warning', 'Warning'
        ERROR = 'error', 'Error'
        REMINDER = 'reminder', 'Reminder'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='batch_notifications')
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, null=True, blank=True, related_name='notifications')
    notification_type = models.CharField(max_length=20, choices=NotificationType.choices, default=NotificationType.INFO)
    title = models.CharField(max_length=160)
    message = models.TextField()
    url = models.CharField(max_length=500, blank=True)
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'batch_notifications'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', 'is_read', '-created_at']),
            models.Index(fields=['batch', '-created_at']),
        ]

    def mark_read(self):
        if not self.is_read:
            self.is_read = True
            self.read_at = timezone.now()
            self.save(update_fields=['is_read', 'read_at'])

    def __str__(self):
        return f'{self.title} - {self.user}'


class FeatureTour(models.Model):
    """Record a user's tour completion or a global tour dismissal."""

    FEATURE_CHOICES = [
        ('batch_reversal_v3', 'Batch reversal'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='seen_features',
        null=True,
        blank=True,
        help_text='Leave blank to dismiss this tour for every user.',
    )
    feature_key = models.CharField(max_length=100, choices=FEATURE_CHOICES)
    seen_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'batch_user_feature_seen'
        verbose_name = 'Feature tour'
        verbose_name_plural = 'Feature tours'
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'feature_key'],
                condition=models.Q(user__isnull=False),
                name='batch_user_feature_seen_unique',
            ),
            models.UniqueConstraint(
                fields=['feature_key'],
                condition=models.Q(user__isnull=True),
                name='batch_user_feature_seen_global_unique',
            ),
        ]

    def __str__(self):
        if self.user_id is None:
            return f'{self.get_feature_key_display()} dismissed for all users'
        return f'{self.user} saw {self.feature_key}'


class GroupNotificationEmail(models.Model):
    """Global group email addresses that receive notifications for all batches."""

    class EventType(models.TextChoices):
        CREATED   = 'created',   'New batch created'
        COMPLETED = 'completed', 'Batch completed'

    id      = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    address = models.EmailField(max_length=254)
    types   = models.JSONField(default=list, help_text='List of event types: created, completed')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'batch_group_notification_emails'
        ordering = ['created_at']

    def __str__(self):
        return f'{self.address} ({", ".join(self.types)})'


class EmailOutbox(models.Model):
    """Durable outbox for all batch notification emails. Retried by Celery beat."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        SENT    = 'sent',    'Sent'
        FAILED  = 'failed',  'Failed'

    id           = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    category     = models.CharField(max_length=60, db_index=True)
    recipient    = models.EmailField(max_length=254)
    subject      = models.CharField(max_length=255)
    html_body    = models.TextField()
    text_body    = models.TextField()
    from_email   = models.CharField(max_length=255)
    reply_to     = models.CharField(max_length=255, blank=True)
    headers      = models.JSONField(default=dict)
    status       = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    retry_count  = models.PositiveSmallIntegerField(default=0)
    max_retries  = models.PositiveSmallIntegerField(default=5)
    last_error   = models.TextField(blank=True)
    send_after   = models.DateTimeField(default=timezone.now, db_index=True)
    sent_at      = models.DateTimeField(null=True, blank=True)
    created_at   = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'batch_email_outbox'
        indexes  = [
            models.Index(fields=['status', 'send_after']),
        ]

    def __str__(self):
        return f'{self.category} → {self.recipient} [{self.status}]'


class BatchComment(models.Model):
    """
    Comments and discussions on batches.
    """

    id    = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name='comments')
    user  = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name='batch_comments',
    )
    comment = models.TextField()

    parent = models.ForeignKey(
        'self', on_delete=models.CASCADE, null=True, blank=True, related_name='replies'
    )
    mentioned_users = models.ManyToManyField(
        settings.AUTH_USER_MODEL, blank=True, related_name='mentioned_in_comments'
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    edited_by  = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True, related_name='edited_comments',
    )
    edited_at  = models.DateTimeField(null=True, blank=True)
    is_deleted = models.BooleanField(default=False)
    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        null=True, blank=True, related_name='deleted_comments',
    )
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
        self.comment   = new_comment
        self.edited_by = user
        self.edited_at = timezone.now()
        self.save()

    def soft_delete(self, user):
        self.is_deleted = True
        self.deleted_by = user
        self.deleted_at = timezone.now()
        self.save()
