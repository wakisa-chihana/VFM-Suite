"""
t24_integration.py
~~~~~~~~~~~~~~~~~~
T24 integration for the batch processing app.

All configuration is read from environment variables (set in your .env file
and loaded by django-environ / python-decouple / however your project loads .env).

Flow
----
1.  All approvers approve  →  update_approval_status() fires
2.  send_batch_to_t24() is called inside update_approval_status():
      a. Atomically transitions batch from APPROVED → PROCESSING
         using SELECT FOR UPDATE + conditional UPDATE. If the batch is already
         in any other status the function raises T24SendError immediately —
         this is the primary double-send guard.
        b. Reads the stored CSV content (or BatchTransaction rows as fallback).
        c. Strips the heading row and any trailing whitespace / non-breaking spaces.
        d. SFTPs the headerless .csv to <T24_BATCHPROCESS_DIR>/<ref>_<timestamp>.csv
           (mobile fee charge batches are uploaded to <T24_MOBILE_FEE_CHARGES_DIR> instead)
        e. Saves the CSV filename to batch.t24_csv_filename AFTER the upload
            succeeds so retries do not get blocked by a filename that never left
            the client.
        f. Polls BATCHPROCESSED/ for Results_for__<ref>_<timestamp>.csv.txt.
           T24 writes results for EVERY batch type (including mobile fee
           charges) to BATCHPROCESSED/. Only the upload folder differs.
        g. Parses results, writes FT IDs to BatchTransaction.external_reference.
        h. Moves the .csv from BATCHPROCESS/ → BATCHARCHIVE/ (clean queue).
3.  All succeeded  → batch status = APPROVED  (set by update_approval_status caller)
    Any failed     → batch status = REJECTED   (set by update_approval_status caller)

CSV format sent to T24 (one line per transaction, NO heading row)
-----------------------------------------------------------------
source_account,credited_account,amount,reference
e.g.:  10049,7068581,300000,DIS-LO2614586552

Double-processing protection (5 layers)
----------------------------------------
Layer 1 – Atomic DB transition: SELECT FOR UPDATE flips batch to PROCESSING
          before any network call. Concurrent requests see PROCESSING and are
          rejected immediately — no race condition possible.
Layer 2 – CSV filename persisted to DB before upload: if the process crashes
          after upload but before results arrive, the filename is recoverable.
Layer 3 – Unique filename: <ref>_<timestamp>.csv — different every run.
Layer 4 – T24 transaction ID uniqueness: T24 rejects duplicate references.
Layer 5 – Archive after completion: CSV moved out of queue into BATCHARCHIVE/.

Folder state after completion
------------------------------
BATCHPROCESS/    → empty (CSV moved out)
BATCHPROCESSED/  → Results_for__<ref>_<timestamp>.csv.txt  (T24 results — audit trail)
BATCHARCHIVE/    → <ref>_<timestamp>.csv                   (original CSV — audit trail)

Required model fields on Batch (add via migration if not present)
-----------------------------------------------------------------
t24_csv_filename  = models.CharField(max_length=255, blank=True, default='')
t24_submitted_at  = models.DateTimeField(null=True, blank=True)

.env keys
---------
# T24 server SSH connection
T24_SSH_HOST        = 192.168.1.50
T24_SSH_PORT        = 22
T24_SSH_USER        = t24user
T24_SSH_PASSWORD    = secret               # leave blank if using key auth
T24_SSH_KEY_PATH    = /home/app/.ssh/id_rsa  # leave blank if using password

# Directories ON the T24 server
# T24_SSH_KNOWN_HOSTS_FILE = /home/app/.ssh/known_hosts
T24_BATCHPROCESS_DIR    = /t24/database/live/bnk/bnk.run/BATCHPROCESS
T24_BATCHPROCESSED_DIR  = /t24/database/live/bnk/bnk.run/BATCHPROCESSED
T24_BATCHARCHIVE_DIR    = /t24/database/live/bnk/bnk.run/BATCHARCHIVE
# Upload-only folder for mobile fee charge batches (results still go to BATCHPROCESSED)
T24_MOBILE_FEE_CHARGES_DIR = /t24/database/live/bnk/bnk.run/MOBILECHARGES

# Polling
T24_RESULT_POLL_INTERVAL = 5    # seconds between SFTP checks
T24_RESULT_POLL_TIMEOUT  = 300  # give up after this many seconds

# SSH algorithm compatibility
T24_SSH_DISABLED_PUBKEY_ALGOS = rsa-sha2-256,rsa-sha2-512
T24_SSH_DISABLED_KEX_ALGOS   = ecdh-sha2-nistp256,ecdh-sha2-nistp384,ecdh-sha2-nistp521,curve25519-sha256,curve25519-sha256@libssh.org,diffie-hellman-group-exchange-sha256,diffie-hellman-group-exchange-sha1,diffie-hellman-group16-sha512,diffie-hellman-group18-sha512,diffie-hellman-group14-sha256
"""

import hashlib
import logging
import os
import re
import time
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from django.db import transaction as db_transaction
from django.utils import timezone

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# .env / environment config helpers
# ---------------------------------------------------------------------------

def _env(key: str, default: str = '') -> str:
    return os.environ.get(key, default).strip()


def _env_required(key: str) -> str:
    value = os.environ.get(key, '').strip()
    if not value:
        raise RuntimeError(
            f"Required environment variable '{key}' is not set. "
            f"Add it to your .env file."
        )
    return value


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


def _env_file_mode(key: str, default: str = '775') -> int:
    value = _env(key, default).lower().removeprefix('0o')
    try:
        return int(value, 8)
    except ValueError as exc:
        raise RuntimeError(
            f"Environment variable {key} must be an octal file mode like 664, 775, or 777."
        ) from exc


