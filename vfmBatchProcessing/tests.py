from datetime import timedelta
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from .models import Batch
from .tasks import (
    calculate_t24_retry_delay,
    check_t24_reachability_and_retry_pending_batches,
    is_retryable_t24_error,
    retry_due_t24_submissions,
    submit_approved_batch_to_t24,
)


User = get_user_model()


class T24RetryWorkflowTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='tester',
            email='tester@example.com',
            first_name='Test',
            last_name='User',
            password='pass12345',
        )

    def create_batch(self, **kwargs):
        defaults = {
            'name': 'Retry Test Batch',
            'reference_number': '',
            'created_by': self.user,
            'status': Batch.Status.APPROVED,
            'processing_workflow_state': Batch.ProcessingWorkflowState.PROCESSING,
        }
        defaults.update(kwargs)
        return Batch.objects.create(**defaults)

    def test_retry_delay_grows_with_attempts(self):
        with patch('vfmBatchProcessing.tasks.random.randint', return_value=0):
            self.assertEqual(calculate_t24_retry_delay(1), 60)
            self.assertEqual(calculate_t24_retry_delay(2), 300)

    def test_retryable_t24_error_detection(self):
        self.assertTrue(is_retryable_t24_error(RuntimeError('Cannot connect to T24 server: timed out')))
        self.assertFalse(is_retryable_t24_error(RuntimeError('CSV was invalid')))

    def test_submit_task_records_filename_only_after_upload(self):
        batch = self.create_batch()

        def fake_send(batch_obj, wait_for_results=False):
            self.assertEqual(batch_obj.t24_csv_filename, '')
            batch_obj.status = Batch.Status.PROCESSING
            batch_obj.save(update_fields=['status', 'updated_at'])
            return (1, 0)

        with patch('vfmBatchProcessing.t24_integration.send_batch_to_t24', side_effect=fake_send), patch(
            'vfmBatchProcessing.tasks.broadcast_authoriser_batch_update'
        ):
            submit_approved_batch_to_t24(str(batch.id))

        batch.refresh_from_db()
        self.assertEqual(batch.status, Batch.Status.APPROVED)
        self.assertNotEqual(batch.t24_csv_filename, '')

    def test_submit_task_skips_when_filename_already_exists(self):
        batch = self.create_batch(t24_csv_filename='already_sent.csv')

        with patch('vfmBatchProcessing.t24_integration.send_batch_to_t24') as send_mock, patch(
            'vfmBatchProcessing.tasks.broadcast_authoriser_batch_update'
        ):
            result = submit_approved_batch_to_t24(str(batch.id))

        send_mock.assert_not_called()
        self.assertTrue(result['duplicate_prevented'])

    def test_submit_task_marks_pending_retry_on_connectivity_failure(self):
        batch = self.create_batch()

        with patch(
            'vfmBatchProcessing.t24_integration.send_batch_to_t24',
            side_effect=RuntimeError('Cannot connect to T24 server: connection timed out'),
        ), patch('vfmBatchProcessing.tasks.broadcast_authoriser_batch_update'):
            with self.assertRaises(RuntimeError):
                submit_approved_batch_to_t24(str(batch.id))

        batch.refresh_from_db()
        self.assertEqual(batch.status, Batch.Status.PENDING_RETRY)
        self.assertEqual(batch.t24_retry_count, 1)
        self.assertIsNotNone(batch.t24_next_retry_at)

    def test_retry_due_task_only_queues_due_batches(self):
        due = Batch.objects.create(
            name='Due Retry Batch',
            created_by=self.user,
            status=Batch.Status.PENDING_RETRY,
            processing_workflow_state=Batch.ProcessingWorkflowState.FAILED,
            t24_retry_count=1,
            t24_next_retry_at=timezone.now() - timedelta(minutes=5),
        )
        Batch.objects.create(
            name='Future Retry Batch',
            created_by=self.user,
            status=Batch.Status.PENDING_RETRY,
            processing_workflow_state=Batch.ProcessingWorkflowState.FAILED,
            t24_retry_count=1,
            t24_next_retry_at=timezone.now() + timedelta(minutes=5),
        )

        with patch('vfmBatchProcessing.tasks.submit_approved_batch_to_t24.delay') as delay_mock:
            summary = retry_due_t24_submissions()

        delay_mock.assert_called_once_with(str(due.id))
        self.assertEqual(summary['queued'], 1)

    def test_healthcheck_triggers_retry_sweep_when_t24_is_reachable(self):
        fake_client = MagicMock()
        due = Batch.objects.create(
            name='Due Retry Batch',
            created_by=self.user,
            status=Batch.Status.PENDING_RETRY,
            processing_workflow_state=Batch.ProcessingWorkflowState.FAILED,
            t24_retry_count=1,
            t24_next_retry_at=timezone.now() - timedelta(minutes=5),
        )

        with patch('vfmBatchProcessing.tasks._get_ssh_client', return_value=fake_client), patch(
            'vfmBatchProcessing.tasks.submit_approved_batch_to_t24.delay'
        ) as delay_mock, self.assertLogs('vfmBatchProcessing.tasks', level='INFO') as logs:
            result = check_t24_reachability_and_retry_pending_batches()

        fake_client.close.assert_called()
        delay_mock.assert_called_once_with(str(due.id))
        self.assertTrue(result['reachable'])
        self.assertEqual(result['due'], 1)
        self.assertEqual(result['queued'], 1)
        self.assertEqual(result['batch_ids'], [str(due.id)])
        log_output = '\n'.join(logs.output)
        self.assertIn('T24 health check starting: 1 pending retry batch(es) due for submission', log_output)
        self.assertIn('queued 1 of 1 due pending retry batch(es)', log_output)