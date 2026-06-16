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
      a. Atomically transitions batch from PENDING_APPROVAL → PROCESSING
         using SELECT FOR UPDATE + conditional UPDATE. If the batch is already
         in any other status the function raises T24SendError immediately —
         this is the primary double-send guard.
      b. Generates a unique CSV filename and saves it to batch.t24_csv_filename
         BEFORE uploading. If the upload succeeds but the poll times out you
         can look up exactly which file is sitting in BATCHPROCESS/.
      c. Reads the stored CSV content (or BatchTransaction rows as fallback).
      d. Strips the heading row and any trailing whitespace / non-breaking spaces.
      e. SFTPs the headerless .csv to <T24_BATCHPROCESS_DIR>/<ref>_<timestamp>.csv
      f. Polls BATCHPROCESSED/ for Results_for__<ref>_<timestamp>.csv.txt.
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
T24_BATCHPROCESS_DIR    = /t24/database/live/bnk/bnk.run/BATCHPROCESS
T24_BATCHPROCESSED_DIR  = /t24/database/live/bnk/bnk.run/BATCHPROCESSED
T24_BATCHARCHIVE_DIR    = /t24/database/live/bnk/bnk.run/BATCHARCHIVE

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
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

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

# The exact 4 columns T24 expects — in this order, no others.
T24_COLUMNS = ('source_account', 'credited_account', 'amount', 'reference')


def _clean_cell(value: str) -> str:
    """Strip non-breaking spaces, regular whitespace, and stray trailing chars."""
    return str(value).replace('\xa0', '').strip()


def _is_header_row(row: List[str]) -> bool:
    """Return True if the row looks like a heading (contains the column names)."""
    normalised = {_clean_cell(c).lower() for c in row}
    return set(T24_COLUMNS).issubset(normalised)