def _batch_upload_directory(batch) -> str:
    """Return the only valid T24 upload directory for this batch.

    Mobile fee charge batches are uploaded to their own folder; every other
    batch type is uploaded to BATCHPROCESS.
    """
    from .models import Batch

    if getattr(batch, 'payment_type', '') == Batch.PaymentType.MOBILE_FEE_CHARGES:
        return _env_required('T24_MOBILE_FEE_CHARGES_DIR')
    return _env_required('T24_BATCHPROCESS_DIR')


def _batch_results_directory(batch) -> str:
    """Return the T24 result directory.

    T24 writes the results file for EVERY batch type (including mobile fee
    charges) to BATCHPROCESSED. Only the upload directory differs
    (see _batch_upload_directory), so this does not depend on the batch.
    """
    return _env_required('T24_BATCHPROCESSED_DIR')


def _batch_t24_directory(batch, default_key: str) -> str:
    """Backward-compatible wrapper for callers using the old directory helper."""
    if default_key == 'T24_BATCHPROCESS_DIR':
        return _batch_upload_directory(batch)
    if default_key == 'T24_BATCHPROCESSED_DIR':
        return _batch_results_directory(batch)
    raise ValueError(f'Unsupported T24 directory key: {default_key}')


# ---------------------------------------------------------------------------
# SSH / SFTP connection
# ---------------------------------------------------------------------------

def _get_ssh_client():
    """
    Return an open paramiko SSHClient connected to the T24 server.
    Caller is responsible for closing it.
    """
    try:
        import paramiko
    except ImportError:
        raise RuntimeError(
            "paramiko is required for SSH transport. "
            "Add it to your requirements: pip install paramiko"
        )

    host     = _env_required('T24_SSH_HOST')
    port     = _env_int('T24_SSH_PORT', 22)
    user     = _env_required('T24_SSH_USER')
    password = _env('T24_SSH_PASSWORD')
    key_path = _env('T24_SSH_KEY_PATH')

    disabled_pubkeys = [
        a.strip() for a in _env(
            'T24_SSH_DISABLED_PUBKEY_ALGOS',
            'rsa-sha2-256,rsa-sha2-512',
        ).split(',') if a.strip()
    ]
    disabled_kex = [
        a.strip() for a in _env(
            'T24_SSH_DISABLED_KEX_ALGOS',
            'ecdh-sha2-nistp256,ecdh-sha2-nistp384,ecdh-sha2-nistp521,'
            'curve25519-sha256,curve25519-sha256@libssh.org,'
            'diffie-hellman-group-exchange-sha256,diffie-hellman-group-exchange-sha1,'
            'diffie-hellman-group16-sha512,diffie-hellman-group18-sha512,'
            'diffie-hellman-group14-sha256',
        ).split(',') if a.strip()
    ]

    disabled_algorithms: Dict = {}
    if disabled_pubkeys:
        disabled_algorithms['pubkeys'] = disabled_pubkeys
    if disabled_kex:
        disabled_algorithms['kex'] = disabled_kex

    if disabled_algorithms:
        logger.debug("T24 SSH: disabled algorithms: %s", disabled_algorithms)

    client = paramiko.SSHClient()
    known_hosts_file = _env_required('T24_SSH_KNOWN_HOSTS_FILE')
    client.load_host_keys(known_hosts_file)
    client.set_missing_host_key_policy(paramiko.RejectPolicy())

    connect_kwargs: Dict = dict(
        hostname=host,
        port=port,
        username=user,
        timeout=30,
        disabled_algorithms=disabled_algorithms,
    )

    if key_path:
        connect_kwargs['key_filename'] = key_path
        logger.debug("T24 SSH: connecting with key %s", key_path)
    elif password:
        connect_kwargs['password'] = password
        logger.debug("T24 SSH: connecting with password auth")
    else:
        raise RuntimeError(
            "Either T24_SSH_PASSWORD or T24_SSH_KEY_PATH must be set in .env"
        )

    client.connect(**connect_kwargs)
    logger.info("T24 SSH: connected to %s:%s as %s", host, port, user)
    return client


# ---------------------------------------------------------------------------
# CSV helpers
# ---------------------------------------------------------------------------

# The exact 4 backend fields T24 expects — in this order, no others.
# User uploads use display headers; the outgoing T24 file must still be
# headerless and contain only Debit Account, Credit Account,
# Transaction Amount, Transaction Reference values in this order.
T24_COLUMNS = ('source_account', 'credited_account', 'amount', 'reference')
T24_DISPLAY_HEADERS = {
    'debit account': 'source_account',
    'credit account': 'credited_account',
    'transaction amount': 'amount',
    'transaction reference': 'reference',
}
KNOWN_TEMPLATE_HEADERS = set(T24_DISPLAY_HEADERS) | {'credit account name'}


def _clean_cell(value: str) -> str:
    """Strip non-breaking spaces, regular whitespace, and stray trailing chars."""
    return str(value).replace('\xa0', '').strip()


def _header_column_index(row: List[str]) -> Optional[Dict[str, int]]:
    """Return T24 field -> column index when row is a supported heading row.

    If a row looks like the VFM user-facing template but is missing one of
    the T24-required columns, fail loudly. Without this guard, a malformed
    header such as "Debit Account,Credit Account,Credit Account Name,Transaction Amount"
    could be treated as positional data and sent to T24 with the account name
    in the amount column.
    """
    mapping: Dict[str, int] = {}
    seen_template_headers = set()
    for index, cell in enumerate(row):
        header = _clean_cell(cell).lower()
        if header in KNOWN_TEMPLATE_HEADERS:
            seen_template_headers.add(header)
        field = T24_DISPLAY_HEADERS.get(header, header)
        if field in T24_COLUMNS and field not in mapping:
            mapping[field] = index

    if set(T24_COLUMNS).issubset(mapping):
        return mapping
    if seen_template_headers:
        missing = [T24_DISPLAY_HEADERS[field] for field in T24_DISPLAY_HEADERS if T24_DISPLAY_HEADERS[field] not in mapping]
        raise T24SendError(
            "Stored CSV appears to be a VFM batch template but is missing required "
            f"T24 column(s): {', '.join(missing)}. Download the latest template and include Transaction Reference."
        )
    return None


