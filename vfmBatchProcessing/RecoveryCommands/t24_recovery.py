import argparse
import hashlib
import logging
import shutil
import textwrap
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Dict, List, Tuple

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from vfmBatchProcessing import batch_services
from vfmBatchProcessing.models import Batch, BatchT24ResultRecord, BatchT24Submission
from vfmBatchProcessing.t24_integration import (
    _get_ssh_client,
    apply_results_to_transactions,
    insert_t24_result_records,
    parse_results_file,
)

logger = logging.getLogger(__name__)


def _clean(value) -> str:
    return str(value or '').strip()


def _amount_equal(left, right) -> bool:
    try:
        return Decimal(str(left or '0')).quantize(Decimal('0.01')) == Decimal(str(right or '0')).quantize(Decimal('0.01'))
    except Exception:
        return False


def find_batch(identifier: str) -> Batch:
    identifier = _clean(identifier)
    if not identifier:
        raise ValueError('Batch identifier is required.')
    qs = Batch.objects.filter(Q(name__iexact=identifier) | Q(reference_number__iexact=identifier) | Q(id__iexact=identifier))
    count = qs.count()
    if count == 1:
        return qs.get()
    if count > 1:
        raise ValueError(f'More than one batch matched {identifier!r}. Use the batch UUID or reference number.')
    qs = Batch.objects.filter(Q(name__icontains=identifier) | Q(reference_number__icontains=identifier))
    count = qs.count()
    if count == 1:
        return qs.get()
    if count > 1:
        matches = ', '.join(f'{b.reference_number} / {b.name}' for b in qs[:10])
        raise ValueError(f'More than one batch partially matched {identifier!r}: {matches}')
    raise ValueError(f'No batch found for {identifier!r}.')


def read_result_file(result_file: str) -> Tuple[str, str, bytes]:
    """Read result file from local path or T24 BATCHPROCESSED by filename/path."""
    result_file = _clean(result_file)
    if not result_file:
        raise ValueError('Result file is required.')

    try:
        with open(result_file, 'rb') as handle:
            data = handle.read()
        return result_file.rsplit('/', 1)[-1].rsplit('\\', 1)[-1], result_file, data
    except FileNotFoundError:
        pass

    ssh = _get_ssh_client()
    try:
        sftp = ssh.open_sftp()
        try:
            remote_path = result_file
            if '/' not in result_file:
                from vfmBatchProcessing.t24_integration import _env_required
                remote_path = f"{_env_required('T24_BATCHPROCESSED_DIR')}/{result_file}"
            with sftp.open(remote_path, 'rb') as handle:
                data = handle.read()
            return remote_path.rsplit('/', 1)[-1], remote_path, data
        finally:
            sftp.close()
    finally:
        ssh.close()


def verify_batch_against_results(batch: Batch, results: List[Dict]) -> Dict:
    transactions = list(batch.transactions.filter(is_valid=True).order_by('row_number'))
    rows = []
    account_matches = 0
    amount_matches = 0
    reference_matches = 0

    for idx, txn in enumerate(transactions):
        result = results[idx] if idx < len(results) else None
        columns = result.get('columns', {}) if result else {}
        result_credit = _clean(columns.get('credit_acct_no'))
        result_debit = _clean(columns.get('debit_acct_no'))
        result_amount = (
            batch_services._parse_t24_amount(columns.get('credit_amount'))
            or batch_services._parse_t24_amount(columns.get('amount_credited'))
            or batch_services._parse_t24_amount(columns.get('loc_amt_credited'))
            or batch_services._parse_t24_amount(columns.get('debit_amount'))
        )
        raw = result.get('raw', '') if result else ''
        account_ok = bool(result) and (
            not result_credit or result_credit == _clean(txn.credited_account) or result_debit == _clean(txn.source_account)
        )
        amount_ok = bool(result) and (not result_amount or _amount_equal(result_amount, txn.amount))
        reference_ratio = SequenceMatcher(None, _clean(txn.reference).lower(), raw.lower()).ratio() if result else 0
        reference_ok = bool(result) and (_clean(txn.reference).lower() in raw.lower() or reference_ratio >= 0.55)

        account_matches += 1 if account_ok else 0
        amount_matches += 1 if amount_ok else 0
        reference_matches += 1 if reference_ok else 0
        rows.append({
            'row': txn.row_number,
            'txn_account': txn.credited_account,
            'result_credit_account': result_credit,
            'result_debit_account': result_debit,
            'txn_amount': str(txn.amount),
            'result_amount': str(result_amount or ''),
            'success': result.get('success') if result else False,
            'account_ok': account_ok,
            'amount_ok': amount_ok,
            'reference_ok': reference_ok,
            'message': (result.get('error_message') or result.get('status') or '') if result else 'Missing result row',
        })

    total = len(transactions)
    return {
        'transaction_count': total,
        'result_count': len(results),
        'count_matches': total == len(results),
        'account_matches': account_matches,
        'amount_matches': amount_matches,
        'reference_matches': reference_matches,
        'account_match_percent': round((account_matches / total) * 100, 1) if total else 0,
        'amount_match_percent': round((amount_matches / total) * 100, 1) if total else 0,
        'reference_match_percent': round((reference_matches / total) * 100, 1) if total else 0,
        'rows': rows,
    }