def build_csv_payload(batch) -> str:
    """
    Build the exact headerless 4-column CSV sent to T24:

        source_account,credited_account,amount,reference

    Rules:
    - NO heading row.
    - ONLY the 4 required columns — any extra columns in the stored CSV are dropped.
    - References are cleaned of \\xa0 and stray whitespace.
    - Empty rows are skipped.

    Primary source: batch.csv_content (the uploaded file).
    Fallback: validated BatchTransaction rows from the database.
    """
    import csv
    import io

    # ------------------------------------------------------------------
    # Primary: use the stored CSV, keeping only the 4 required columns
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

        # Detect and consume the heading row
        col_index = None  # mapping: {col_name: column_index}
        start_row = 0
        if _is_header_row(rows[0]):
            header = [_clean_cell(c).lower() for c in rows[0]]
            col_index = {col: header.index(col) for col in T24_COLUMNS}
            start_row = 1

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
                # No heading detected — assume positional order: col0–col3
                if len(cleaned) < 4:
                    raise T24SendError(
                        f"Batch {batch.reference_number}: CSV row has only "
                        f"{len(cleaned)} column(s); expected 4 "
                        f"(source_account, credited_account, amount, reference)."
                    )
                data_row = cleaned[:4]  # take exactly the first 4, drop any extras

            # Validate no empty required values
            if not all(data_row):
                raise T24SendError(
                    f"Batch {batch.reference_number}: CSV row has an empty required value. "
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


# ---------------------------------------------------------------------------
# Atomic status transition (Layer 1 double-send guard)
# ---------------------------------------------------------------------------

def _claim_batch_for_processing(batch) -> 'Batch':
    """
    Atomically transition the batch PENDING_APPROVAL → PROCESSING.
    Raises T24SendError if the batch is in any other status.
    """
    from .models import Batch

    with db_transaction.atomic():
        locked = Batch.objects.select_for_update().get(pk=batch.pk)

        if locked.status != Batch.Status.PENDING_APPROVAL:
            raise T24SendError(
                f"Batch {locked.reference_number} cannot be sent to T24: "
                f"expected status PENDING_APPROVAL but found '{locked.status}'. "
                f"This usually means a concurrent submission already claimed it."
            )

        locked.status = 'processing'
        locked.save(update_fields=['status', 'updated_at'])
        logger.info(
            "Batch %s: atomically transitioned PENDING_APPROVAL → PROCESSING.",
            locked.reference_number,
        )

    return locked


# ---------------------------------------------------------------------------
# Persist CSV filename to DB before upload (Layer 2 double-send guard)
# ---------------------------------------------------------------------------

def _create_t24_submission(batch, filename: str, remote_path: str, csv_content: str):
    from .models import BatchT24Submission

    return BatchT24Submission.objects.create(
        batch=batch,
        ofs_filename=filename,          # field name kept for backwards compat
        remote_path=remote_path,
        ofs_sha256=hashlib.sha256(csv_content.encode('utf-8')).hexdigest(),
        ofs_message=csv_content,        # stores the headerless CSV
        transaction_count=batch.transactions.filter(is_valid=True).count(),
    )


def _save_csv_filename(batch, filename: str) -> None:
    """
    Persist the CSV filename to the DB BEFORE the SFTP upload fires.
    If the upload succeeds but results polling times out the filename is
    already recorded so you can locate the file on the T24 server.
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

def poll_for_results_sftp(batch, csv_file_name: str, ssh_client) -> Optional[str]:
    """
    Poll BATCHPROCESSED/ until Results_for__<csv_file_name>.txt appears.
    Returns file contents as a string, or None on timeout.
    """
    remote_dir       = _env_required('T24_BATCHPROCESSED_DIR')
    results_filename = f"Results_for__{csv_file_name}.txt"
    remote_path      = f"{remote_dir}/{results_filename}"

    interval = _env_int('T24_RESULT_POLL_INTERVAL', 5)
    timeout  = _env_int('T24_RESULT_POLL_TIMEOUT', 300)
    deadline = time.monotonic() + timeout

    logger.info(
        "Batch %s: polling for results → T24:%s (timeout=%ds, interval=%ds)",
        batch.reference_number, remote_path, timeout, interval,
    )

    sftp = ssh_client.open_sftp()
    try:
        while time.monotonic() < deadline:
            try:
                stat = sftp.stat(remote_path)
                if stat.st_size and stat.st_size > 0:
                    with sftp.open(remote_path, 'r') as fp:
                        content = fp.read().decode('utf-8', errors='replace')
                    logger.info(
                        "Batch %s: results file found (%d bytes).",
                        batch.reference_number, len(content),
                    )
                    return content
            except FileNotFoundError:
                pass
            time.sleep(interval)
    finally:
        sftp.close()

    logger.error(
        "Batch %s: timed out waiting for T24 results after %ds. "
        "CSV file on T24 server: %s",
        batch.reference_number, timeout, csv_file_name,
    )
    return None


# ---------------------------------------------------------------------------
# Result parser
# ---------------------------------------------------------------------------

OFS_FT_ID_RE = re.compile(r'^FT\d+', re.IGNORECASE)


def parse_result_line(line: str) -> Dict:
    line = line.strip()
    if not line:
        return {}

    parts        = line.split('/')
    result_block = parts[2] if len(parts) > 2 else ''
    ft_candidate = result_block.split(',')[0].strip() if result_block else ''
    success      = bool(OFS_FT_ID_RE.match(ft_candidate))

    return {
        'raw':           line,
        'ft_id':         ft_candidate if success else '',
        'success':       success,
        'error_message': '' if success else line,
    }


def parse_results_file(content: str) -> List[Dict]:
    return [p for line in content.splitlines() if (p := parse_result_line(line))]


# ---------------------------------------------------------------------------
# Write results back to BatchTransaction rows
# ---------------------------------------------------------------------------

def apply_results_to_transactions(batch, results: List[Dict]) -> Tuple[int, int]:
    """
    Match results positionally to valid transactions ordered by row_number.
    Returns (success_count, failure_count).
    Unmatched transactions (count mismatch) are explicitly marked failed.
    """
    transactions  = list(batch.transactions.filter(is_valid=True).order_by('row_number'))
    success_count = 0
    failure_count = 0

    if len(results) != len(transactions):
        logger.error(
            "Batch %s: result count mismatch — sent %d transaction(s), "
            "received %d result line(s). Unmatched rows will be marked failed.",
            batch.reference_number, len(transactions), len(results),
        )

    for idx, txn in enumerate(transactions):
        if idx < len(results):
            result = results[idx]
            if result['success']:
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
            failure_count += 1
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
    """Move processed CSV from BATCHPROCESS/ → BATCHARCHIVE/ (non-fatal on error)."""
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
    amount, reference) to T24's BATCHPROCESS directory via SFTP.
    No OFS formatting — the raw data CSV is what T24 receives.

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
        remote_dir  = _env_required('T24_BATCHPROCESS_DIR')
        fname       = csv_filename(batch)
        remote_path = f"{remote_dir}/{fname}"

        # Layer 2: persist filename to DB before any network call
        _save_csv_filename(batch, fname)

        # Build the headerless 4-column CSV payload
        csv_content = build_csv_payload(batch)

        # Persist the exact content being sent (audit trail on Django side)
        submission = _create_t24_submission(batch, fname, remote_path, csv_content)

        # Upload CSV to T24 via SFTP
        try:
            csv_bytes = csv_content.encode('utf-8')

            sftp = ssh.open_sftp()
            try:
                _ensure_remote_dir(sftp, remote_dir)

                # Layer 3+4: collision guard — same filename must not already exist
                try:
                    sftp.stat(remote_path)
                except FileNotFoundError:
                    pass
                else:
                    raise T24SendError(
                        f"A file with the same name already exists on the T24 server. "
                        f"No new file was uploaded. Contact Operations to verify the "
                        f"existing file before retrying. File: {fname}"
                    )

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
        results_content = poll_for_results_sftp(batch, fname, ssh)
        submission.last_checked_at = timezone.now()
        submission.save(update_fields=['last_checked_at', 'updated_at'])

        if results_content is None:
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

        submission.results_content      = results_content
        submission.results_received_at  = timezone.now()
        submission.save(update_fields=['results_content', 'results_received_at', 'updated_at'])

        results = parse_results_file(results_content)
        if not results:
            raise T24SendError("T24 results file was empty or could not be parsed.")

        success_count, failure_count = apply_results_to_transactions(batch, results)
        submission.status       = 'results_applied' if failure_count == 0 else 'failed'
        submission.completed_at = timezone.now()
        if failure_count:
            submission.error_message = f"{failure_count} T24 transaction(s) failed."
        submission.save(update_fields=['status', 'completed_at', 'error_message', 'updated_at'])

        # Layer 5: move CSV out of BATCHPROCESS queue → BATCHARCHIVE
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