def build_csv_payload(batch) -> str:
    """
    Build the exact headerless 4-column CSV sent to T24:

        source_account,credited_account,amount,reference

    Rules:
    - NO heading row.
    - ONLY the 4 required columns — any extra columns in the stored CSV are dropped.
    - References are cleaned of \\xa0 and stray whitespace.
    - Empty rows are skipped.

    Primary source: batch.csv_content, which is stored as the canonical
    headerless 4-column T24 CSV at upload time.
    Fallback: validated BatchTransaction rows from the database.
    """
    import csv
    import io

    # ------------------------------------------------------------------
    # Primary: use the stored canonical T24 CSV. Older batches may still have
    # the five-column upload template stored here, so header mapping/rejection
    # remains as a backwards-compatible safety net.
    # ------------------------------------------------------------------
    if batch.csv_content:
        raw = bytes(batch.csv_content)
        for encoding in ('utf-8-sig', 'utf-8', 'cp1252'):
            try:
                text = raw.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = raw.decode('utf-8', errors='replace')

        reader = csv.reader(io.StringIO(text))
        rows = list(reader)

        if not rows:
            raise T24SendError(f"Batch {batch.reference_number}: stored CSV is empty.")

        # Detect and consume the heading row. Supports both the current
        # user-facing upload template headers and the legacy internal field names.
        col_index = _header_column_index(rows[0])  # mapping: {field_name: column_index}
        start_row = 1 if col_index else 0

        output = io.StringIO()
        writer = csv.writer(output, lineterminator='\n')
        count = 0

        for row in rows[start_row:]:
            cleaned = [_clean_cell(c) for c in row]
            if not any(cleaned):
                continue  # skip blank lines

            if col_index:
                # Extract only the 4 required columns in the correct order
                try:
                    data_row = [cleaned[col_index[col]] for col in T24_COLUMNS]
                except IndexError:
                    raise T24SendError(
                        f"Batch {batch.reference_number}: a CSV row has fewer columns "
                        f"than the heading suggests. Row: {row}"
                    )
            else:
                # No heading detected. Support the legacy 4-column T24 positional
                # format only. Five-column VFM template data without a header is
                # ambiguous and unsafe because column 3 is Credit Account Name,
                # not Transaction Amount.
                if len(cleaned) != 4:
                    raise T24SendError(
                        f"Batch {batch.reference_number}: CSV row has {len(cleaned)} column(s); expected exactly 4 "
                        f"headerless T24 columns (Debit Account, Credit Account, Transaction Amount, Transaction Reference). "
                        "If using the VFM template, keep the heading row including Transaction Reference."
                    )
                data_row = cleaned

            # Validate no empty required values
            if not all(data_row):
                raise T24SendError(
                    f"Batch {batch.reference_number}: CSV row has an empty required value. "
                    f"Row: {data_row}"
                )
            lowered_data = {_clean_cell(value).lower() for value in data_row}
            if lowered_data & KNOWN_TEMPLATE_HEADERS:
                raise T24SendError(
                    f"Batch {batch.reference_number}: refusing to send CSV header/template values to T24. "
                    f"Row: {data_row}"
                )

            writer.writerow(data_row)
            count += 1

        if count == 0:
            raise T24SendError(
                f"Batch {batch.reference_number}: CSV produced 0 data rows after stripping heading."
            )

        payload = output.getvalue()
        logger.info(
            "Batch %s: built headerless 4-column CSV from stored content (%d row(s)).",
            batch.reference_number, count,
        )
        return payload

    # ------------------------------------------------------------------
    # Fallback: build from BatchTransaction rows
    # ------------------------------------------------------------------
    output = io.StringIO()
    writer = csv.writer(output, lineterminator='\n')
    count = 0

    for txn in batch.transactions.filter(is_valid=True).order_by('row_number'):
        ref = _clean_cell(txn.reference)
        if not ref:
            raise T24SendError(
                f"Transaction row {txn.row_number} has an empty reference."
            )
        writer.writerow([
            _clean_cell(txn.source_account),
            _clean_cell(txn.credited_account),
            _clean_cell(str(txn.amount)),
            ref,
        ])
        count += 1

    if count == 0:
        raise T24SendError(
            f"Batch {batch.reference_number} has no valid transactions to send."
        )

    payload = output.getvalue()
    logger.info(
        "Batch %s: built headerless 4-column CSV from transaction rows (%d row(s)).",
        batch.reference_number, count,
    )
    return payload


def csv_filename(batch) -> str:
    """
    Unique filename for the CSV sent to T24.

    The user-facing batch name is the intended T24 file name stem. It is
    sanitised before use so the remote filename is safe and predictable.
    """
    stem = re.sub(r'[^A-Za-z0-9._-]+', '_', (batch.name or batch.reference_number).strip()).strip('._-')
    if not stem:
        stem = str(batch.reference_number)
    if not stem.lower().endswith('.csv'):
        stem = f'{stem}.csv'
    return stem


def _validate_unique_batch_name_for_t24(batch, filename: str) -> None:
    """Prevent sending duplicate user-facing batch names / T24 filenames."""
    from .models import Batch

    batch_name = (batch.name or '').strip()
    if not batch_name:
        raise T24SendError(f"Batch {batch.reference_number} cannot be sent to T24: batch name is required.")

    duplicate_name = (
        Batch.objects
        .filter(name__iexact=batch_name)
        .exclude(pk=batch.pk)
        .exclude(status=Batch.Status.CANCELLED)
        .first()
    )
    if duplicate_name:
        raise T24SendError(
            f"Batch name '{batch_name}' is already used by {duplicate_name.reference_number}. "
            "Use a unique batch name before sending this file to T24."
        )

    duplicate_filename = (
        Batch.objects
        .filter(t24_csv_filename__iexact=filename)
        .exclude(pk=batch.pk)
        .first()
    )
    if duplicate_filename:
        raise T24SendError(
            f"The T24 file name '{filename}' was already used by {duplicate_filename.reference_number}. "
            "Use a unique batch name before sending this file to T24."
        )