def apply_manual_result_file(batch_identifier: str, result_file: str, *, apply: bool = False, force: bool = False) -> Dict:
    batch = find_batch(batch_identifier)
    result_file_name, result_path, data = read_result_file(result_file)
    content = data.decode('utf-8', errors='replace')
    results = parse_results_file(content)
    if not results:
        raise ValueError(f'Result file {result_file!r} was empty or could not be parsed.')

    verification = verify_batch_against_results(batch, results)
    safe_enough = verification['count_matches'] and (
        verification['account_match_percent'] >= 80 or verification['reference_match_percent'] >= 80
    )
    if not force and not safe_enough:
        return {'applied': False, 'requires_force': True, 'batch': batch, 'result_file_name': result_file_name, 'result_path': result_path, 'verification': verification, 'message': 'Verification confidence is too low. Re-run with force=True / --force if Operations confirms this is the correct file.'}

    if not apply:
        return {'applied': False, 'requires_force': False, 'batch': batch, 'result_file_name': result_file_name, 'result_path': result_path, 'verification': verification, 'message': 'Dry run only. Re-run with apply=True / --apply to write results.'}

    with transaction.atomic():
        locked = Batch.objects.select_for_update().get(pk=batch.pk)
        submission = locked.t24_submissions.select_for_update().filter(csv_filename=locked.t24_csv_filename).order_by('-created_at').first()
        if not submission:
            submission = BatchT24Submission.objects.create(batch=locked, csv_filename=locked.t24_csv_filename or '', remote_path='', csv_sha256='', csv_message='', transaction_count=locked.transactions.filter(is_valid=True).count(), status=BatchT24Submission.Status.UPLOADED, uploaded_at=locked.t24_submitted_at)

        BatchT24ResultRecord.objects.filter(batch=locked, result_file_name=result_file_name).delete()
        inserted = insert_t24_result_records(locked, submission, results, result_file_name)
        success_count, failure_count = apply_results_to_transactions(locked, results)
        submission.results_content = content
        submission.results_file_data = data
        submission.results_filename = result_file_name
        submission.results_sha256 = hashlib.sha256(data).hexdigest()
        submission.results_received_at = timezone.now()
        submission.last_checked_at = timezone.now()
        submission.completed_at = timezone.now()
        submission.status = BatchT24Submission.Status.RESULTS_APPLIED
        submission.error_message = '' if failure_count == 0 else f'{failure_count} T24 transaction(s) failed.'
        submission.save(update_fields=['results_content', 'results_file_data', 'results_filename', 'results_sha256', 'results_received_at', 'last_checked_at', 'completed_at', 'status', 'error_message', 'updated_at'])
        locked.status = Batch.Status.COMPLETED
        locked.processing_workflow_state = Batch.ProcessingWorkflowState.COMPLETED if failure_count == 0 else Batch.ProcessingWorkflowState.FAILED
        locked.processed_at = timezone.now()
        locked.t24_last_error = ''
        locked.t24_last_error_at = None
        locked.save(update_fields=['status', 'processing_workflow_state', 'processed_at', 't24_last_error', 't24_last_error_at', 'updated_at'])

    return {'applied': True, 'batch': batch, 'result_file_name': result_file_name, 'result_path': result_path, 'inserted': inserted, 'success_count': success_count, 'failure_count': failure_count, 'verification': verification, 'message': 'T24 result file applied successfully.'}


