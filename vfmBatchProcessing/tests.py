from datetime import timedelta
from decimal import Decimal
import io
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Batch, BatchApprover, BatchApprovalGroup, BatchApprovalMember, BatchAuditLog, BatchT24ResultRecord, BatchTransaction, FeatureTour, GroupNotificationEmail
from . import batch_services
from userManagement.modelsComponents.roles import Role
from userManagement.modelsComponents.userRole import UserRole
from .notifications import notify_batch_approval_otp
from .t24_integration import (
    _batch_t24_directory,
    _candidate_result_filenames,
    _validate_unique_batch_name_for_t24,
    build_csv_payload,
    insert_t24_result_records,
    parse_result_fields,
    parse_results_file,
)
from . import views as batch_views
from .tasks import (
    _result_file_is_complete_and_stable,
    calculate_t24_retry_delay,
    check_t24_reachability_and_retry_pending_batches,
    is_retryable_t24_error,
    retry_due_t24_submissions,
    submit_approved_batch_to_t24,
)


User = get_user_model()


class BatchCSVParserHeaderTests(TestCase):
    def test_batch_payment_voucher_allows_duplicate_transaction_references(self):
        csv_content = (
            'Debit Account,Credit Account,Credit Account Name,Transaction Amount,Transaction Reference\n'
            '10001,20002,Jane Doe,1500.50,REF001\n'
            '10001,20003,John Doe,750.25,REF001\n'
        )

        valid, message, _preview = batch_services.BatchCSVParser.validate_format(
            io.BytesIO(csv_content.encode('utf-8')),
            allow_duplicate_references=True,
        )
        self.assertTrue(valid, message)

        transactions = batch_services.BatchCSVParser.parse_csv(
            io.BytesIO(csv_content.encode('utf-8')),
            allow_duplicate_references=True,
        )
        self.assertTrue(all(transaction['is_valid'] for transaction in transactions))

    def test_non_voucher_batch_rejects_duplicate_references_when_saving_draft(self):
        user = User.objects.create_user(
            username='unique-reference-user',
            email='unique-reference@example.com',
            first_name='Unique',
            last_name='Reference',
            password='pass12345',
        )
        batch = Batch.objects.create(
            name='Unique Reference Draft',
            payment_type=Batch.PaymentType.SALARY,
            created_by=user,
        )

        statistics = batch_services.replace_batch_transactions(batch, [
            {
                'source_account': '10001',
                'credited_account': '20002',
                'beneficiary_name': 'Jane Doe',
                'amount': '1500.50',
                'reference': 'REF001',
            },
            {
                'source_account': '10001',
                'credited_account': '20003',
                'beneficiary_name': 'John Doe',
                'amount': '750.25',
                'reference': 'REF001',
            },
        ], user)

        self.assertEqual(statistics['invalid_transactions'], 1)
        self.assertEqual(batch.transactions.filter(is_valid=False).count(), 1)

    def test_parser_accepts_new_display_headers_and_maps_to_backend_fields(self):
        csv_content = (
            'Debit Account,Credit Account,Credit Account Name,Transaction Amount,Transaction Reference\n'
            '10001,20002,Jane Doe,1500.50,REF001\n'
        )

        valid, message, preview = batch_services.BatchCSVParser.validate_format(io.BytesIO(csv_content.encode('utf-8')))
        self.assertTrue(valid, message)
        transactions = batch_services.BatchCSVParser.parse_csv(io.BytesIO(csv_content.encode('utf-8')))

        self.assertEqual(preview, [['10001', '20002', 'Jane Doe', '1500.50', 'REF001']])
        self.assertEqual(transactions[0]['source_account'], '10001')
        self.assertEqual(transactions[0]['credited_account'], '20002')
        self.assertEqual(transactions[0]['credited_account_name'], 'Jane Doe')
        self.assertEqual(transactions[0]['amount'], '1500.50')
        self.assertEqual(transactions[0]['reference'], 'REF001')
        self.assertTrue(transactions[0]['is_valid'])

    def test_save_csv_to_batch_stores_canonical_headerless_t24_csv_only(self):
        batch = Batch.objects.create(
            name='Canonical T24 Store Test',
            reference_number='BATCH-CANONICAL-T24',
            created_by=User.objects.create_user(
                username='canonical_t24_user',
                email='canonical-t24@example.com',
                first_name='Canonical',
                last_name='T24',
                password='pass12345',
            ),
        )
        transactions = [
            {
                'source_account': '10049',
                'credited_account': '8010889',
                'credited_account_name': 'Dorothy Kachale',
                'amount': '1311550',
                'reference': 'REF-DOROTHY-001',
            }
        ]

        t24_csv = batch_services.build_t24_csv_text_from_transactions(transactions)
        batch_services.save_csv_to_batch(batch, t24_csv, 'template.xlsx', original_bytes=b'original excel bytes')
        batch.refresh_from_db()

        self.assertEqual(bytes(batch.csv_content).decode('utf-8'), '10049,8010889,1311550,REF-DOROTHY-001\n')
        self.assertNotIn('Dorothy Kachale', bytes(batch.csv_content).decode('utf-8'))
        self.assertNotIn('Debit Account', bytes(batch.csv_content).decode('utf-8'))
        self.assertEqual(bytes(batch.original_upload_content), b'original excel bytes')

    def test_t24_csv_preserves_uploaded_amount_without_rounding(self):
        csv_content = (
            'Debit Account,Credit Account,Credit Account Name,Transaction Amount,Transaction Reference\n'
            '10049,8010889,Dorothy Kachale,1311550.5678,REF-DOROTHY-001\n'
        )
        transactions = batch_services.BatchCSVParser.parse_csv(io.BytesIO(csv_content.encode('utf-8')))

        t24_csv = batch_services.build_t24_csv_text_from_transactions(transactions)

        self.assertEqual(t24_csv, '10049,8010889,1311550.5678,REF-DOROTHY-001\n')


class BatchCSVRemovalTests(TestCase):
    def test_owner_can_remove_uploaded_template_and_its_transactions(self):
        user = User.objects.create_user(
            username='csv-removal-user',
            email='csv-removal@example.com',
            first_name='CSV',
            last_name='Removal',
            password='pass12345',
        )
        batch = Batch.objects.create(
            name='CSV Removal Draft',
            created_by=user,
            status=Batch.Status.DRAFT,
            original_filename='BATCH.xlsx',
            file_size=123,
            file_hash='a' * 64,
            original_upload_hash='b' * 64,
            csv_content=b'10001,20002,10.00,REF-001\n',
            original_upload_content=b'Excel source bytes',
            total_transactions=1,
            valid_transactions=1,
            total_amount=Decimal('10.00'),
        )
        BatchTransaction.objects.create(
            batch=batch,
            source_account='10001',
            credited_account='20002',
            beneficiary_name='Test Beneficiary',
            amount=Decimal('10.00'),
            reference='REF-001',
            row_number=1,
        )

        self.client.force_login(user)
        response = self.client.post(
            reverse('vfmBatchProcessing:batch_remove_csv', kwargs={'batch_id': batch.id}),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])
        batch.refresh_from_db()
        self.assertIsNone(batch.csv_content)
        self.assertIsNone(batch.original_upload_content)
        self.assertEqual(batch.original_filename, '')
        self.assertEqual(batch.file_size, 0)
        self.assertEqual(batch.total_transactions, 0)
        self.assertEqual(batch.valid_transactions, 0)
        self.assertEqual(batch.invalid_transactions, 0)
        self.assertEqual(batch.total_amount, Decimal('0.00'))
        self.assertFalse(batch.transactions.exists())