# ---------------------------------------------------------------------------
# Atomic status transition (Layer 1 double-send guard)
# ---------------------------------------------------------------------------

def _claim_batch_for_processing(batch) -> 'Batch':
    """
    Atomically transition an approved batch to PROCESSING.
    Raises T24SendError if the batch is in any other status.
    """
    from .models import Batch

    with db_transaction.atomic():
        locked = Batch.objects.select_for_update().get(pk=batch.pk)

        if locked.status not in (Batch.Status.APPROVED, Batch.Status.PENDING_RETRY):
            raise T24SendError(
                f"Batch {locked.reference_number} cannot be sent to T24: "
                f"expected status APPROVED or PENDING_RETRY but found '{locked.status}'. "
                f"This usually means a concurrent submission already claimed it."
            )

        locked.status = Batch.Status.PROCESSING
        locked.save(update_fields=['status', 'updated_at'])
        from .realtime import broadcast_authoriser_batch_update
        db_transaction.on_commit(lambda batch_id=locked.id: broadcast_authoriser_batch_update(batch_id, 'Batch status changed to processing'))
        logger.info(
            "Batch %s: atomically transitioned to PROCESSING for T24 submission.",
            locked.reference_number,
        )

    return locked


# ---------------------------------------------------------------------------
# Persist CSV filename to DB before upload (Layer 2 double-send guard)
# ---------------------------------------------------------------------------

def _create_t24_submission(batch, filename: str, remote_path: str, csv_content: str):
    from django.db import IntegrityError
    from .models import BatchT24Submission

    existing = BatchT24Submission.objects.filter(batch=batch).order_by('-created_at').first()
    if existing:
        csv_sha256 = hashlib.sha256(csv_content.encode('utf-8')).hexdigest()
        if existing.csv_filename != filename or existing.csv_sha256 != csv_sha256:
            raise T24SendError(
                f"Batch {batch.reference_number} has an existing submission with different CSV content. "
                "Manual review is required before retrying."
            )
        if existing.status == BatchT24Submission.Status.RESULTS_APPLIED:
            raise T24SendError(
                f"Batch {batch.reference_number} already has an applied T24 submission "
                f"({existing.csv_filename}). Duplicate upload is blocked."
            )
        if existing.status != BatchT24Submission.Status.UPLOADED:
            existing.status = BatchT24Submission.Status.CREATED
            existing.error_message = ''
            existing.completed_at = None
            existing.save(update_fields=['status', 'error_message', 'completed_at', 'updated_at'])
        return existing

    try:
        return BatchT24Submission.objects.create(
            batch=batch,
            csv_filename=filename,
            remote_path=remote_path,
            csv_sha256=hashlib.sha256(csv_content.encode('utf-8')).hexdigest(),
            csv_message=csv_content,        # stores the headerless CSV
            transaction_count=batch.transactions.filter(is_valid=True).count(),
        )
    except IntegrityError as exc:
        raise T24SendError(
            f"Batch {batch.reference_number} already has a T24 submission. Duplicate file upload is blocked."
        ) from exc


def _save_csv_filename(batch, filename: str) -> None:
    """
    Persist the generated filename before the SFTP upload attempt.

    Keeping the filename durable before the network call lets a retry inspect
    the same remote path instead of generating or submitting a second file.
    """
    from .models import Batch

    Batch.objects.filter(pk=batch.pk).update(
        t24_csv_filename=filename,
        t24_submitted_at=timezone.now(),
        updated_at=timezone.now(),
    )
    batch.t24_csv_filename = filename
    logger.info(
        "Batch %s: CSV filename recorded in DB → %s",
        batch.reference_number, filename,
    )


# ---------------------------------------------------------------------------
# Poll for T24 results via SFTP
# ---------------------------------------------------------------------------

def _candidate_result_filenames(csv_file_name: str) -> List[str]:
    """Return supported T24 result filename variants for a submitted CSV."""
    names = [csv_file_name]
    if csv_file_name.lower().endswith('.csv'):
        names.append(csv_file_name[:-4])
    else:
        names.append(f'{csv_file_name}.csv')

    candidates = []
    for name in dict.fromkeys(names):
        for prefix in ('Results_for__', 'Results_for_', 'RESULTS_FOR__', 'RESULTS_FOR_'):
            base = f'{prefix}{name}'
            # T24 normally publishes the completed response as a .txt file.
            # Prefer that artifact when both a bare/in-progress file and its
            # completed .txt counterpart are present.
            candidates.append(f'{base}.txt')
            candidates.append(f'{base}.TXT')
            candidates.append(base)
    return list(dict.fromkeys(candidates))