class ApplyT24ResultFileCommand(BaseCommand):
    help = 'Recover a T24 batch by manually verifying and applying a result file.'

    def create_parser(self, prog_name, subcommand, **kwargs):
        parser = super().create_parser(prog_name, subcommand, **kwargs)
        parser.description = self._build_help(use_color=True)
        parser.formatter_class = argparse.RawDescriptionHelpFormatter
        return parser

    def print_help(self, prog_name, subcommand):
        use_color = self.style.ERROR('x') != 'x'
        self.stdout.write(self._build_help(use_color=use_color))

    def _build_help(self, *, use_color: bool) -> str:
        term_width = shutil.get_terminal_size(fallback=(100, 24)).columns
        width = min(max(term_width, 88), 120)

        def c(text: str, code: str) -> str:
            return f'\033[{code}m{text}\033[0m' if use_color else text

        title = c('T24 Batch Recovery', '1;36')
        subtitle = c('Safely verify and apply a T24 result file to a batch', '37')
        rule = c('═' * width, '36')
        thin = c('─' * width, '90')

        lines = [
            rule,
            f'{title}\n{subtitle}',
            rule,
            '',
            c('USAGE', '1;33'),
            '  python manage.py recovery --batch BATCH --result-file FILE [options]',
            '',
            c('WHAT THIS COMMAND DOES', '1;33'),
            '  1. Reads a T24 result file from your computer, a remote SFTP path, or BATCHPROCESSED.',
            '  2. Matches it against the selected batch by row count, account, amount, and reference text.',
            '  3. Prints a verification summary first. No database records are changed unless --apply is used.',
            '',
            c('SAFE DEFAULT', '1;32'),
            f"  {c('DRY RUN:', '1;32')} running without --apply only verifies the file and prints confidence results.",
            f"  {c('WRITE MODE:', '1;31')} add --apply only after the verification confirms the file is correct.",
            '',
            self._table(
                headers=('Required input', 'Short', 'What to provide'),
                rows=(
                    ('--batch BATCH', '-b', 'Batch UUID, reference number, exact name, or unique partial name.'),
                    ('--result-file FILE', '-f', 'Local path, remote SFTP path, or filename in BATCHPROCESSED.'),
                ),
                use_color=use_color,
            ),
            '',
            self._table(
                headers=('Option', 'Short', 'When to use it'),
                rows=(
                    ('--show-rows', '-s', 'Print row-by-row checks for troubleshooting and audit review.'),
                    ('--apply', '-a', 'Write result records and update the batch after a successful verification.'),
                    ('--force', '-y', 'Override low-confidence safety checks. Use only with --apply after Operations confirms.'),
                    ('--no-color', '', 'Disable terminal colors if output is being copied to a ticket or log file.'),
                ),
                use_color=use_color,
            ),
            '',
            c('RESULT FILE CAN BE', '1;33'),
            '  • Local file:        ./downloads/RESULT_001.csv',
            '  • Remote SFTP path:  /remote/t24/BATCHPROCESSED/RESULT_001.csv',
            '  • Remote filename:   RESULT_001.csv',
            '',
            c('EXAMPLES', '1;33'),
            f"  {c('Preview only', '1;32')}        python manage.py recovery -b BATCH-2026-001 -f RESULT_001.csv",
            f"  {c('Detailed preview', '1;32')}    python manage.py recovery -b BATCH-2026-001 -f RESULT_001.csv --show-rows",
            f"  {c('Apply verified file', '1;31')} python manage.py recovery -b BATCH-2026-001 -f RESULT_001.csv --apply",
            f"  {c('Emergency override', '1;31')}  python manage.py recovery -b BATCH-2026-001 -f RESULT_001.csv --force --apply",
            '',
            c('CONFIDENCE RULES', '1;33'),
            '  ✓ Result row count should match the batch transaction count.',
            '  ✓ Account match or reference/raw-text match should be at least 80%.',
            '  ! If confidence is low, nothing is written unless both --force and --apply are provided.',
            '',
            c('SHORTCUT COMMANDS', '1;33'),
            '  This project may also expose the same recovery command as: t24apply, t24fix, t24recover.',
            '',
            thin,
        ]
        return '\n'.join(lines)

    def _table(self, *, headers, rows, use_color: bool) -> str:
        def c(text: str, code: str) -> str:
            return f'\033[{code}m{text}\033[0m' if use_color else text

        widths = [len(header) for header in headers]
        for row in rows:
            for idx, value in enumerate(row):
                widths[idx] = max(widths[idx], len(value))

        def render_row(values):
            return '  │ ' + ' │ '.join(str(value).ljust(widths[idx]) for idx, value in enumerate(values)) + ' │'

        top = '  ┌' + '┬'.join('─' * (width + 2) for width in widths) + '┐'
        sep = '  ├' + '┼'.join('─' * (width + 2) for width in widths) + '┤'
        bottom = '  └' + '┴'.join('─' * (width + 2) for width in widths) + '┘'
        rendered = [c(top, '90'), c(render_row(headers), '1;37'), c(sep, '90')]
        rendered.extend(render_row(row) for row in rows)
        rendered.append(c(bottom, '90'))
        return '\n'.join(rendered)

    def add_arguments(self, parser):
        parser.formatter_class = argparse.RawDescriptionHelpFormatter

        required = parser.add_argument_group('required recovery inputs')
        required.add_argument(
            '--batch',
            '-b',
            required=True,
            metavar='BATCH',
            help='Batch UUID, reference number, exact name, or unique partial name.',
        )
        required.add_argument(
            '--result-file',
            '-f',
            required=True,
            metavar='FILE',
            help='Local path, remote SFTP path, or filename in the T24 BATCHPROCESSED directory.',
        )

        actions = parser.add_argument_group('actions and safety options')
        actions.add_argument(
            '--apply',
            '-a',
            action='store_true',
            help='Write result records and update the batch. Omit this flag for a safe dry run.',
        )
        actions.add_argument(
            '--force',
            '-y',
            action='store_true',
            help='Allow applying a low-confidence match. Use only with --apply after manual confirmation.',
        )
        actions.add_argument(
            '--show-rows',
            '-s',
            action='store_true',
            help='Print row-by-row verification details for troubleshooting.',
        )

    def handle(self, *args, **options):
        try:
            result = apply_manual_result_file(options['batch'], options['result_file'], apply=options['apply'], force=options['force'])
        except Exception as exc:
            raise CommandError(str(exc)) from exc

        batch = result['batch']
        verification = result['verification']
        self.stdout.write(self.style.MIGRATE_HEADING('T24 manual result verification'))
        self.stdout.write(f"Batch: {batch.reference_number} / {batch.name} / {batch.id}")
        self.stdout.write(f"Result file: {result['result_file_name']}")
        self.stdout.write(f"Result path: {result['result_path']}")
        self.stdout.write(f"Sent rows: {verification['transaction_count']} | Result rows: {verification['result_count']} | Count match: {verification['count_matches']}")
        self.stdout.write(f"Account match: {verification['account_matches']}/{verification['transaction_count']} ({verification['account_match_percent']}%)")
        self.stdout.write(f"Amount match: {verification['amount_matches']}/{verification['transaction_count']} ({verification['amount_match_percent']}%)")
        self.stdout.write(f"Reference/raw match: {verification['reference_matches']}/{verification['transaction_count']} ({verification['reference_match_percent']}%)")

        if options['show_rows']:
            self.stdout.write('')
            for row in verification['rows']:
                status = 'OK' if (row['account_ok'] or row['reference_ok']) else 'CHECK'
                self.stdout.write(f"Row {row['row']}: {status} | txn_acct={row['txn_account']} | result_cr={row['result_credit_account']} | result_dr={row['result_debit_account']} | txn_amt={row['txn_amount']} | result_amt={row['result_amount']} | success={row['success']} | {row['message']}")

        if result.get('requires_force'):
            self.stdout.write(self.style.WARNING(result['message']))
            self.stdout.write(self.style.WARNING('Nothing was written. Use --force --apply only after confirming with Operations.'))
            return

        if result['applied']:
            self.stdout.write(self.style.SUCCESS(f"Applied successfully: inserted={result['inserted']}, success={result['success_count']}, failed={result['failure_count']}"))
        else:
            self.stdout.write(self.style.WARNING(result['message']))
            self.stdout.write('Nothing was written. Add --apply to apply this file.')