class BatchAuditEndpointTests(TestCase):
    def test_audit_endpoint_uses_frontend_details_url_for_regular_user(self):
        user = User.objects.create_user(username='audit-user', email='audit-user@example.com', password='pass12345', first_name='Audit', last_name='User')
        batch = Batch.objects.create(name='Audit batch', reference_number='AUDIT-001', created_by=user)

        self.client.force_login(user)
        response = self.client.get(reverse('vfmBatchProcessing:api_batch_audit_logs', args=[batch.id]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['batch']['details_url'], reverse('vfmBatchProcessing:batch_transaction_details', args=[batch.id]))

    def test_audit_endpoint_uses_authoriser_frontend_details_url_for_approver(self):
        user = User.objects.create_user(username='audit-approver', email='audit-approver@example.com', password='pass12345', first_name='Audit', last_name='Approver')
        BatchApprover.objects.create(user=user, is_active=True)
        batch = Batch.objects.create(name='Authoriser audit batch', reference_number='AUDIT-002', created_by=user)

        self.client.force_login(user)
        response = self.client.get(reverse('vfmBatchProcessing:api_batch_audit_logs', args=[batch.id]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['batch']['details_url'], reverse('vfmBatchProcessing:authoriser_batch_transaction_details', args=[batch.id]))


class BatchResultRecordSearchTests(TestCase):
    def test_result_search_finds_records_beyond_first_page_before_paginating(self):
        user = User.objects.create_user(
            username='result-search-user',
            email='result-search@example.com',
            first_name='Result',
            last_name='Search',
            password='pass12345',
        )
        batch = Batch.objects.create(
            name='Result search batch',
            reference_number='BATCH-RESULT-SEARCH',
            created_by=user,
            status=Batch.Status.COMPLETED,
        )
        BatchT24ResultRecord.objects.bulk_create([
            BatchT24ResultRecord(
                batch=batch,
                result_file_name='search-results.csv',
                row_number=row_number,
                raw_line='',
                ft_id='FT-SEARCH-TARGET' if row_number == 30 else f'FT-SEARCH-{row_number}',
                cr_full_name='Unique Search Beneficiary' if row_number == 30 else f'Beneficiary {row_number}',
                success=True,
            )
            for row_number in range(1, 31)
        ])
        self.client.force_login(user)

        response = self.client.get(
            reverse('vfmBatchProcessing:api_batch_result_records', args=[batch.id]),
            {'status': 'all', 'page': 1, 'per_page': 25, 'search': 'unique search beneficiary'},
            HTTP_ACCEPT='application/json',
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['pagination']['total'], 1)
        self.assertEqual(payload['pagination']['page'], 1)
        self.assertEqual(len(payload['records']), 1)
        self.assertEqual(payload['records'][0]['ft'], 'FT-SEARCH-TARGET')

    def test_result_uses_credit_account_number_when_beneficiary_name_is_missing(self):
        user = User.objects.create_user(
            username='result-beneficiary-user',
            email='result-beneficiary@example.com',
            first_name='Result',
            last_name='Beneficiary',
            password='pass12345',
        )
        batch = Batch.objects.create(
            name='Result beneficiary batch',
            reference_number='BATCH-RESULT-BENEFICIARY',
            created_by=user,
            status=Batch.Status.COMPLETED,
        )
        BatchT24ResultRecord.objects.create(
            batch=batch,
            result_file_name='beneficiary-results.csv',
            row_number=1,
            raw_line='',
            ft_id='FT-BENEFICIARY-001',
            credit_customer='CUST-20001',
            credit_acct_no='20001',
            success=True,
        )
        BatchT24ResultRecord.objects.create(
            batch=batch,
            result_file_name='beneficiary-results.csv',
            row_number=2,
            raw_line='',
            ft_id='FT-BENEFICIARY-002',
            cr_full_name='Jane Doe',
            credit_acct_no='20002',
            success=True,
        )
        self.client.force_login(user)

        response = self.client.get(
            reverse('vfmBatchProcessing:api_batch_result_records', args=[batch.id]),
            {'status': 'all', 'page': 1, 'per_page': 25},
            HTTP_ACCEPT='application/json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [record['beneficiary'] for record in response.json()['records']],
            ['CUST-20001', 'Jane Doe'],
        )


class BatchReversalSourceTests(TestCase):
    def test_lookup_returns_completed_batch_and_only_successful_transactions(self):
        user = User.objects.create_user(
            username='reversal-user',
            email='reversal-user@example.com',
            first_name='Reverse',
            last_name='User',
            password='pass12345',
        )
        batch = Batch.objects.create(
            name='Completed salary batch',
            reference_number='BATCH-REVERSE-001',
            payment_type=Batch.PaymentType.SALARY,
            description='Original batch notes',
            created_by=user,
            status=Batch.Status.COMPLETED,
        )
        successful = BatchTransaction.objects.create(
            batch=batch,
            source_account='10001',
            credited_account='20002',
            beneficiary_name='Credit Beneficiary',
            amount=Decimal('125.50'),
            reference='SALARY-001',
            row_number=1,
            is_valid=True,
        )
        failed = BatchTransaction.objects.create(
            batch=batch,
            source_account='10003',
            credited_account='20004',
            beneficiary_name='Failed Beneficiary',
            amount=Decimal('75.00'),
            reference='SALARY-002',
            row_number=2,
            is_valid=True,
        )
        BatchT24ResultRecord.objects.create(
            batch=batch,
            source_transaction=successful,
            result_file_name='salary-results.csv',
            row_number=1,
            raw_line='',
            ft_id='FT-SUCCESS-001',
            success=True,
            dr_full_name='Debit Account Holder',
        )
        BatchT24ResultRecord.objects.create(
            batch=batch,
            source_transaction=failed,
            result_file_name='salary-results.csv',
            row_number=2,
            raw_line='',
            ft_id='FT-FAILED-002',
            success=False,
        )
        self.client.force_login(user)

        lookup = self.client.get(
            reverse('vfmBatchProcessing:batch_reversal_sources'),
            {'q': 'salary'},
        )
        self.assertEqual(lookup.status_code, 200)
        self.assertEqual(len(lookup.json()['results']), 1)
        self.assertEqual(lookup.json()['results'][0]['transaction_count'], 1)

        detail = self.client.get(
            reverse('vfmBatchProcessing:batch_reversal_source_detail', args=[batch.id]),
        )
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.json()['batch']['reference_number'], 'BATCH-REVERSE-001')
        self.assertEqual(len(detail.json()['transactions']), 1)
        self.assertEqual(detail.json()['transactions'][0]['source_account'], '10001')
        self.assertEqual(detail.json()['transactions'][0]['credited_account'], '20002')
        self.assertEqual(detail.json()['transactions'][0]['debit_account_name'], 'Debit Account Holder')


class T24ResultParserTests(TestCase):
    def test_parse_result_fields_preserves_commas_inside_values(self):
        line = (
            'FT1//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049,CREDIT.ACCT.NO:1:1=8072598,'
            'CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY 1972-11-11 (53),CR.WORK.BAL:1:1=9005000'
        )

        fields = parse_result_fields(line)

        self.assertEqual(fields['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY 1972-11-11 (53)')
        self.assertEqual(fields['DEBIT.ACCT.NO:1:1'], '10049')
        self.assertEqual(fields['CREDIT.ACCT.NO:1:1'], '8072598')

    def test_parse_results_file_preserves_failed_and_success_records(self):
        content = (
            'FT26052R9B25//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 8777977\n'
            'FT1//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049,CREDIT.ACCT.NO:1:1=8072598,'
            'CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY 1972-11-11 (53),CR.WORK.BAL:1:1=9005000\n'
        )

        results = parse_results_file(content)

        self.assertEqual(len(results), 2)
        self.assertFalse(results[0]['success'])
        self.assertEqual(results[0]['status'], 'failed')
        self.assertEqual(results[0]['columns']['credit_acct_no'], 'ACCOUNT RECORD MISSING 8777977')
        self.assertTrue(results[1]['success'])
        self.assertEqual(results[1]['columns']['credit_acct_no'], '8072598')
        self.assertEqual(results[1]['fields']['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY 1972-11-11 (53)')

    def test_parse_results_file_retains_raw_error_line_for_failed_records(self):
        content = 'FT26052R9B25//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 8777977\n'
        results = parse_results_file(content)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['raw'], content.strip())
        self.assertEqual(results[0]['error_message'], content.strip())

    def test_parse_results_file_ignores_blank_lines(self):
        content = 'FT1//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049\n\n'
        results = parse_results_file(content)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['ft_id'], 'FT1//1')

    def test_parse_results_file_keeps_line_numbers(self):
        content = 'FT1//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049\n\n'
        results = parse_results_file(content)

        self.assertEqual(results[0]['line_number'], 1)

    def test_parse_result_fields_handles_records_without_commas(self):
        self.assertEqual(parse_result_fields('FT1//-1/NO'), {})

    def test_parse_result_fields_handles_repeated_fields(self):
        line = 'FT1//1,KEY:1:1=VALUE1,KEY:1:1=VALUE2'
        fields = parse_result_fields(line)
        self.assertEqual(fields['KEY:1:1'], 'VALUE2')
        self.assertIn('_repeated', fields)
        self.assertEqual(fields['_repeated']['KEY:1:1'], ['VALUE1', 'VALUE2'])

    def test_parse_result_fields_ignores_invalid_tokens(self):
        line = 'FT1//1,INVALID_TOKEN,DEBIT.ACCT.NO:1:1=10049'
        fields = parse_result_fields(line)
        self.assertEqual(fields['DEBIT.ACCT.NO:1:1'], '10049')

    def test_parse_result_fields_skips_payload_without_equals(self):
        line = 'FT1//1,CREDIT.ACCT.NO:1:1=8072598,TRAILING_TOKEN'
        fields = parse_result_fields(line)
        self.assertEqual(fields['CREDIT.ACCT.NO:1:1'], '8072598')

    def test_parse_result_fields_allows_value_commas_without_field_split(self):
        line = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY,CR.WORK.BAL:1:1=9005000'
        fields = parse_result_fields(line)
        self.assertEqual(fields['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY')

    def test_parse_results_file_uses_field_regex_split(self):
        content = (
            'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY,DEBIT.ACCT.NO:1:1=10049\n'
        )
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY')

    def test_parse_results_file_includes_extra_fields_for_unknown_keys(self):
        content = 'FT1//1,UNKNOWN.KEY:1:1=SOMEVALUE,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['extra_fields']['UNKNOWN.KEY:1:1'], 'SOMEVALUE')

    def test_parse_results_file_uses_mapping_for_columns(self):
        content = 'FT1//1,DEBIT.ACCT.NO:1:1=10049,CREDIT.ACCT.NO:1:1=8072598\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['columns']['debit_acct_no'], '10049')
        self.assertEqual(results[0]['columns']['credit_acct_no'], '8072598')

    def test_parse_results_file_marks_failed_status_correctly(self):
        content = 'FT1//-1/NO,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['status'], 'failed')
        self.assertFalse(results[0]['success'])

    def test_parse_results_file_marks_success_status_correctly(self):
        content = 'FT1//1,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['status'], 'success')
        self.assertTrue(results[0]['success'])

    def test_parse_results_file_retains_raw_data_for_each_line(self):
        content = 'FT1//1,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['raw'], 'FT1//1,DEBIT.ACCT.NO:1:1=10049')

    def test_parse_results_file_returns_empty_for_blank_file(self):
        self.assertEqual(parse_results_file(''), [])

    def test_parse_results_file_ignores_only_whitespace_lines(self):
        self.assertEqual(parse_results_file('   \n\t\n'), [])

    def test_parse_results_file_does_not_duplicate_records_with_commas(self):
        content = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY')

    def test_parse_results_file_preserves_line_numbers_in_multiline_input(self):
        content = 'FT1//1,DEBIT.ACCT.NO:1:1=10049\nFT2//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['line_number'], 1)
        self.assertEqual(results[1]['line_number'], 2)

    def test_parse_results_file_falls_back_to_raw_on_invalid_tokens(self):
        content = 'FT1//1,INVALID_TOKEN,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['columns']['debit_acct_no'], '10049')

    def test_parse_results_file_keeps_error_message_for_failed_record_without_fields(self):
        content = 'FT1//-1/NO\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['error_message'], 'FT1//-1/NO')

    def test_parse_results_file_has_extra_fields_when_keys_unmapped(self):
        content = 'FT1//1,EXTRA.KEY:1:1=VALUE,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertIn('EXTRA.KEY:1:1', results[0]['extra_fields'])

    def test_parse_results_file_maps_trailing_values_correctly(self):
        content = 'FT1//1,DEBIT.ACCT.NO:1:1=10049,CR.FULL.NAME:1:1=BANDA,Mr. ANDREW\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'BANDA,Mr. ANDREW')

    def test_parse_results_file_ignores_lines_without_ftid(self):
        content = '\n'
        self.assertEqual(parse_results_file(content), [])

    def test_parse_result_fields_returns_repeated_values_in_list(self):
        line = 'FT1//1,KEY:1:1=V1,KEY:1:1=V2\n'
        fields = parse_result_fields(line)
        self.assertEqual(fields['_repeated']['KEY:1:1'], ['V1', 'V2'])

    def test_insert_t24_result_records_persists_failed_results_without_completing_transactions(self):
        batch = Batch.objects.create(
            name='Failed Result Insert Test',
            reference_number='BATCH-FAILED-RESULT-INSERT',
            created_by=User.objects.create_user(
                username='failed_result_insert_user',
                email='failed-result-insert@example.com',
                first_name='Failed',
                last_name='Insert',
                password='pass12345',
            ),
        )
        transaction = BatchTransaction.objects.create(
            batch=batch,
            source_account='10049',
            credited_account='8072598',
            amount='1000000.00',
            reference='DIS-FAIL-001',
            row_number=1,
            is_valid=True,
        )
        submission = batch.t24_submissions.create(
            csv_filename='results.csv',
            csv_message='dummy',
            status='uploaded',
            transaction_count=1,
        )
        results = [
            {
                'raw': 'FT26052R9B25//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 8777977',
                'ft_id': 'FT26052R9B25//-1/NO',
                'success': False,
                'status': 'failed',
                'error_message': 'FT26052R9B25//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 8777977',
                'columns': {'credit_acct_no': 'ACCOUNT RECORD MISSING 8777977'},
                'extra_fields': {},
                'line_number': 1,
            }
        ]

        inserted_count = insert_t24_result_records(batch, submission, results, 'results.txt')

        self.assertEqual(inserted_count, 1)
        record = BatchT24ResultRecord.objects.get(batch=batch)
        self.assertFalse(record.success)
        self.assertEqual(record.status, 'failed')
        self.assertEqual(record.credit_acct_no, 'ACCOUNT RECORD MISSING 8777977')
        self.assertEqual(transaction.status, 'pending')

    def test_parse_result_fields_preserves_field_order_for_value_commas(self):
        line = 'FT1//1,CR.FULL.NAME:1:1=FAMILY,NAME,DEBIT.ACCT.NO:1:1=10049\n'
        fields = parse_result_fields(line)
        self.assertEqual(fields['CR.FULL.NAME:1:1'], 'FAMILY,NAME')

    def test_parse_results_file_extracts_columns_for_known_fields(self):
        content = 'FT1//1,DEBIT.ACCT.NO:1:1=10049,CREDIT.ACCT.NO:1:1=8072598\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['columns']['debit_acct_no'], '10049')
        self.assertEqual(results[0]['columns']['credit_acct_no'], '8072598')

    def test_parse_results_file_parses_records_with_comma_values_in_middle(self):
        content = 'FT1//1,DEBIT.ACCT.NO:1:1=10049,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY,AMOUNT.DEBITED:1:1=9005000\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY')

    def test_parse_result_fields_does_not_split_on_commas_in_values(self):
        line = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY,CR.WORK.BAL:1:1=9005000\n'
        fields = parse_result_fields(line)
        self.assertEqual(fields['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY')

    def test_parse_results_file_supports_value_commas_without_quotes(self):
        content = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY,CR.WORK.BAL:1:1=9005000\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY')

    def test_parse_result_fields_rejects_empty_lines(self):
        self.assertEqual(parse_result_fields('\n'), {})

    def test_parse_results_file_works_with_realistic_t24_output(self):
        content = (
            'FT26052R9B25//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 8777977\n'
            'FT26052ZGF09//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049,CREDIT.ACCT.NO:1:1=8072598,'
            'CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY 1972-11-11 (53),CR.WORK.BAL:1:1=9005000\n'
        )
        results = parse_results_file(content)
        self.assertEqual(results[1]['fields']['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY 1972-11-11 (53)')
        self.assertEqual(results[1]['columns']['credit_acct_no'], '8072598')

    def test_parse_results_file_does_not_overwrite_previous_field_values_unintentionally(self):
        content = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY,CR.WORK.BAL:1:1=9005000\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.WORK.BAL:1:1'], '9005000')

    def test_parse_results_file_ignores_non_field_commas_properly(self):
        content = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY')

    def test_parse_results_file_handles_values_with_multiple_commas(self):
        content = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY,JR,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY,JR')

    def test_parse_results_file_marks_unmapped_fields_as_extra(self):
        content = 'FT1//1,UNKNOWN.KEY:1:1=VALUE,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['extra_fields'], {'UNKNOWN.KEY:1:1': 'VALUE'})

    def test_parse_results_file_parses_values_with_parentheses_and_commas(self):
        content = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY (53),DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY (53)')

    def test_parse_results_file_identifies_success_by_ftid_format(self):
        content = 'FT1//1,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertTrue(results[0]['success'])

    def test_parse_results_file_identifies_failure_by_knockout_markers(self):
        content = 'FT1//-1/NO,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertFalse(results[0]['success'])

    def test_parse_results_file_line_number_is_set_for_each_parsed_line(self):
        content = 'FT1//1,DEBIT.ACCT.NO:1:1=10049\nFT2//-1/NO,CREDIT.ACCT.NO:1:1=8072598\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['line_number'], 1)
        self.assertEqual(results[1]['line_number'], 2)

    def test_parse_results_file_trims_blank_lines_between_records(self):
        content = 'FT1//1,DEBIT.ACCT.NO:1:1=10049\n\nFT2//-1/NO,CREDIT.ACCT.NO:1:1=8072598\n'
        results = parse_results_file(content)
        self.assertEqual(len(results), 2)

    def test_parse_results_file_handles_realistic_name_values(self):
        content = 'FT1//1,CR.FULL.NAME:1:1=KALAMBO,Mr. ISAAC 1990-03-22 (35),DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'KALAMBO,Mr. ISAAC 1990-03-22 (35)')

    def test_parse_results_file_maintains_raw_line_for_failed_records(self):
        content = 'FT1//-1/NO,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['raw'], 'FT1//-1/NO,DEBIT.ACCT.NO:1:1=10049')

    def test_parse_results_file_maintains_success_status_for_valid_records(self):
        content = 'FT1//1,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['status'], 'success')

    def test_parse_result_fields_preserves_value_commas_across_multiple_tokens(self):
        line = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. ISAAC,CR.WORK.BAL:1:1=9005000\n'
        fields = parse_result_fields(line)
        self.assertEqual(fields['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. ISAAC')

    def test_parse_result_fields_works_with_realistic_t24_error_message(self):
        line = 'FT26052R9B25//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 8777977'
        fields = parse_result_fields(line)
        self.assertEqual(fields['CREDIT.ACCT.NO:1:1'], 'ACCOUNT RECORD MISSING 8777977')

    def test_parse_results_file_returns_error_message_for_failed_record(self):
        content = 'FT26052R9B25//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 8777977\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['error_message'], 'FT26052R9B25//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 8777977')

    def test_parse_results_file_does_not_drop_records_with_commas_in_name(self):
        content = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY 1972-11-11 (53),DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY 1972-11-11 (53)')

    def test_parse_results_file_preserves_relevant_fields(self):
        content = 'FT1//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049,CREDIT.ACCT.NO:1:1=8072598\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['columns']['debit_acct_no'], '10049')
        self.assertEqual(results[0]['columns']['credit_acct_no'], '8072598')

    def test_parse_results_file_parses_comma_separated_name_fields_correctly(self):
        content = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY,AUTHORISER:1:1=32355\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY')

    def test_parse_results_file_does_not_confuse_commas_in_values_with_field_delimiters(self):
        content = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY,DATE.TIME:1:1=2608031249\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY')

    def test_parse_results_file_records_success_using_ftid_pattern(self):
        content = 'FT1//1,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['status'], 'success')

    def test_parse_results_file_records_failure_using_no_marker(self):
        content = 'FT1//-1/NO,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['status'], 'failed')

    def test_parse_result_fields_does_not_mis_split_values_with_internal_commas(self):
        line = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY,CR.WORK.BAL:1:1=9005000\n'
        fields = parse_result_fields(line)
        self.assertEqual(fields['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY')

    def test_parse_results_file_does_not_break_on_names_with_commas(self):
        content = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY 1972-11-11 (53),DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY 1972-11-11 (53)')

    def test_parse_results_file_multiple_commas_inside_value(self):
        content = 'FT1//1,CR.FULL.NAME:1:1=COMPANY, INC.,Mr. HENRY,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'COMPANY, INC.,Mr. HENRY')

    def test_parse_results_file_uses_regex_to_split_fields(self):
        line = 'FT1//1,CR.FULL.NAME:1:1=COMPANY, INC.,Mr. HENRY,DEBIT.ACCT.NO:1:1=10049\n'
        fields = parse_result_fields(line)
        self.assertEqual(fields['CR.FULL.NAME:1:1'], 'COMPANY, INC.,Mr. HENRY')

    def test_parse_results_file_handles_error_lines_with_multiple_fields(self):
        content = 'FT26052R9B25//-1/NO,CREDIT.ACCT.NO:1:1=ACCOUNT RECORD MISSING 8777977,AUTHORISER:1:1=32355\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CREDIT.ACCT.NO:1:1'], 'ACCOUNT RECORD MISSING 8777977')

    def test_parse_results_file_preserves_raw_line_text(self):
        content = 'FT1//1,DEBIT.ACCT.NO:1:1=10049,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['raw'], 'FT1//1,DEBIT.ACCT.NO:1:1=10049,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY')

    def test_parse_result_fields_repeated_keys_keep_values_and_history(self):
        line = 'FT1//1,KEY:1:1=V1,KEY:1:1=V2,DEBIT.ACCT.NO:1:1=10049\n'
        fields = parse_result_fields(line)
        self.assertEqual(fields['KEY:1:1'], 'V2')
        self.assertEqual(fields['_repeated']['KEY:1:1'], ['V1', 'V2'])

    def test_parse_results_file_does_not_fail_on_unmapped_optional_keys(self):
        content = 'FT1//1,OPTIONAL.KEY:1:1=VALUE,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['extra_fields']['OPTIONAL.KEY:1:1'], 'VALUE')

    def test_parse_results_file_preserves_internal_commas_for_unknown_fields(self):
        content = 'FT1//1,UNKNOWN.KEY:1:1=VALUE, WITH,COMMAs,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['extra_fields']['UNKNOWN.KEY:1:1'], 'VALUE, WITH,COMMAs')

    def test_parse_results_file_handles_commas_and_parentheses_together(self):
        content = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY (53),DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['fields']['CR.FULL.NAME:1:1'], 'CHIMWENDO,Mr. HENRY (53)')

    def test_parse_result_fields_ignores_empty_tokens_after_split(self):
        line = 'FT1//1,DEBIT.ACCT.NO:1:1=10049,,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY\n'
        fields = parse_result_fields(line)
        self.assertEqual(fields['DEBIT.ACCT.NO:1:1'], '10049')

    def test_parse_results_file_comma_in_value_does_not_create_extra_columns(self):
        content = 'FT1//1,CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY,DEBIT.ACCT.NO:1:1=10049\n'
        results = parse_results_file(content)
        self.assertEqual(results[0]['columns']['debit_acct_no'], '10049')
    def test_parser_rejects_old_headers_for_strict_template_validation(self):
        csv_content = (
            'source_account,credited_account,credited_account_name,amount,reference\n'
            '10001,20002,Jane Doe,1500.50,REF001\n'
        )

        valid, message, _preview = batch_services.BatchCSVParser.validate_format(io.BytesIO(csv_content.encode('utf-8')))

        self.assertFalse(valid)
        self.assertIn('Invalid batch template detected', message)
        self.assertIn('A1: expected "Debit Account"', message)

    def test_header_error_identifies_wrong_position(self):
        csv_content = 'Credit Account,Debit Account,Credit Account Name,Transaction Amount,Transaction Reference\n20002,10001,Jane Doe,1500.50,REF001\n'

        valid, message, _preview = batch_services.BatchCSVParser.validate_format(io.BytesIO(csv_content.encode('utf-8')))

        self.assertFalse(valid)
        self.assertIn('Invalid batch template detected', message)
        self.assertIn('A1: expected "Debit Account"', message)
        self.assertIn('B1: expected "Credit Account"', message)


class T24ResultParsingTests(TestCase):
    def test_parse_result_fields_preserves_commas_in_values(self):
        line = (
            'FT26052ZGF09//1,TRANSACTION.TYPE:1:1=AC,DEBIT.ACCT.NO:1:1=10049,'
            'CURRENCY.MKT.DR:1:1=1,DEBIT.CURRENCY:1:1=MWK,DEBIT.AMOUNT:1:1=1000000.00,'
            'DEBIT.VALUE.DATE:1:1=20260221,DEBIT.THEIR.REF:1:1=DIS-LO2616445704,'
            'CREDIT.THEIR.REF:1:1=DIS-LO2616445704,CREDIT.ACCT.NO:1:1=8072598,'
            'CR.FULL.NAME:1:1=CHIMWENDO,Mr. HENRY 1972-11-11 (53),CR.WORK.BAL:1:1=9005000'
        )

        fields = parse_result_fields(line)

        self.assertEqual(fields['CREDIT.ACCT.NO:1:1'], '8072598')
        self.assertEqual(
            fields['CR.FULL.NAME:1:1'],
            'CHIMWENDO,Mr. HENRY 1972-11-11 (53)'
        )
        self.assertEqual(fields['CR.WORK.BAL:1:1'], '9005000')


class GroupNotificationSettingsTests(TestCase):
    def test_superuser_can_save_group_notification_emails(self):
        user = User.objects.create_superuser(
            username='superadmin',
            email='super@example.com',
            first_name='Super',
            last_name='Admin',
            password='pass12345',
        )
        user.must_change_password = False
        user.save(update_fields=['must_change_password'])
        self.client.force_login(user)

        response = self.client.post(
            reverse('vfmBatchProcessing:settings'),
            data={
                'group_email_address': ['ops@example.com', 'finance@example.com'],
                'group_email_types_0': ['created'],
                'group_email_types_1': ['created', 'completed'],
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])
        self.assertEqual(GroupNotificationEmail.objects.count(), 2)
        self.assertEqual(GroupNotificationEmail.objects.get(address='ops@example.com').types, ['created'])
        self.assertEqual(GroupNotificationEmail.objects.get(address='finance@example.com').types, ['created', 'completed'])

    def test_non_superuser_cannot_save_group_notification_emails(self):
        user = User.objects.create_user(
            username='staffuser',
            email='staff@example.com',
            first_name='Staff',
            last_name='User',
            password='pass12345',
        )
        self.client.force_login(user)

        response = self.client.post(
            reverse('vfmBatchProcessing:settings'),
            data={
                'group_email_address': ['ops@example.com'],
                'group_email_types_0': ['created'],
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(response.json()['success'])
        self.assertEqual(GroupNotificationEmail.objects.count(), 0)


class BatchListVisibilityTests(TestCase):
    def test_batch_numbers_follow_creation_order_across_both_lists(self):
        creator = User.objects.create_user(
            username='batch-number-creator',
            email='batch-number-creator@example.com',
            first_name='Batch',
            last_name='Creator',
            password='pass12345',
        )
        batches = [
            Batch.objects.create(
                name=f'Batch number {index}',
                reference_number=f'BATCH-NUMBER-{index}',
                created_by=creator,
                status=Batch.Status.DRAFT,
            )
            for index in range(3)
        ]
        creation_times = [
            timezone.now() - timedelta(days=3),
            timezone.now() - timedelta(days=2),
            timezone.now() - timedelta(days=1),
        ]
        for batch, created_at in zip(batches, creation_times):
            Batch.objects.filter(pk=batch.pk).update(created_at=created_at)

        self.client.force_login(creator)
        normal_response = self.client.get(
            reverse('vfmBatchProcessing:api_batch_list'),
            {'sort': 'created_at', 'order': 'desc'},
        )
        authoriser_payload = batch_views.get_authoriser_batch_payload(
            creator,
            {'sort': 'created', 'direction': 'desc'},
            include_completed_value=False,
        )

        self.assertEqual(normal_response.status_code, 200)
        self.assertEqual(
            [batch['batch_number'] for batch in normal_response.json()['data']],
            [3, 2, 1],
        )
        self.assertEqual(
            [batch['batch_number'] for batch in authoriser_payload['batches']],
            [3, 2, 1],
        )

    def test_batch_last_modifier_tracks_authenticated_saver_and_is_serialized(self):
        creator = User.objects.create_user(
            username='batch-creator',
            email='batch-creator@example.com',
            first_name='Batch',
            last_name='Creator',
            password='pass12345',
        )
        editor = User.objects.create_user(
            username='batch-editor',
            email='batch-editor@example.com',
            first_name='Batch',
            last_name='Editor',
            password='pass12345',
        )
        batch = Batch.objects.create(
            name='Attribution batch',
            reference_number='BATCH-ATTRIBUTION-001',
            created_by=creator,
            status=Batch.Status.DRAFT,
        )
        self.assertEqual(batch.updated_by_id, creator.id)

        batch.name = 'Edited attribution batch'
        with patch('vfmSuite.middleware.get_current_user', return_value=editor):
            batch.save(update_fields=['name'])

        batch.refresh_from_db()
        self.assertEqual(batch.updated_by_id, editor.id)
        payload = batch_services.serialize_batch_list_item(
            batch_services.get_batch_list_queryset(creator, is_approver=False).get(pk=batch.pk),
            requesting_user=creator,
        )
        self.assertEqual(payload['created_by_name'], 'Batch Creator')
        self.assertEqual(payload['updated_by_name'], 'Batch Editor')

    def test_batch_list_prefetches_successful_result_amounts(self):
        user = User.objects.create_user(
            username='batch-list-results-user',
            email='batch-list-results@example.com',
            first_name='Batch',
            last_name='List',
            password='pass12345',
        )
        batches = [
            Batch.objects.create(
                name=f'Completed batch {index}',
                reference_number=f'BATCH-COMPLETED-{index}',
                created_by=user,
                status=Batch.Status.COMPLETED,
            )
            for index in range(2)
        ]
        for index, batch in enumerate(batches):
            BatchT24ResultRecord.objects.create(
                batch=batch,
                result_file_name='results.csv',
                row_number=1,
                raw_line='',
                ft_id=f'FT-BATCH-LIST-{index}',
                success=True,
                credit_amount='125.50',
            )

        with self.assertNumQueries(3):
            listed_batches = list(batch_services.annotate_batch_creation_number(
                batch_services.get_batch_list_queryset(user, is_approver=False)
            ))
            payloads = [
                batch_services.serialize_batch_list_item(batch, requesting_user=user)
                for batch in listed_batches
            ]

        amounts_by_id = {payload['id']: payload['total_amount'] for payload in payloads}
        self.assertEqual(amounts_by_id, {str(batch.id): 125.5 for batch in batches})

    def test_non_approver_can_view_batches_created_by_other_users(self):
        creator = User.objects.create_user(
            username='creatoruser',
            email='creator@example.com',
            first_name='Creator',
            last_name='User',
            password='pass12345',
        )
        viewer = User.objects.create_user(
            username='vieweruser',
            email='viewer@example.com',
            first_name='Viewer',
            last_name='User',
            password='pass12345',
        )
        creator_batch = Batch.objects.create(
            name='Creator batch',
            reference_number='BATCH-CREATOR-001',
            created_by=creator,
            status=Batch.Status.DRAFT,
        )
        other_batch = Batch.objects.create(
            name='Viewer batch',
            reference_number='BATCH-VIEWER-001',
            created_by=viewer,
            status=Batch.Status.DRAFT,
        )

        self.client.force_login(viewer)
        response = self.client.get(reverse('vfmBatchProcessing:api_batch_list'))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        batch_ids = {item['id'] for item in payload['data']}
        self.assertIn(str(creator_batch.id), batch_ids)
        self.assertIn(str(other_batch.id), batch_ids)


class AuthoriserBatchSerializationTests(TestCase):
    def test_pending_approval_batches_stay_ahead_of_approved_batches(self):
        creator = User.objects.create_user(
            username='batch-ordering-user',
            email='batch-ordering@example.com',
            first_name='Batch',
            last_name='Ordering',
            password='pass12345',
        )
        pending_batch = Batch.objects.create(
            name='Pending batch',
            reference_number='BATCH-ORDER-PENDING',
            created_by=creator,
            status=Batch.Status.PENDING_APPROVAL,
        )
        Batch.objects.filter(pk=pending_batch.pk).update(created_at=timezone.now() - timedelta(days=1))
        Batch.objects.create(
            name='Approved batch',
            reference_number='BATCH-ORDER-APPROVED',
            created_by=creator,
            status=Batch.Status.APPROVED,
        )

        payload = batch_views.get_authoriser_batch_payload(
            creator,
            {'sort': 'created', 'direction': 'desc'},
            include_completed_value=False,
        )

        self.assertEqual(payload['batches'][0]['id'], str(pending_batch.id))

    def test_serialization_uses_prefetched_approval_groups_and_members(self):
        approver = User.objects.create_user(
            username='prefetched-approver',
            email='prefetched-approver@example.com',
            first_name='Prefetched',
            last_name='Approver',
            password='pass12345',
        )
        batches = []
        for index in range(2):
            batch = Batch.objects.create(
                name=f'Pending batch {index}',
                reference_number=f'BATCH-PREFETCH-{index}',
                created_by=approver,
                status=Batch.Status.PENDING_APPROVAL,
            )
            group = BatchApprovalGroup.objects.create(
                batch=batch,
                group_name='Approvers',
                group_order=1,
                required_approvals=1,
                created_by=approver,
            )
            BatchApprovalMember.objects.create(approval_group=group, user=approver)
            batches.append(batch)

        with self.assertNumQueries(10):
            loaded_batches = list(
                batch_services.annotate_batch_creation_number(
                    Batch.objects.select_related('created_by', 'updated_by')
                    .prefetch_related('approval_groups__members__user')
                    .filter(id__in=[batch.id for batch in batches])
                )
            )
            payloads = []
            for batch in loaded_batches:
                batch._current_user_approval_members = [
                    member
                    for group in batch.approval_groups.all()
                    for member in group.members.all()
                ]
                payloads.append(batch_views.serialize_authoriser_batch(batch, approver))

        self.assertEqual(len(payloads), 2)
        self.assertEqual(payloads[0]['approval_groups'][0]['members'][0]['name'], 'Prefetched Approver')
        self.assertEqual(payloads[0]['updated_by_name'], 'Prefetched Approver')


class AuthoriserDashboardStatsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='authoriser-dashboard-user',
            email='authoriser-dashboard@example.com',
            first_name='Dashboard',
            last_name='Approver',
            password='pass12345',
        )
        self.client.force_login(self.user)

    def test_authoriser_batch_payload_handles_empty_result_set(self):
        with patch.object(batch_views, 'is_batch_approver', return_value=True):
            response = self.client.get(
                reverse('vfmBatchProcessing:authoriser_batch_transactions_data'),
                {'auth_status': 'awaiting-me'},
                HTTP_ACCEPT='application/json',
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload['batches'], [])
        self.assertEqual(payload['pagination']['total'], 0)
        self.assertEqual(payload['pagination']['pages'], 0)
        self.assertEqual(payload['pagination']['page'], 1)

    def test_dashboard_renders_personal_counters_without_waiting_for_refresh(self):
        with patch.object(batch_views, 'is_batch_approver', return_value=True), patch.object(
            batch_views,
            'get_dashboard_context_cached',
            return_value={'stats': {
                'pending': 99,
                'approved': 99,
                'total_batches': 0,
                'pending_other': 0,
                'completed': 0,
                'processed': 0,
                'completed_value_display': 'MWK 0',
                'total_value_display': 'MWK 0',
                'failed': 0,
            }},
        ), patch.object(
            batch_views,
            'get_authoriser_batch_payload',
            return_value={'stats': {'awaiting_me': 2, 'approved': 4}},
        ):
            response = self.client.get(reverse('vfmBatchProcessing:authoriser_dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="statAwaitingMe">2</div>')
        self.assertContains(response, 'id="statApproved">4</div>')

    def test_authoriser_transaction_alias_redirects_to_live_page(self):
        with patch.object(batch_views, 'is_batch_approver', return_value=True):
            response = self.client.get(
                reverse('vfmBatchProcessing:batch_transactions'),
                follow=False,
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], reverse('vfmBatchProcessing:authoriser_batch_transactions'))

    def test_dashboard_refresh_builds_one_payload_without_result_scan(self):
        context = {'stats': {'completed_value_display': 'MWK 1,234'}}
        payload = {
            'stats': {'awaiting_me': 3, 'approved': 5},
            'batches': [],
        }
        with patch.object(batch_views, 'is_batch_approver', return_value=True), patch.object(
            batch_views,
            'get_dashboard_context_cached',
            return_value=context,
        ), patch.object(
            batch_views,
            'get_authoriser_batch_payload',
            return_value=payload,
        ) as build_payload:
            response = self.client.get(reverse('vfmBatchProcessing:authoriser_dashboard_data'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['stats']['awaiting_me'], 3)
        self.assertEqual(response.json()['stats']['approved'], 5)
        self.assertEqual(response.json()['stats']['completed_value_display'], 'MWK 1,234')
        build_payload.assert_called_once()
        self.assertFalse(build_payload.call_args.kwargs['include_completed_value'])

    def test_dashboard_data_url_redirects_browser_navigation_to_dashboard(self):
        with patch.object(batch_views, 'is_batch_approver', return_value=True):
            response = self.client.get(
                reverse('vfmBatchProcessing:authoriser_dashboard_data'),
                HTTP_ACCEPT='text/html,application/xhtml+xml',
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], reverse('vfmBatchProcessing:authoriser_dashboard'))

    def test_authoriser_transaction_page_renders_counter_values_server_side(self):
        stats = {
            'total': 10,
            'awaiting_me': 2,
            'pending_other': 3,
            'approved': 4,
            'completed': 1,
            'completed_value_display': 'MWK 1,000',
            'total_value_display': 'MWK 2,000',
            'rejected': 0,
        }
        payload = {
            'stats': stats,
            'batches': [],
            'pagination': {'page': 1, 'per_page': 25, 'total': 0, 'pages': 0},
            'has_batches': False,
        }
        with patch.object(batch_views, 'is_batch_approver', return_value=True), patch.object(
            batch_views,
            'get_authoriser_batch_payload',
            return_value=payload,
        ):
            response = self.client.get(reverse('vfmBatchProcessing:authoriser_batch_transactions'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="statAwaitingMe"')
        self.assertContains(response, 'data-server-value="2">\n                2')
        self.assertContains(response, 'data-server-value="4">\n                4')


class BatchApprovalOtpNotificationTests(TestCase):
    def test_api_batch_request_otp_reports_failure_when_email_delivery_fails(self):
        creator = User.objects.create_user(
            username='otprequestcreator',
            email='otprequestcreator@example.com',
            first_name='Otp',
            last_name='Creator',
            password='pass12345',
        )
        approver = User.objects.create_user(
            username='otprequestapprover',
            email='otprequestapprover@example.com',
            first_name='Otp',
            last_name='Approver',
            password='pass12345',
        )
        batch = Batch.objects.create(
            name='Approval OTP failure batch',
            reference_number='BATCH-OTP-FAIL',
            created_by=creator,
            status=Batch.Status.PENDING_APPROVAL,
        )
        self.client.force_login(approver)

        with patch.object(batch_views, 'is_batch_approver', return_value=True), patch.object(
            batch_views.send_batch_approval_otp,
            'delay',
            side_effect=RuntimeError('broker unavailable'),
        ), patch.object(batch_views, 'notify_batch_approval_otp', return_value=0):
            response = self.client.post(
                reverse('vfmBatchProcessing:api_batch_request_otp', kwargs={'batch_id': batch.id}),
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )

        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertFalse(payload['success'])
        self.assertIn('Could not send', payload['error'])

    def test_notify_batch_approval_otp_renders_shared_template_with_context(self):
        creator = User.objects.create_user(
            username='otpcreator',
            email='otpcreator@example.com',
            first_name='Otp',
            last_name='Creator',
            password='pass12345',
        )
        batch = Batch.objects.create(
            name='Approval OTP test batch',
            reference_number='BATCH-OTP-001',
            created_by=creator,
            status=Batch.Status.PENDING_APPROVAL,
        )
        captured = {}

        def fake_send_messages(messages, **kwargs):
            captured['messages'] = messages
            captured['kwargs'] = kwargs
            return len(messages)

        with patch('vfmBatchProcessing.notifications._send_messages', side_effect=fake_send_messages):
            result = notify_batch_approval_otp(
                'approver@example.com',
                batch,
                'Approver User',
                '123456',
                expiry_minutes=5,
            )

        self.assertEqual(result, 1)
        self.assertEqual(len(captured['messages']), 1)
        message = captured['messages'][0]
        self.assertEqual(message.subject, 'Approval OTP: BATCH-OTP-001')
        html_body = next(body for body, mime in message.alternatives if mime == 'text/html')
        self.assertIn('Approval OTP', html_body)
        self.assertIn('Approver User', html_body)
        self.assertIn('123456', html_body)
        self.assertIn('5', html_body)


class BatchSupportingDocumentAccessTests(TestCase):
    def test_non_owner_can_download_supporting_document(self):
        creator = User.objects.create_user(
            username='documentcreator',
            email='documentcreator@example.com',
            first_name='Document',
            last_name='Creator',
            password='pass12345',
        )
        viewer = User.objects.create_user(
            username='documentviewer',
            email='documentviewer@example.com',
            first_name='Document',
            last_name='Viewer',
            password='pass12345',
        )
        batch = Batch.objects.create(
            name='Shared document batch',
            reference_number='BATCH-DOC-001',
            created_by=creator,
            status=Batch.Status.DRAFT,
        )
        document = batch.supporting_documents.create(
            label='Supporting document',
            original_filename='supporting-document.txt',
            file_size=11,
            file_type='txt',
            document_data=b'hello world',
            uploaded_by=creator,
        )

        self.client.force_login(viewer)
        response = self.client.get(reverse('vfmBatchProcessing:batch_document_download', kwargs={'doc_id': document.id}))

        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.status_code, 403)
        self.assertEqual(response['Content-Disposition'], 'attachment; filename="supporting-document.txt"')


class BatchDetailsPageAccessTests(TestCase):
    def test_non_owner_can_view_batch_details_page(self):
        creator = User.objects.create_user(
            username='detailscreator',
            email='detailscreator@example.com',
            first_name='Details',
            last_name='Creator',
            password='pass12345',
        )
        viewer = User.objects.create_user(
            username='detailsviewer',
            email='detailsviewer@example.com',
            first_name='Details',
            last_name='Viewer',
            password='pass12345',
        )
        batch = Batch.objects.create(
            name='Shared details batch',
            reference_number='BATCH-DETAILS-001',
            created_by=creator,
            status=Batch.Status.PROCESSING,
        )

        self.client.force_login(viewer)
        response = self.client.get(reverse('vfmBatchProcessing:batch_transaction_details', kwargs={'batch_id': batch.id}))

        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.status_code, 403)


class SessionExpiryAjaxHandlingTests(TestCase):
    def test_anonymous_batch_api_list_returns_401_json_redirect_payload(self):
        response = self.client.get(
            reverse('vfmBatchProcessing:api_batch_list'),
            HTTP_ACCEPT='application/json',
        )

        self.assertEqual(response.status_code, 401)
        payload = response.json()
        self.assertFalse(payload['success'])
        self.assertIn('redirect_url', payload)

    def test_expired_api_session_redirect_uses_frontend_referrer(self):
        response = self.client.get(
            reverse('vfmBatchProcessing:api_batch_list'),
            HTTP_ACCEPT='application/json',
            HTTP_REFERER=f'http://testserver{reverse("vfmBatchProcessing:batch_transactions")}',
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.json()['redirect_url'],
            f'{reverse("signin")}?next={reverse("vfmBatchProcessing:batch_transactions")}',
        )

    def test_anonymous_authoriser_batch_data_returns_401_json_redirect_payload(self):
        response = self.client.get(
            reverse('vfmBatchProcessing:authoriser_batch_transactions_data'),
            HTTP_ACCEPT='application/json',
        )

        self.assertEqual(response.status_code, 401)
        payload = response.json()
        self.assertFalse(payload['success'])
        self.assertIn('redirect_url', payload)


class BatchDashboardDataTests(TestCase):
    def test_dashboard_uses_consecutive_months_and_shows_global_recent_data(self):
        user = User.objects.create_user(
            username='dashboard-data-user',
            email='dashboard-data@example.com',
            first_name='Dashboard',
            last_name='User',
            password='pass12345',
        )
        viewer = User.objects.create_user(
            username='dashboard-viewer',
            email='dashboard-viewer@example.com',
            first_name='Dashboard',
            last_name='Viewer',
            password='pass12345',
        )
        submitted_at = timezone.now().replace(day=10, hour=12, minute=0, second=0, microsecond=0)
        approved_at = submitted_at + timedelta(hours=2)
        batch = Batch.objects.create(
            name='Dashboard completed batch',
            reference_number='BATCH-DASHBOARD-RECENT-001',
            created_by=user,
            status=Batch.Status.COMPLETED,
            total_amount=Decimal('1234567.89'),
            total_transactions=2,
            submitted_at=submitted_at,
            processed_at=approved_at,
        )
        Batch.objects.filter(pk=batch.pk).update(created_at=submitted_at)
        BatchApprovalGroup.objects.create(
            batch=batch,
            group_order=1,
            group_name='Finance',
            required_approvals=1,
            is_approved=True,
            approved_at=approved_at,
            created_by=user,
        )
        BatchT24ResultRecord.objects.create(
            batch=batch,
            result_file_name='dashboard-results.csv',
            row_number=1,
            raw_line='',
            ft_id='FT-DASHBOARD-001',
            success=True,
            credit_amount='1234567.89',
        )
        BatchAuditLog.objects.create(
            batch=batch,
            action=BatchAuditLog.Action.SUBMIT,
            performed_by=user,
            details={'suspicious_duplicate_matches': [{'reference_number': 'BATCH-EXISTING'}]},
        )

        context = batch_views.get_dashboard_context(viewer)
        expected_months = []
        month_cursor = timezone.localtime(timezone.now()).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        for _ in range(6):
            expected_months.insert(0, month_cursor.strftime('%b'))
            month_cursor = (month_cursor - timedelta(days=1)).replace(day=1)

        submitted_month_index = context['chart_data']['month_labels'].index(submitted_at.strftime('%b'))
        approved_month_index = context['chart_data']['month_labels'].index(approved_at.strftime('%b'))
        self.assertEqual(context['chart_data']['month_labels'], expected_months)
        self.assertEqual(context['chart_data']['monthly_volume_series'][submitted_month_index], 1)
        self.assertEqual(context['chart_data']['value_series_mwk'][submitted_month_index], 1234567.89)
        self.assertEqual(context['chart_data']['turnaround_series'][approved_month_index], 2.0)
        self.assertEqual(context['reconciliation_chart']['labels'], expected_months)
        self.assertEqual(context['reconciliation_chart']['expected_series'][approved_month_index], 1.23456789)
        self.assertEqual(context['reconciliation_chart']['successful_series'][approved_month_index], 1.23456789)
        self.assertEqual(context['processed_result_batch_refs'][0]['reference_number'], batch.reference_number)
        self.assertEqual(context['completed_reconciliation'][0]['ft_id'], 'FT-DASHBOARD-001')
        self.assertEqual(context['processing_results_summary']['recent_batch']['reference_number'], batch.reference_number)
        self.assertEqual(len(context['duplicate_warnings']), 1)

    def test_dashboard_draft_health_aggregates_without_losing_age_counts(self):
        user = User.objects.create_user(
            username='dashboard-draft-health-user',
            email='dashboard-draft-health@example.com',
            first_name='Dashboard',
            last_name='Drafts',
            password='pass12345',
        )
        now = timezone.now()
        drafts = [
            Batch.objects.create(
                name='Old draft without approvers',
                reference_number='BATCH-DASH-DRAFT-OLD',
                created_by=user,
                status=Batch.Status.DRAFT,
                invalid_transactions=1,
            ),
            Batch.objects.create(
                name='Mid-age draft',
                reference_number='BATCH-DASH-DRAFT-MID',
                created_by=user,
                status=Batch.Status.DRAFT,
            ),
            Batch.objects.create(
                name='Recent draft',
                reference_number='BATCH-DASH-DRAFT-NEW',
                created_by=user,
                status=Batch.Status.DRAFT,
            ),
        ]
        created_ats = [now - timedelta(days=40), now - timedelta(days=20), now - timedelta(days=2)]
        for batch, created_at in zip(drafts, created_ats):
            Batch.objects.filter(pk=batch.pk).update(created_at=created_at)
        for index, batch in enumerate(drafts[1:], start=1):
            BatchApprovalGroup.objects.create(
                batch=batch,
                group_order=1,
                group_name=f'Approver group {index}',
                required_approvals=1,
                created_by=user,
            )

        context = batch_views.get_dashboard_context(user)
        self.assertEqual(context['draft_health']['total'], 3)
        self.assertEqual(context['draft_health']['missing_approvers'], 1)
        self.assertEqual(context['draft_health']['with_invalid_rows'], 1)
        self.assertEqual(context['draft_health']['older_7'], 2)
        self.assertEqual(context['draft_health']['older_14'], 2)
        self.assertEqual(context['draft_health']['older_30'], 1)
        self.assertGreaterEqual(context['draft_health']['oldest_days'], 40)


class BatchNameGenerationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='batch_name_tester',
            email='batch-name@example.com',
            first_name='Batch',
            last_name='Tester',
            password='pass12345',
        )

    def test_new_batch_route_marks_redirected_draft_for_reversal_tour(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('vfmBatchProcessing:create_batch_transaction'),
            {'intent': 'csv', 'fragment': 'csv-upload'},
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('new_batch=1', response.url)
        self.assertIn('#csv-upload', response.url)

        form_response = self.client.get(response.url)

        self.assertEqual(form_response.status_code, 200)
        self.assertContains(form_response, 'data-auto-start="true"')

    def test_reversal_tour_is_auto_shown_once_per_user(self):
        FeatureTour.objects.create(
            user=self.user,
            feature_key='batch_reversal_v2',
        )
        draft = Batch.objects.create(
            name='Existing draft',
            created_by=self.user,
            status=Batch.Status.DRAFT,
        )
        self.client.force_login(self.user)
        edit_url = reverse(
            'vfmBatchProcessing:edit_batch_transaction',
            kwargs={'batch_id': draft.id},
        )

        first_response = self.client.get(edit_url)

        self.assertEqual(first_response.status_code, 200)
        self.assertContains(first_response, 'data-auto-start="false"')
        self.assertContains(first_response, 'id="chooseReversalSourceBtn"')
        self.assertContains(first_response, 'id="reversalTourConfig"')
        self.assertNotContains(first_response, 'Show me how')
        self.assertFalse(
            FeatureTour.objects.filter(
                user=self.user,
                feature_key='batch_reversal_v3',
            ).exists()
        )

        record_response = self.client.post(
            reverse('vfmBatchProcessing:reversal_tour_seen'),
            {'feature_key': 'batch_reversal_v3'},
        )

        self.assertEqual(record_response.status_code, 200)
        repeated_record_response = self.client.post(
            reverse('vfmBatchProcessing:reversal_tour_seen'),
            {'feature_key': 'batch_reversal_v3'},
        )

        self.assertEqual(repeated_record_response.status_code, 200)
        self.assertEqual(
            FeatureTour.objects.filter(
                user=self.user,
                feature_key='batch_reversal_v3',
            ).count(),
            1,
        )

        second_response = self.client.get(edit_url)

        self.assertEqual(second_response.status_code, 200)
        self.assertContains(second_response, 'data-auto-start="false"')
        self.assertNotContains(second_response, 'Show me how')

    def test_reversal_tour_auto_starts_for_existing_reversal_draft_only(self):
        reversal_draft = Batch.objects.create(
            name='Reversal Completed Batch',
            description='Reversal of Completed Batch (REF001)',
            created_by=self.user,
            status=Batch.Status.DRAFT,
        )
        regular_draft = Batch.objects.create(
            name='Regular draft',
            description='Standard batch description',
            created_by=self.user,
            status=Batch.Status.DRAFT,
        )
        self.client.force_login(self.user)

        reversal_response = self.client.get(
            reverse(
                'vfmBatchProcessing:edit_batch_transaction',
                kwargs={'batch_id': reversal_draft.id},
            ),
        )
        regular_response = self.client.get(
            reverse(
                'vfmBatchProcessing:edit_batch_transaction',
                kwargs={'batch_id': regular_draft.id},
            ),
        )

        self.assertContains(reversal_response, 'data-auto-start="true"')
        self.assertContains(reversal_response, 'data-is-reversal-edit="true"')
        self.assertContains(
            reversal_response,
            'id="chooseReversalSourceBtn" class="cbp-btn cbp-btn-ghost"',
        )
        self.assertContains(regular_response, 'data-auto-start="false"')
        self.assertContains(regular_response, 'data-is-reversal-edit="false"')
        self.assertContains(
            regular_response,
            'id="chooseReversalSourceBtn" class="cbp-btn cbp-btn-ghost hidden"',
        )

    def test_admin_global_tour_dismissal_suppresses_tour_for_unseen_users(self):
        FeatureTour.objects.create(
            user=None,
            feature_key='batch_reversal_v3',
        )
        draft = Batch.objects.create(
            name='Reversal Completed Batch',
            description='Reversal of Completed Batch (REF001)',
            created_by=self.user,
            status=Batch.Status.DRAFT,
        )
        self.client.force_login(self.user)

        response = self.client.get(
            reverse(
                'vfmBatchProcessing:edit_batch_transaction',
                kwargs={'batch_id': draft.id},
            ),
        )

        self.assertContains(response, 'data-auto-start="false"')
        self.assertFalse(
            FeatureTour.objects.filter(
                user=self.user,
                feature_key='batch_reversal_v3',
            ).exists()
        )

    def test_reversal_tour_seen_endpoint_rejects_unknown_features(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('vfmBatchProcessing:reversal_tour_seen'),
            {'feature_key': 'not-a-supported-feature'},
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(FeatureTour.objects.filter(user=self.user).exists())

    def test_admin_can_reset_a_user_feature_tour(self):
        from django.contrib import admin
        from django.test import RequestFactory

        feature_seen = FeatureTour.objects.create(
            user=self.user,
            feature_key='batch_reversal_v3',
        )
        model_admin = admin.site._registry[FeatureTour]
        request = RequestFactory().post('/')
        with patch.object(model_admin, 'message_user') as message_user:
            model_admin.reset_selected_feature_tours(
                request,
                FeatureTour.objects.filter(pk=feature_seen.pk),
            )

        message_user.assert_called_once()
        self.assertFalse(FeatureTour.objects.filter(pk=feature_seen.pk).exists())
        self.assertEqual(FeatureTour._meta.verbose_name_plural, 'Feature tours')

    @patch('vfmBatchProcessing.batch_services.timezone.localdate')
    def test_same_base_name_same_day_increments_sequence(self, localdate_mock):
        localdate_mock.return_value = timezone.datetime(2026, 7, 3).date()

        first = batch_services.generate_unique_batch_name('Loan')
        Batch.objects.create(name=first, created_by=self.user, status=Batch.Status.DRAFT)

        second = batch_services.generate_unique_batch_name('Loan')
        Batch.objects.create(name=second, created_by=self.user, status=Batch.Status.DRAFT)

        third = batch_services.generate_unique_batch_name('Loan')

        self.assertEqual(first, 'Loan_20260703_0001')
        self.assertEqual(second, 'Loan_20260703_0002')
        self.assertEqual(third, 'Loan_20260703_0003')

    @patch('vfmBatchProcessing.batch_services.timezone.localdate')
    def test_sequence_is_independent_per_base_name_and_date(self, localdate_mock):
        localdate_mock.return_value = timezone.datetime(2026, 7, 3).date()
        Batch.objects.create(name='Loan_20260703_0001', created_by=self.user, status=Batch.Status.DRAFT)

        self.assertEqual(batch_services.generate_unique_batch_name('Salary'), 'Salary_20260703_0001')

        localdate_mock.return_value = timezone.datetime(2026, 7, 4).date()
        self.assertEqual(batch_services.generate_unique_batch_name('Loan'), 'Loan_20260704_0001')

    @patch('vfmBatchProcessing.batch_services.timezone.localdate')
    def test_save_draft_repeated_base_name_generates_next_sequence(self, localdate_mock):
        localdate_mock.return_value = timezone.datetime(2026, 7, 3).date()
        Batch.objects.create(name='Loan_20260703_0001', created_by=self.user, status=Batch.Status.DRAFT)
        draft = Batch.objects.create(name='Untitled_Batch_20260703_0001', created_by=self.user, status=Batch.Status.DRAFT)

        batch_services.save_batch_draft(draft, {'batch_name': 'Loan', 'autosave': False}, self.user)

        draft.refresh_from_db()
        self.assertEqual(draft.name, 'Loan_20260703_0002')

    @patch('vfmBatchProcessing.batch_services.timezone.localdate')
    def test_name_preview_endpoint_uses_next_available_sequence(self, localdate_mock):
        localdate_mock.return_value = timezone.datetime(2026, 7, 3).date()
        Batch.objects.create(name='Loans_20260703_0001', created_by=self.user, status=Batch.Status.DRAFT)
        draft = Batch.objects.create(name='Untitled_Batch_20260703_0001', created_by=self.user, status=Batch.Status.DRAFT)
        self.client.force_login(self.user)

        response = self.client.get(
            reverse('vfmBatchProcessing:batch_draft_name_preview', kwargs={'batch_id': draft.id}),
            {'base_name': 'Loans'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['generated_name'], 'Loans_20260703_0002')

    @patch('vfmBatchProcessing.batch_services.timezone.localdate')
    def test_create_batch_reuses_empty_generated_draft(self, localdate_mock):
        localdate_mock.return_value = timezone.datetime(2026, 7, 3).date()
        self.client.force_login(self.user)

        first = self.client.post(reverse('vfmBatchProcessing:create_batch_transaction'))
        second = self.client.post(reverse('vfmBatchProcessing:create_batch_transaction'))

        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 201)
        self.assertEqual(first.json()['batch_id'], second.json()['batch_id'])
        self.assertEqual(Batch.objects.filter(created_by=self.user, status=Batch.Status.DRAFT).count(), 1)

    @patch('vfmBatchProcessing.batch_services.timezone.localdate')
    def test_new_draft_attaches_active_non_reviewer_approvers(self, localdate_mock):
        localdate_mock.return_value = timezone.datetime(2026, 7, 3).date()
        second_approver = User.objects.create_user(
            username='default-approver',
            email='default-approver@example.com',
            first_name='Default',
            last_name='Approver',
            password='pass12345',
        )
        reviewer = User.objects.create_user(
            username='reviewer-approver',
            email='reviewer-approver@example.com',
            first_name='Reviewer',
            last_name='Approver',
            password='pass12345',
        )
        inactive_approver = User.objects.create_user(
            username='inactive-approver',
            email='inactive-approver@example.com',
            first_name='Inactive',
            last_name='Approver',
            password='pass12345',
        )
        BatchApprover.objects.create(user=self.user, is_active=True)
        BatchApprover.objects.create(user=second_approver, is_active=True)
        BatchApprover.objects.create(user=reviewer, is_active=True, is_reviewer=True)
        BatchApprover.objects.create(user=inactive_approver, is_active=False)
        people_culture_manager = Role.objects.create(name='People & Culture Manager')
        chief_operations_officer = Role.objects.create(name='Chief Operations Officer')
        UserRole.objects.create(user=self.user, role=people_culture_manager)
        UserRole.objects.create(user=second_approver, role=chief_operations_officer)

        draft = batch_services.create_draft_batch(self.user)
        group = draft.approval_groups.get()

        self.assertEqual(
            group.group_name,
            'People & Culture Manager + Chief Operations Officer',
        )
        self.assertTrue(group.is_automatic_roster)
        self.assertEqual(group.required_approvals, 2)
        self.assertSetEqual(
            set(group.members.values_list('user_id', flat=True)),
            {self.user.id, second_approver.id},
        )
        self.assertTrue(batch_services.is_empty_generated_draft(draft))
        self.assertEqual(
            batch_services.get_or_create_reusable_draft_batch(self.user).id,
            draft.id,
        )
        batch_services.save_batch_draft(draft, {'approval_groups': []}, self.user)
        self.assertSetEqual(
            set(draft.approval_groups.get().members.values_list('user_id', flat=True)),
            {self.user.id, second_approver.id},
        )

    def test_opening_draft_reconciles_all_eligible_approvers(self):
        active_approver = User.objects.create_user(
            username='active-approver',
            email='active-approver@example.com',
            first_name='Active',
            last_name='Approver',
            password='pass12345',
        )
        reviewer = User.objects.create_user(
            username='draft-reviewer',
            email='draft-reviewer@example.com',
            first_name='Draft',
            last_name='Reviewer',
            password='pass12345',
        )
        BatchApprover.objects.create(user=active_approver, is_active=True)
        BatchApprover.objects.create(user=reviewer, is_active=True, is_reviewer=True)
        draft = Batch.objects.create(
            name='Existing Draft', created_by=self.user, status=Batch.Status.DRAFT,
        )

        self.client.force_login(self.user)
        first_open = self.client.get(
            reverse('vfmBatchProcessing:edit_batch_transaction', kwargs={'batch_id': draft.id}),
        )
        self.assertEqual(first_open.status_code, 200)

        group = draft.approval_groups.get()
        self.assertSetEqual(
            set(group.members.values_list('user_id', flat=True)), {active_approver.id},
        )

        second_approver = User.objects.create_user(
            username='new-active-approver',
            email='new-active@example.com',
            first_name='New',
            last_name='Approver',
            password='pass12345',
        )
        BatchApprover.objects.create(user=second_approver, is_active=True)
        BatchApprovalMember.objects.create(approval_group=group, user=reviewer)

        second_open = self.client.get(
            reverse('vfmBatchProcessing:edit_batch_transaction', kwargs={'batch_id': draft.id}),
        )
        self.assertEqual(second_open.status_code, 200)
        group.refresh_from_db()
        self.assertSetEqual(
            set(group.members.values_list('user_id', flat=True)),
            {active_approver.id, second_approver.id},
        )
        self.assertEqual(group.required_approvals, 2)

    @patch('vfmBatchProcessing.batch_services.timezone.localdate')
    def test_empty_autosave_does_not_update_draft_shell(self, localdate_mock):
        localdate_mock.return_value = timezone.datetime(2026, 7, 3).date()
        draft = batch_services.create_draft_batch(self.user)
        original_updated_at = draft.updated_at
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('vfmBatchProcessing:batch_draft_save', kwargs={'batch_id': draft.id}),
            data={
                'batch_name': '',
                'payment_type': '',
                'description': '',
                'approval_groups': [],
                'transactions': [],
                'autosave': True,
            },
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['skipped'])
        draft.refresh_from_db()
        self.assertEqual(draft.updated_at, original_updated_at)

    @patch('vfmBatchProcessing.batch_services.timezone.localdate')
    def test_submit_rechecks_generated_name_before_assigning(self, localdate_mock):
        localdate_mock.return_value = timezone.datetime(2026, 7, 3).date()
        Batch.objects.create(name='Loan_20260703_0001', created_by=self.user, status=Batch.Status.DRAFT)
        batch = Batch.objects.create(
            name='Loan',
            payment_type=Batch.PaymentType.SALARY,
            created_by=self.user,
            status=Batch.Status.DRAFT,
            total_transactions=1,
            total_amount=Decimal('100.00'),
            valid_transactions=1,
            invalid_transactions=0,
        )
        BatchTransaction.objects.create(
            batch=batch,
            source_account='SRC1',
            credited_account='DST1',
            beneficiary_name='John Doe',
            amount=Decimal('100.00'),
            reference='REF1',
            row_number=1,
            is_valid=True,
        )
        group = BatchApprovalGroup.objects.create(
            batch=batch,
            group_name='Approvers',
            group_order=1,
            required_approvals=2,
            created_by=self.user,
        )
        BatchApprovalMember.objects.create(approval_group=group, user=self.user)
        second_user = User.objects.create_user(
            username='secondapprover',
            email='secondapprover@example.com',
            first_name='Second',
            last_name='Approver',
            password='pass12345',
        )
        BatchApprovalMember.objects.create(approval_group=group, user=second_user)

        batch_services.submit_batch(batch, self.user)

        batch.refresh_from_db()
        self.assertEqual(batch.name, 'Loan_20260703_0002')
        self.assertEqual(batch.status, Batch.Status.PENDING_APPROVAL)

    def test_submit_allows_two_total_required_approvals_across_multiple_groups(self):
        batch = Batch.objects.create(
            name='Loan',
            payment_type=Batch.PaymentType.SALARY,
            created_by=self.user,
            status=Batch.Status.DRAFT,
            total_transactions=1,
            total_amount=Decimal('100.00'),
            valid_transactions=1,
            invalid_transactions=0,
        )
        BatchTransaction.objects.create(
            batch=batch,
            source_account='SRC1',
            credited_account='DST1',
            beneficiary_name='John Doe',
            amount=Decimal('100.00'),
            reference='REF1',
            row_number=1,
            is_valid=True,
        )
        group1 = BatchApprovalGroup.objects.create(
            batch=batch,
            group_name='Approvers A',
            group_order=1,
            required_approvals=1,
            created_by=self.user,
        )
        second_user = User.objects.create_user(
            username='approver2',
            email='approver2@example.com',
            first_name='Approver',
            last_name='Two',
            password='pass12345',
        )
        BatchApprovalMember.objects.create(approval_group=group1, user=self.user)
        BatchApprovalMember.objects.create(approval_group=group1, user=second_user)
        other_user = User.objects.create_user(
            username='secondapprover',
            email='secondapprover@example.com',
            first_name='Second',
            last_name='Approver',
            password='pass12345',
        )
        group2 = BatchApprovalGroup.objects.create(
            batch=batch,
            group_name='Approvers B',
            group_order=2,
            required_approvals=1,
            created_by=self.user,
        )
        BatchApprovalMember.objects.create(approval_group=group2, user=other_user)
        BatchApprovalMember.objects.create(approval_group=group2, user=self.user)

        batch_services.submit_batch(batch, self.user)

        batch.refresh_from_db()
        self.assertEqual(batch.status, Batch.Status.PENDING_APPROVAL)


class T24CSVPayloadTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='t24_payload_tester',
            email='t24-payload@example.com',
            first_name='T24',
            last_name='Payload',
            password='pass12345',
        )

    @patch.dict('os.environ', {
        'T24_MOBILE_FEE_CHARGES_DIR': '/t24/mobile-fee-charges',
        'T24_BATCHPROCESS_DIR': '/t24/batchprocess',
        'T24_BATCHPROCESSED_DIR': '/t24/batchprocessed',
    })
    def test_mobile_fee_charges_upload_to_own_directory_but_read_results_from_batchprocessed(self):
        mobile_batch = Batch(payment_type=Batch.PaymentType.MOBILE_FEE_CHARGES)

        self.assertEqual(
            _batch_t24_directory(mobile_batch, 'T24_BATCHPROCESS_DIR'),
            '/t24/mobile-fee-charges',
        )
        self.assertEqual(
            _batch_t24_directory(mobile_batch, 'T24_BATCHPROCESSED_DIR'),
            '/t24/batchprocessed',
        )

    @patch.dict('os.environ', {
        'T24_MOBILE_FEE_CHARGES_DIR': '/t24/mobile-fee-charges',
        'T24_BATCHPROCESS_DIR': '/t24/batchprocess',
    })
    def test_all_non_mobile_payment_types_route_to_batchprocess_directory(self):
        for payment_type, _label in Batch.PaymentType.choices:
            if payment_type == Batch.PaymentType.MOBILE_FEE_CHARGES:
                continue

            non_mobile_batch = Batch(payment_type=payment_type)
            self.assertEqual(
                _batch_t24_directory(non_mobile_batch, 'T24_BATCHPROCESS_DIR'),
                '/t24/batchprocess',
                msg=f'Payment type {payment_type} must route to T24_BATCHPROCESS_DIR',
            )

    @patch.dict('os.environ', {
        'T24_MOBILE_FEE_CHARGES_DIR': '/t24/mobile-fee-charges',
        'T24_BATCHPROCESS_DIR': '/t24/batchprocess',
    })
    def test_unknown_or_display_label_payment_types_route_to_batchprocess_directory(self):
        for payment_type in ('MOBILE_FEE_CHARGES', 'Mobile fee charges', 'unexpected_type', ''):
            non_mobile_batch = Batch(payment_type=payment_type)
            self.assertEqual(
                _batch_t24_directory(non_mobile_batch, 'T24_BATCHPROCESS_DIR'),
                '/t24/batchprocess',
                msg=f'Invalid payment type {payment_type!r} must route to T24_BATCHPROCESS_DIR',
            )

    def test_uploaded_template_headers_are_removed_and_only_four_required_columns_are_sent(self):
        batch = Batch.objects.create(
            name='T24 Payload Test',
            reference_number='BATCH-T24-PAYLOAD-1',
            created_by=self.user,
            csv_content=(
                'Debit Account,Credit Account,Credit Account Name,Transaction Amount,Transaction Reference\n'
                '10001,20002,Jane Doe,1500.50,REF001\n'
                '10003,20004,John Doe,99.00,REF002\n'
            ).encode('utf-8'),
        )

        payload = build_csv_payload(batch)

        self.assertEqual(payload, '10001,20002,1500.50,REF001\n10003,20004,99.00,REF002\n')
        for line in payload.splitlines():
            self.assertEqual(len(line.split(',')), 4)
        self.assertNotIn('Debit Account', payload)
        self.assertNotIn('Credit Account Name', payload)

    def test_mobile_fee_charges_allow_duplicate_transaction_references(self):
        batch = Batch.objects.create(
            name='Mobile Fee Charges',
            reference_number='BATCH-MOBILE-FEE-1',
            payment_type=Batch.PaymentType.MOBILE_FEE_CHARGES,
            created_by=self.user,
            csv_content=(
                'Debit Account,Credit Account,Credit Account Name,Transaction Amount,Transaction Reference\n'
                '10001,20002,Jane Doe,1500.50,REF001\n'
                '10003,20004,John Doe,99.00,REF001\n'
            ).encode('utf-8'),
        )

        result = batch_services.replace_batch_transactions(
            batch,
            [
                {
                    'source_account': '10001',
                    'credited_account': '20002',
                    'beneficiary_name': 'Jane Doe',
                    'amount': '1500.50',
                    'reference': 'REF001',
                },
                {
                    'source_account': '10003',
                    'credited_account': '20004',
                    'beneficiary_name': 'John Doe',
                    'amount': '99.00',
                    'reference': 'REF001',
                },
            ],
            self.user,
        )

        self.assertEqual(result['total_transactions'], 2)
        self.assertEqual(result['invalid_transactions'], 0)

    def test_incomplete_template_header_is_rejected_instead_of_sent_positionally(self):
        batch = Batch.objects.create(
            name='T24 Bad Header Test',
            reference_number='BATCH-T24-BAD-HEADER',
            created_by=self.user,
            csv_content=(
                'Debit Account,Credit Account,Credit Account Name,Transaction Amount\n'
                '10049,8010889,Dorothy Kachale,1311550\n'
            ).encode('utf-8'),
        )

        with self.assertRaisesMessage(Exception, 'missing required T24 column'):
            build_csv_payload(batch)

    def test_headerless_five_column_template_row_is_rejected_as_ambiguous(self):
        batch = Batch.objects.create(
            name='T24 Headerless Template Row Test',
            reference_number='BATCH-T24-HEADERLESS-5-COL',
            created_by=self.user,
            csv_content='10049,8010889,Dorothy Kachale,1311550,REF001\n'.encode('utf-8'),
        )

        with self.assertRaisesMessage(Exception, 'expected exactly 4 headerless T24 columns'):
            build_csv_payload(batch)

    def test_transaction_fallback_is_headerless_and_in_t24_column_order(self):
        batch = Batch.objects.create(
            name='T24 Transaction Fallback Test',
            reference_number='BATCH-T24-PAYLOAD-2',
            created_by=self.user,
        )
        BatchTransaction.objects.create(
            batch=batch,
            source_account='DEBIT1',
            credited_account='CREDIT1',
            beneficiary_name='Ignored Name',
            amount=Decimal('250.00'),
            reference='REF-FALLBACK',
            row_number=1,
            is_valid=True,
        )

        payload = build_csv_payload(batch)

        self.assertEqual(payload, 'DEBIT1,CREDIT1,250.00,REF-FALLBACK\n')
        self.assertEqual(len(payload.strip().split(',')), 4)
        self.assertNotIn('Ignored Name', payload)


class T24ResultFileCompletionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='t24_result_file_completion_user',
            email='result-file-completion@example.com',
            first_name='T24',
            last_name='Result User',
            password='pass12345',
        )
        self.batch = Batch.objects.create(
            name='T24 Result File Completion Test',
            reference_number='BATCH-T24-RESULT-FILE-COMPLETION',
            created_by=self.user,
            status=Batch.Status.PROCESSING,
        )
        self.submission = self.batch.t24_submissions.create(
            csv_filename='BATCH-T24-RESULT-FILE-COMPLETION.csv',
            csv_message='10001,20001,100.00,REF-001\n10002,20002,200.00,REF-002\n',
            transaction_count=2,
            status='uploaded',
        )

    def test_candidate_result_names_prefer_completed_text_file(self):
        candidates = _candidate_result_filenames(self.submission.csv_filename)

        self.assertEqual(
            candidates[0],
            'Results_for__BATCH-T24-RESULT-FILE-COMPLETION.csv.txt',
        )

    def test_partial_result_file_is_never_accepted(self):
        partial_content = 'FT1//1,DEBIT.ACCT.NO:1:1=10001\n'

        accepted = _result_file_is_complete_and_stable(
            self.submission,
            'Results_for__BATCH-T24-RESULT-FILE-COMPLETION.csv.txt',
            partial_content,
            expected_count=2,
            received_count=1,
        )

        self.assertFalse(accepted)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.status, 'uploaded')
        self.assertIn('expected 2 row(s), received 1', self.submission.error_message)
        self.assertEqual(self.batch.t24_result_records.count(), 0)

    def test_complete_file_requires_a_second_unchanged_observation(self):
        result_file_name = 'Results_for__BATCH-T24-RESULT-FILE-COMPLETION.csv.txt'
        full_content = (
            'FT1//1,DEBIT.ACCT.NO:1:1=10001\n'
            'FT2//1,DEBIT.ACCT.NO:1:1=10002\n'
        )

        first_check = _result_file_is_complete_and_stable(
            self.submission,
            result_file_name,
            full_content,
            expected_count=2,
            received_count=2,
        )
        self.submission.refresh_from_db()
        second_check = _result_file_is_complete_and_stable(
            self.submission,
            result_file_name,
            full_content,
            expected_count=2,
            received_count=2,
        )

        self.assertFalse(first_check)
        self.assertTrue(second_check)
        self.submission.refresh_from_db()
        self.assertEqual(self.submission.error_message, '')
        self.assertEqual(self.batch.t24_result_records.count(), 0)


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

    def test_retry_delay_uses_two_minute_base_interval(self):
        with patch('vfmBatchProcessing.tasks.random.randint', return_value=0):
            self.assertEqual(calculate_t24_retry_delay(1), 120)
            self.assertEqual(calculate_t24_retry_delay(2), 120)

    def test_retryable_t24_error_detection(self):
        self.assertTrue(is_retryable_t24_error(RuntimeError('Cannot connect to T24 server: timed out')))
        self.assertFalse(is_retryable_t24_error(RuntimeError('CSV was invalid')))

    def test_submit_task_records_filename_only_after_upload(self):
        batch = self.create_batch()

        def fake_send(batch_obj, wait_for_results=False):
            self.assertEqual(batch_obj.t24_csv_filename, '')
            batch_obj.t24_csv_filename = 'uploaded-batch.csv'
            batch_obj.save(update_fields=['t24_csv_filename', 'updated_at'])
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

    def test_t24_duplicate_validation_allows_same_base_when_full_names_differ(self):
        existing = self.create_batch(
            name='Salary_20260703_0001',
            reference_number='BATCH-001',
            t24_csv_filename='Salary_20260703_0001.csv',
        )
        batch = self.create_batch(
            name='Salary_20260703_0002',
            reference_number='BATCH-002',
            t24_csv_filename='',
        )

        _validate_unique_batch_name_for_t24(batch, 'Salary_20260703_0002.csv')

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
            result = submit_approved_batch_to_t24(str(batch.id))

        batch.refresh_from_db()
        self.assertFalse(result['submitted'])
        self.assertTrue(result['retry_scheduled'])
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