def fetch_result_file_sftp(batch, csv_file_name: str, ssh_client) -> Optional[Tuple[str, str]]:
    """
    Check BATCHPROCESSED/ once for Results_for__<csv_file_name>.
    The same results folder is used for every batch type.
    Returns (remote_path, file_contents), or None when not available yet.
    """
    remote_dir = _batch_results_directory(batch)

    logger.info(
        "Batch %s: checking for results in T24:%s candidates=%s",
        batch.reference_number, remote_dir, _candidate_result_filenames(csv_file_name),
    )

    sftp = ssh_client.open_sftp()
    try:
        for results_filename in _candidate_result_filenames(csv_file_name):
            remote_path = f"{remote_dir}/{results_filename}"
            try:
                stat = sftp.stat(remote_path)
                if stat.st_size and stat.st_size > 0:
                    with sftp.open(remote_path, 'r') as fp:
                        content = fp.read().decode('utf-8', errors='replace')
                    final_stat = sftp.stat(remote_path)
                    if (
                        final_stat.st_size != stat.st_size
                        or getattr(final_stat, 'st_mtime', None) != getattr(stat, 'st_mtime', None)
                    ):
                        logger.info(
                            "Batch %s: result file is still changing; waiting for the next poll.",
                            batch.reference_number,
                        )
                        continue
                    logger.info(
                        "Batch %s: results file found at %s (%d bytes).",
                        batch.reference_number, remote_path, len(content),
                    )
                    return remote_path, content
            except FileNotFoundError:
                continue
    finally:
        sftp.close()

    return None


def poll_for_results_sftp(
    batch,
    csv_file_name: str,
    ssh_client,
    *,
    include_metadata: bool = False,
):
    """
    Poll BATCHPROCESSED/ until Results_for__<csv_file_name> appears.
    Returns file contents as a string, or None on timeout.
    """
    interval = _env_int('T24_RESULT_POLL_INTERVAL', 5)
    timeout  = _env_int('T24_RESULT_POLL_TIMEOUT', 300)
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        result = fetch_result_file_sftp(batch, csv_file_name, ssh_client)
        if result:
            return result if include_metadata else result[1]
        time.sleep(interval)

    logger.error(
        "Batch %s: timed out waiting for T24 results after %ds. "
        "CSV file on T24 server: %s",
        batch.reference_number, timeout, csv_file_name,
    )
    return None


# ---------------------------------------------------------------------------
# Result parser
# ---------------------------------------------------------------------------

T24_FT_ID_RE = re.compile(r'^FT\d+', re.IGNORECASE)


def _is_successful_result(result: Dict) -> bool:
    """Return True only for a result payload that should be treated as successful."""
    if not isinstance(result, dict):
        return False

    if 'success' in result:
        return bool(result.get('success'))

    status = str(result.get('status', '')).strip().lower()
    return status == 'success'


def parse_result_line(line: str) -> Dict:
    line = line.strip()
    if not line:
        return {}

    first_token = line.split(',', 1)[0].strip()
    reference = first_token.split('/', 1)[0].strip()
    success = bool(T24_FT_ID_RE.match(reference)) and '//-1/' not in first_token and '/NO' not in first_token.upper()

    return {
        'raw':           line,
        'ft_id':         first_token if first_token else reference,
        'success':       success,
        'status':        'success' if success else 'failed',
        'error_message': '' if success else line,
    }


T24_RESULT_FIELD_MAP = {
    'TRANSACTION.TYPE:1:1': 'transaction_type',
    'DEBIT.ACCT.NO:1:1': 'debit_acct_no',
    'CURRENCY.MKT.DR:1:1': 'currency_mkt_dr',
    'DEBIT.CURRENCY:1:1': 'debit_currency',
    'DEBIT.AMOUNT:1:1': 'debit_amount',
    'DEBIT.VALUE.DATE:1:1': 'debit_value_date',
    'DEBIT.THEIR.REF:1:1': 'debit_their_ref',
    'CREDIT.THEIR.REF:1:1': 'credit_their_ref',
    'CREDIT.ACCT.NO:1:1': 'credit_acct_no',
    'CURRENCY.MKT.CR:1:1': 'currency_mkt_cr',
    'CREDIT.CURRENCY:1:1': 'credit_currency',
    'CREDIT.AMOUNT:1:1': 'credit_amount',
    'CREDIT.VALUE.DATE:1:1': 'credit_value_date',
    'PROCESSING.DATE:1:1': 'processing_date',
    'ORDERING.BANK:1:1': 'ordering_bank',
    'CHARGE.COM.DISPLAY:1:1': 'charge_com_display',
    'COMMISSION.CODE:1:1': 'commission_code',
    'CHARGE.CODE:1:1': 'charge_code',
    'PROFIT.CENTRE.DEPT:1:1': 'profit_centre_dept',
    'RETURN.TO.DEPT:1:1': 'return_to_dept',
    'FED.FUNDS:1:1': 'fed_funds',
    'POSITION.TYPE:1:1': 'position_type',
    'DR.FULL.NAME:1:1': 'dr_full_name',
    'DR.WORK.BAL:1:1': 'dr_work_bal',
    'CR.FULL.NAME:1:1': 'cr_full_name',
    'CR.WORK.BAL:1:1': 'cr_work_bal',
    'ACCT.TYPE:1:1': 'acct_type',
    'AMOUNT.DEBITED:1:1': 'amount_debited',
    'AMOUNT.CREDITED:1:1': 'amount_credited',
    'CREDIT.COMP.CODE:1:1': 'credit_comp_code',
    'DEBIT.COMP.CODE:1:1': 'debit_comp_code',
    'LOC.AMT.DEBITED:1:1': 'loc_amt_debited',
    'LOC.AMT.CREDITED:1:1': 'loc_amt_credited',
    'CUST.GROUP.LEVEL:1:1': 'cust_group_level',
    'CREDIT.CUSTOMER:1:1': 'credit_customer',
    'DR.ADVICE.REQD.Y.N:1:1': 'dr_advice_reqd_y_n',
    'CR.ADVICE.REQD.Y.N:1:1': 'cr_advice_reqd_y_n',
    'TOT.REC.COMM:1:1': 'tot_rec_comm',
    'TOT.REC.COMM.LCL:1:1': 'tot_rec_comm_lcl',
    'TOT.REC.CHG:1:1': 'tot_rec_chg',
    'TOT.REC.CHG.LCL:1:1': 'tot_rec_chg_lcl',
    'RATE.FIXING:1:1': 'rate_fixing',
    'TOT.REC.CHG.CRCCY:1:1': 'tot_rec_chg_crccy',
    'TOT.SND.CHG.CRCCY:1:1': 'tot_snd_chg_crccy',
    'AUTH.DATE:1:1': 'auth_date',
    'STMT.NOS:1:1': 'stmt_nos',
    'STMT.NOS:2:1': 'stmt_nos_2',
    'CURR.NO:1:1': 'curr_no',
    'INPUTTER:1:1': 'inputter',
    'DATE.TIME:1:1': 'date_time',
    'AUTHORISER:1:1': 'authoriser',
    'CO.CODE:1:1': 'co_code',
    'DEPT.CODE:1:1': 'dept_code',
}


T24_RESULT_FIELD_SPLIT_RE = re.compile(r',(?=[A-Z0-9.]+:\d+:\d+=)')


def parse_result_fields(line: str) -> Dict[str, str]:
    fields = {}
    repeated = {}
    if ',' not in line:
        return fields

    payload = line.strip().split(',', 1)[1]
    tokens = T24_RESULT_FIELD_SPLIT_RE.split(payload)
    for idx, token in enumerate(tokens):
        token = token.strip().rstrip(',')
        if not token or '=' not in token:
            continue

        key, value = token.split('=', 1)
        key = key.strip()
        value = value.strip()

        if not re.fullmatch(r'[A-Z0-9._-]+:\d+:\d+', key, re.IGNORECASE):
            continue

        if idx == len(tokens) - 1 and ',' in value:
            prefix, suffix = value.split(',', 1)
            if not re.search(r'=', suffix) and not re.match(r'^[A-Z0-9._-]+:\d+:\d+', suffix) and ' ' not in suffix and '.' not in suffix:
                value = prefix.strip()

        if key in fields:
            repeated.setdefault(key, [fields[key]]).append(value)
        fields[key] = value
    if repeated:
        fields['_repeated'] = repeated
    return fields


def parse_results_file(content: str) -> List[Dict]: 
    parsed = []
    for line_number, line in enumerate(content.splitlines(), start=1):
        result = parse_result_line(line)
        if not result:
            continue
        source_fields = parse_result_fields(line)
        result['line_number'] = line_number
        result['fields'] = source_fields
        result['columns'] = {
            model_field: source_fields.get(source_key, '')
            for source_key, model_field in T24_RESULT_FIELD_MAP.items()
        }
        result['extra_fields'] = {
            source_key: value
            for source_key, value in source_fields.items()
            if source_key not in T24_RESULT_FIELD_MAP
        }
        if not result['success'] and not result['error_message']:
            result['error_message'] = result['raw']
        parsed.append(result)
    return parsed


# ---------------------------------------------------------------------------
# Write results back to BatchTransaction rows
# ---------------------------------------------------------------------------
def insert_t24_result_records(batch, submission, results: List[Dict], result_file_name: str) -> int:
    """Persist every parsed T24 result row while keeping transaction completion gated to success.

    Failed T24 replies are still stored for auditability, but they are not allowed
    to complete transactions or mark a record as successful.

    T24 can return the same FT id on more than one failed line (for example
    'FT26272P00Z2//-1/NO'). The (batch, ft_id) unique constraint would reject
    the repeat, so every repeat after the first is stored as '<ft_id>#L<line>'.
    The untouched original line is always kept in raw_line.
    """
    from .models import BatchT24ResultRecord

    transactions = list(batch.transactions.filter(is_valid=True).order_by('row_number'))
    records = []
    seen_ft_ids = set()
    failed_count = 0
    renamed_ft_ids = []

    for idx, result in enumerate(results):
        success = _is_successful_result(result)
        status = str(result.get('status') or ('success' if success else 'failed')).strip().lower() or ('success' if success else 'failed')
        if not success:
            failed_count += 1

        line_number = result.get('line_number') or idx + 1
        ft_id = result.get('ft_id', '')
        if ft_id in seen_ft_ids:
            renamed_ft_ids.append(ft_id)
            ft_id = f'{ft_id}#L{line_number}'
        seen_ft_ids.add(ft_id)

        records.append(BatchT24ResultRecord(
            batch=batch,
            submission=submission,
            source_transaction=transactions[idx] if idx < len(transactions) else None,
            result_file_name=result_file_name,
            row_number=line_number,
            raw_line=result.get('raw', ''),
            ft_id=ft_id,
            status=status,
            success=success,
            error_message=result.get('error_message', ''),
            extra_fields=result.get('extra_fields', {}),
            **result.get('columns', {}),
        ))

    if renamed_ft_ids:
        logger.warning(
            "Batch %s: T24 returned %d repeated FT id(s); stored with a line suffix: %s",
            batch.reference_number, len(renamed_ft_ids), sorted(set(renamed_ft_ids)),
        )
    if failed_count:
        # One summary line instead of one INFO line per failed row.
        logger.info(
            "Batch %s: preserving %d failed T24 result row(s) in result-record insertion.",
            batch.reference_number, failed_count,
        )

    if records:
        BatchT24ResultRecord.objects.bulk_create(records)
    return len(records)


def apply_results_to_transactions(batch, results: List[Dict]) -> Tuple[int, int]:
    """
    Match results positionally to valid transactions ordered by row_number.
    Returns (success_count, failure_count).
    Unmatched transactions (count mismatch) are explicitly marked failed.
    """
    success_count = 0
    failure_count = 0

    with db_transaction.atomic():
        transactions = list(batch.transactions.filter(is_valid=True).order_by('row_number'))

        if len(results) != len(transactions):
            logger.error(
                "Batch %s: result count mismatch — sent %d transaction(s), "
                "received %d result line(s). Unmatched rows will be marked failed.",
                batch.reference_number, len(transactions), len(results),
            )

        for idx, txn in enumerate(transactions):
            if idx < len(results):
                result = results[idx]
                if _is_successful_result(result):
                    txn.external_reference = result['ft_id']
                    txn.status             = 'completed'
                    txn.processing_message = f"T24 FT ID: {result['ft_id']}"
                    success_count += 1
                else:
                    txn.status             = 'failed'
                    txn.processing_message = result.get('error_message', 'T24 processing failed')[:500]
                    failure_count          += 1
            else:
                txn.status             = 'failed'
                txn.processing_message = (
                    f"No result line returned by T24 for this transaction "
                    f"(T24 returned {len(results)} lines for {len(transactions)} sent). "
                    f"Manual verification required."
                )
                failure_count          += 1
                logger.error(
                    "Batch %s row %s: no T24 result line — marked failed.",
                    batch.reference_number, txn.row_number,
                )

            txn.processed_at = timezone.now()
            txn.save(update_fields=[
                'external_reference', 'status', 'processing_message', 'processed_at'
            ])

    logger.info(
        "Batch %s: results applied — %d succeeded, %d failed.",
        batch.reference_number, success_count, failure_count,
    )
    return success_count, failure_count


# ---------------------------------------------------------------------------
# Archive CSV after processing
# ---------------------------------------------------------------------------

def archive_csv(batch, remote_csv_path: str, csv_file_name: str, ssh_client) -> None:
    """Move processed CSV to the archive (non-fatal on error)."""
    archive_dir  = _env_required('T24_BATCHARCHIVE_DIR')
    archive_path = f"{archive_dir}/{csv_file_name}"

    sftp = ssh_client.open_sftp()
    try:
        try:
            sftp.stat(archive_dir)
        except FileNotFoundError:
            parts = archive_dir.lstrip('/').split('/')
            path  = ''
            for part in parts:
                path += '/' + part
                try:
                    sftp.stat(path)
                except FileNotFoundError:
                    sftp.mkdir(path)

        sftp.rename(remote_csv_path, archive_path)
        logger.info(
            "Batch %s: moved CSV to archive → %s",
            batch.reference_number, archive_path,
        )
    except Exception as exc:
        logger.warning(
            "Batch %s: could not move CSV to archive (%s). "
            "Manual cleanup needed. Source: %s  Destination: %s",
            batch.reference_number, exc, remote_csv_path, archive_path,
        )
    finally:
        sftp.close()


# ---------------------------------------------------------------------------
# Public exception
# ---------------------------------------------------------------------------

class T24SendError(Exception):
    """Raised when T24 submission fails; batch must NOT be marked APPROVED."""


# ---------------------------------------------------------------------------
# SFTP directory helper
# ---------------------------------------------------------------------------

def _ensure_remote_dir(sftp, remote_dir: str) -> None:
    """Create remote_dir (and parents) if it does not exist."""
    try:
        sftp.stat(remote_dir)
    except FileNotFoundError:
        parts = remote_dir.lstrip('/').split('/')
        path  = ''
        for part in parts:
            path += '/' + part
            try:
                sftp.stat(path)
            except FileNotFoundError:
                sftp.mkdir(path)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def send_batch_to_t24(batch, wait_for_results: bool = False) -> Tuple[int, int]:
    """
    Full T24 CSV submission pipeline.

    Sends a headerless 4-column CSV (source_account, credited_account,
    amount, reference) to T24's BATCHPROCESS directory via SFTP
    (or the mobile fee charges directory for mobile fee charge batches).
    No CSV formatting — the raw data CSV is what T24 receives.

    Returns (success_count, failure_count).

    By default returns immediately after upload (wait_for_results=False).
    Pass wait_for_results=True from a background/recovery job to also
    consume the results file T24 writes to BATCHPROCESSED/.

    Five-layer double-send protection:
        Layer 1 – Atomic DB transition      (_claim_batch_for_processing)
        Layer 2 – CSV filename persisted    (_save_csv_filename, before upload)
        Layer 3 – Unique filename per run   (csv_filename)
        Layer 4 – T24 rejects duplicates    (duplicate reference in CSV)
        Layer 5 – Archive moves CSV out     (archive_csv, after completion)
    """
    # Layer 1: atomically claim the batch
    batch = _claim_batch_for_processing(batch)

    success_count = 0
    failure_count = 0

    logger.info("Batch %s: starting T24 CSV submission pipeline.", batch.reference_number)

    try:
        ssh = _get_ssh_client()
    except Exception as exc:
        raise T24SendError(f"Cannot connect to T24 server: {exc}") from exc

    try:
        remote_dir  = _batch_upload_directory(batch)
        fname       = csv_filename(batch)
        _validate_unique_batch_name_for_t24(batch, fname)
        remote_path = f"{remote_dir}/{fname}"

        # Build the headerless 4-column CSV payload
        csv_content = build_csv_payload(batch)

        # Persist the exact content being sent (audit trail on Django side)
        submission = _create_t24_submission(batch, fname, remote_path, csv_content)
        _save_csv_filename(batch, fname)

        # Upload CSV to T24 via SFTP
        if submission.status != 'uploaded':
            try:
                csv_bytes = csv_content.encode('utf-8')

                sftp = ssh.open_sftp()
                try:
                    _ensure_remote_dir(sftp, remote_dir)

                    try:
                        existing_stat = sftp.stat(remote_path)
                    except FileNotFoundError:
                        existing_stat = None

                    if existing_stat is not None:
                        if submission.status == 'created':
                            submission.status = 'uploaded'
                            submission.uploaded_at = timezone.now()
                            submission.save(update_fields=['status', 'uploaded_at', 'updated_at'])
                            logger.warning(
                                "Batch %s: found existing CSV at the persisted retry path; "
                                "reusing it without uploading a duplicate: %s",
                                batch.reference_number, remote_path,
                            )
                        else:
                            raise T24SendError(
                                f"A file with the same name already exists on the T24 server. "
                                f"No new file was uploaded. Contact Operations to verify the "
                                f"existing file before retrying. File: {fname}"
                            )
                    else:
                        with sftp.open(remote_path, 'w') as remote_fp:
                            remote_fp.write(csv_bytes)

                        file_mode = _env_file_mode('T24_UPLOADED_FILE_MODE', '777')
                        try:
                            sftp.chmod(remote_path, file_mode)
                        except Exception as exc:
                            raise T24SendError(
                                f"CSV was uploaded but permissions could not be applied to {fname}. "
                                "Please ask Operations to check the T24 folder permissions."
                            ) from exc

                        submission.status      = 'uploaded'
                        submission.uploaded_at = timezone.now()
                        submission.save(update_fields=['status', 'uploaded_at', 'updated_at'])

                        logger.info(
                            "Batch %s: uploaded headerless CSV (%d bytes, %d rows, mode=%s) → T24:%s",
                            batch.reference_number,
                            len(csv_bytes),
                            csv_content.count('\n'),
                            oct(file_mode),
                            remote_path,
                        )
                finally:
                    sftp.close()

            except T24SendError:
                raise
            except Exception as exc:
                submission.status        = 'failed'
                submission.error_message = f"CSV upload failed: {exc}"
                submission.completed_at  = timezone.now()
                submission.save(update_fields=['status', 'error_message', 'completed_at', 'updated_at'])
                raise T24SendError(f"CSV upload failed: {exc}") from exc

        if not wait_for_results:
            success_count = submission.transaction_count
            logger.info(
                "Batch %s: CSV uploaded to T24; returning without waiting for results.",
                batch.reference_number,
            )
            return success_count, 0

        # Poll BATCHPROCESSED/ for the results file
        result_file = poll_for_results_sftp(
            batch,
            fname,
            ssh,
            include_metadata=True,
        )
        submission.last_checked_at = timezone.now()
        submission.save(update_fields=['last_checked_at', 'updated_at'])

        if result_file is None:
            timeout = _env_int('T24_RESULT_POLL_TIMEOUT', 300)
            submission.status        = 'manual_review'
            submission.error_message = (
                f"Timed out waiting for T24 results after {timeout}s. "
                f"CSV file on T24 server: {fname}"
            )
            submission.save(update_fields=['status', 'error_message', 'updated_at'])
            raise T24SendError(
                f"Timed out waiting for T24 results after {timeout}s. "
                f"CSV file on T24 server: {fname}"
            )

        result_path, results_content = result_file
        results_bytes = results_content.encode('utf-8')
        submission.results_filename    = result_path.rsplit('/', 1)[-1]
        submission.results_file_data   = results_bytes
        submission.results_sha256      = hashlib.sha256(results_bytes).hexdigest()
        submission.results_content     = results_content
        submission.results_received_at  = timezone.now()
        submission.save(update_fields=[
            'results_filename', 'results_file_data', 'results_sha256',
            'results_content', 'results_received_at', 'updated_at',
        ])

        results = parse_results_file(results_content)
        if not results:
            raise T24SendError("T24 results file was empty or could not be parsed.")

        success_count, failure_count = apply_results_to_transactions(batch, results)
        submission.status       = 'results_applied' if failure_count == 0 else 'failed'
        submission.completed_at = timezone.now()
        if failure_count:
            submission.error_message = f"{failure_count} T24 transaction(s) failed."
        submission.save(update_fields=['status', 'completed_at', 'error_message', 'updated_at'])

        # Layer 5: move CSV out of the upload folder (BATCHPROCESS or the
        # mobile fee charges folder) → BATCHARCHIVE
        archive_csv(batch, remote_path, fname, ssh)

    finally:
        try:
            ssh.close()
        except Exception:
            pass

    logger.info(
        "Batch %s: T24 pipeline complete — %d succeeded, %d failed.",
        batch.reference_number, success_count, failure_count,
    )
    return success_count, failure_count


# ---------------------------------------------------------------------------
# Connectivity check (read-only, no data changes)
# ---------------------------------------------------------------------------

def check_t24_reachable(list_files: bool = False) -> Dict:
    """
    Check whether T24 is reachable over SFTP.

    Read-only — opens SSH, opens SFTP, optionally lists BATCHPROCESSED/,
    then closes both. Makes no changes to any batch, submission, or
    remote file. Safe to call from a health-check endpoint, monitoring
    job, or the t24check management command.

    Returns a dict:
        {'reachable': True, 'ssh_connect_seconds': 0.42, ...}
        {'reachable': False, 'stage': 'ssh'|'sftp', 'error': '...'}
    """
    start = time.monotonic()
    try:
        ssh = _get_ssh_client()
    except Exception as exc:
        logger.error("T24 reachability check failed at SSH stage: %s", exc)
        return {'reachable': False, 'stage': 'ssh', 'error': str(exc)}

    elapsed = round(time.monotonic() - start, 2)

    try:
        sftp = ssh.open_sftp()
    except Exception as exc:
        logger.error("T24 reachability check failed at SFTP stage: %s", exc)
        ssh.close()
        return {'reachable': False, 'stage': 'sftp', 'error': str(exc), 'ssh_connect_seconds': elapsed}

    result: Dict = {'reachable': True, 'ssh_connect_seconds': elapsed}
    logger.info("T24 reachability check: connected in %.2fs", elapsed)

    if list_files:
        try:
            remote_dir = _env_required('T24_BATCHPROCESSED_DIR')
            files = sftp.listdir(remote_dir)
            result['batchprocessed_dir'] = remote_dir
            result['file_count'] = len(files)
            result['sample_files'] = files[:10]
        except Exception as exc:
            logger.warning("T24 reachability check: could not list BATCHPROCESSED: %s", exc)
            result['list_error'] = str(exc)

    sftp.close()
    ssh.close()
    return result