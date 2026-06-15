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
      b. Generates a unique OFS filename and saves it to batch.t24_ofs_filename
         BEFORE uploading. If the upload succeeds but the poll times out you
         can look up exactly which file is sitting in BATCHPROCESS/.
      c. Reads BatchTransaction rows from the database.
      d. Converts each row into a T24 OFS message line.
      e. SFTPs the .OFS file to <T24_BATCHPROCESS_DIR>/<ref>_<timestamp>.OFS
         (the raw CSV never leaves Django).
      f. Polls BATCHPROCESSED/ for Results_for__<ref>_<timestamp>.OFS.txt.
      g. Parses OFS results, writes FT IDs to BatchTransaction.external_reference.
      h. Moves the .OFS file from BATCHPROCESS/ → BATCHARCHIVE/ (clean queue).
3.  All succeeded  → batch status = APPROVED  (set by update_approval_status caller)
    Any failed     → batch status = REJECTED   (set by update_approval_status caller)

OFS message format (one line per transaction)
---------------------------------------------
FUNDS.TRANSFER,<VERSION>/I/PROCESS,,<ref>,TRANSACTION.TYPE::=AC,
    DEBIT.ACCT.NO::=<source>,CREDIT.ACCT.NO::=<beneficiary>,
    DEBIT.CURRENCY::=<currency>,DEBIT.AMOUNT::=<amount>,
    DEBIT.THEIR.REF::=<ref>,CREDIT.THEIR.REF::=<ref>

Double-processing protection (5 layers)
----------------------------------------
Layer 1 – Atomic DB transition: SELECT FOR UPDATE flips batch to PROCESSING
          before any network call. Concurrent requests see PROCESSING and are
          rejected immediately — no race condition possible.
Layer 2 – OFS filename persisted to DB before upload: if the process crashes
          after upload but before results arrive, the filename is recoverable.
Layer 3 – Unique filename: <ref>_<timestamp>.OFS — different every run.
Layer 4 – T24 transaction ID uniqueness: T24 rejects duplicate references.
Layer 5 – Archive after completion: OFS file moved out of queue into BATCHARCHIVE/.

Folder state after completion
------------------------------
BATCHPROCESS/    → empty (OFS file moved out)
BATCHPROCESSED/  → Results_for__<ref>_<timestamp>.OFS.txt  (T24 results — audit trail)
BATCHARCHIVE/    → <ref>_<timestamp>.OFS                   (original OFS — audit trail)

Required model fields on Batch (add via migration)
---------------------------------------------------
t24_ofs_filename  = models.CharField(max_length=255, blank=True, default='')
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

# OFS version name used in every message line
T24_OFS_VERSION     = VFM.MASS.UPLOAD     # must match the VERSION record in T24

# Currency (debit side)
T24_DEBIT_CURRENCY  = MWK

# Polling
T24_RESULT_POLL_INTERVAL = 5    # seconds between SFTP checks
T24_RESULT_POLL_TIMEOUT  = 300  # give up after this many seconds

# SSH algorithm compatibility
# T24_SSH_DISABLED_PUBKEY_ALGOS: disable newer rsa-sha2-* variants so paramiko
#   falls back to plain ssh-rsa (the only pubkey algo legacy T24 servers support).
# T24_SSH_DISABLED_KEX_ALGOS: disable modern kex algorithms so paramiko falls back
#   to diffie-hellman-group14-sha1 / group1-sha1 (the only kex legacy T24 supports).
# Leave either blank if your T24 server has been upgraded to support modern algos.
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
    """Read an optional value from the environment. Returns default if not set."""
    return os.environ.get(key, default).strip()


def _env_required(key: str) -> str:
    """Read a required value from the environment. Raises if not set or empty."""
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


# ---------------------------------------------------------------------------
# SSH / SFTP connection
# ---------------------------------------------------------------------------

def _get_ssh_client():
    """
    Return an open paramiko SSHClient connected to the T24 server.
    Caller is responsible for closing it.

    Supports both password and private-key authentication:
      - If T24_SSH_KEY_PATH is set, key auth is used.
      - Otherwise T24_SSH_PASSWORD is used.

    Algorithm compatibility
    -----------------------
    Legacy T24 servers only support old SSH algorithms:
      - Host key: ssh-rsa, ssh-dss
      - KEX:      diffie-hellman-group14-sha1, diffie-hellman-group1-sha1

    Newer paramiko prefers modern variants that legacy T24 servers don't
    support, causing "Incompatible ssh peer (no acceptable host key)" errors.

    Two .env keys control which algorithms paramiko disables so it falls
    back to what the T24 server actually supports:
      T24_SSH_DISABLED_PUBKEY_ALGOS  — defaults to rsa-sha2-256,rsa-sha2-512
      T24_SSH_DISABLED_KEX_ALGOS     — defaults to all modern kex variants
    Set either to blank if your T24 server supports modern algorithms.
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

    # Build the disabled_algorithms dict from .env.
    # Disabling modern pubkey and kex variants forces paramiko to fall back to
    # the legacy algorithms (ssh-rsa / diffie-hellman-group14-sha1) that this
    # T24 server actually supports.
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
# OFS message builder
# ---------------------------------------------------------------------------

def _clean_reference(ref: str) -> str:
    """Strip trailing \\xa0 (non-breaking spaces) and whitespace from a reference."""
    return (ref or '').replace('\xa0', '').strip()


def build_ofs_message(batch) -> str:
    """
    Convert BatchTransaction rows into a T24 OFS message file (one line per transaction).

    Each line format:
        FUNDS.TRANSFER,<VERSION>/I/PROCESS,,<ref>,TRANSACTION.TYPE::=AC,
        DEBIT.ACCT.NO::=<source>,CREDIT.ACCT.NO::=<beneficiary>,
        DEBIT.CURRENCY::=<currency>,DEBIT.AMOUNT::=<amount>,
        DEBIT.THEIR.REF::=<ref>,CREDIT.THEIR.REF::=<ref>

    Rules:
    - Only valid (is_valid=True) transactions are included
    - Rows ordered by row_number so positional result matching works
    - References are stripped of \\xa0 and whitespace
    - The reference column is used as the T24 transaction ID — it must be unique
    """
    version  = _env('T24_OFS_VERSION', 'VFM.MASS.UPLOAD')
    currency = _env('T24_DEBIT_CURRENCY', 'MWK')

    lines = []
    for txn in batch.transactions.filter(is_valid=True).order_by('row_number'):
        ref = _clean_reference(txn.reference)

        if not ref:
            raise T24SendError(
                f"Transaction row {txn.row_number} has an empty reference — "
                f"cannot build OFS message."
            )

        line = (
            f"FUNDS.TRANSFER,{version}/I/PROCESS,,{ref},"
            f"TRANSACTION.TYPE::=AC,"
            f"DEBIT.ACCT.NO::={txn.source_account},"
            f"CREDIT.ACCT.NO::={txn.beneficiary_account},"
            f"DEBIT.CURRENCY::={currency},"
            f"DEBIT.AMOUNT::={txn.amount},"
            f"DEBIT.THEIR.REF::={ref},"
            f"CREDIT.THEIR.REF::={ref}"
        )
        lines.append(line)

    if not lines:
        raise T24SendError(
            f"Batch {batch.reference_number} has no valid transactions to send."
        )

    logger.info(
        "Batch %s: built OFS message with %d transaction(s).",
        batch.reference_number, len(lines),
    )
    return '\n'.join(lines) + '\n'


def ofs_filename(batch) -> str:
    """
    Unique filename for the OFS file sent to T24.
    Format:  <batch_ref>_<timestamp>.OFS
    e.g.     Loans_20260601_1_20260612143022.OFS

    The timestamp ensures no two submissions ever share a filename,
    which is one of the five layers protecting against double-processing.
    """
    ts = datetime.now().strftime('%Y%m%d%H%M%S')
    return f"{batch.reference_number}_{ts}.OFS"


# ---------------------------------------------------------------------------
# FIX 1 — Atomic status transition
# ---------------------------------------------------------------------------

def _claim_batch_for_processing(batch) -> 'Batch':
    """
    Atomically transition the batch from PENDING_APPROVAL → PROCESSING using
    SELECT FOR UPDATE so that concurrent requests cannot both pass the guard.

    Returns the refreshed batch instance (now in PROCESSING status).
    Raises T24SendError if the batch is not in PENDING_APPROVAL — this covers:
      - Double-click / duplicate webhook submissions (batch already PROCESSING)
      - Batches that were never approved (DRAFT, PENDING_APPROVAL but wrong path)
      - Batches already finished (APPROVED, REJECTED, PROCESSED, CANCELLED)

    IMPORTANT: this function must be called OUTSIDE any long-running DB
    transaction because the SELECT FOR UPDATE lock is held until the transaction
    commits. The lock is released as soon as this function returns.
    """
    from .models import Batch  # local import to avoid circular

    with db_transaction.atomic():
        locked = Batch.objects.select_for_update().get(pk=batch.pk)

        if locked.status != Batch.Status.PENDING_APPROVAL:
            raise T24SendError(
                f"Batch {locked.reference_number} cannot be sent to T24: "
                f"expected status PENDING_APPROVAL but found '{locked.status}'. "
                f"This usually means a concurrent submission already claimed it."
            )

        locked.status = 'processing'   # intermediate status — not in Status choices
        locked.save(update_fields=['status', 'updated_at'])
        logger.info(
            "Batch %s: atomically transitioned PENDING_APPROVAL → PROCESSING.",
            locked.reference_number,
        )

    return locked


# ---------------------------------------------------------------------------
# FIX 2 — Persist OFS filename to DB before upload
# ---------------------------------------------------------------------------

def _create_t24_submission(batch, filename: str, remote_path: str, ofs_content: str):
    from .models import BatchT24Submission

    return BatchT24Submission.objects.create(
        batch=batch,
        ofs_filename=filename,
        remote_path=remote_path,
        ofs_sha256=hashlib.sha256(ofs_content.encode('utf-8')).hexdigest(),
        ofs_message=ofs_content,
        transaction_count=batch.transactions.filter(is_valid=True).count(),
    )


def _save_ofs_filename(batch, filename: str) -> None:
    """
    Write the OFS filename to batch.t24_ofs_filename and stamp t24_submitted_at
    BEFORE the SFTP upload fires.

    If the upload succeeds but results polling times out, the filename is
    already in the database so you can find and manually verify or clean up
    the file in BATCHPROCESS/ on the T24 server.

    Requires two fields on the Batch model (add via migration):
        t24_ofs_filename  = models.CharField(max_length=255, blank=True, default='')
        t24_submitted_at  = models.DateTimeField(null=True, blank=True)
    """
    from .models import Batch  # local import to avoid circular

    Batch.objects.filter(pk=batch.pk).update(
        t24_ofs_filename=filename,
        t24_submitted_at=timezone.now(),
        updated_at=timezone.now(),
    )
    batch.t24_ofs_filename = filename
    logger.info(
        "Batch %s: OFS filename recorded in DB → %s",
        batch.reference_number, filename,
    )


# ---------------------------------------------------------------------------
# Upload OFS file via SFTP
# ---------------------------------------------------------------------------

def upload_ofs_to_t24(batch, ssh_client) -> Tuple[str, str]:
    """
    Build the OFS message in memory and SFTP it to T24's BATCHPROCESS directory.

    Returns:
        (remote_ofs_path, ofs_filename_only)
        e.g. ('/t24/.../BATCHPROCESS/Loans_20260601_1_20260612143022.OFS',
               'Loans_20260601_1_20260612143022.OFS')

    The raw CSV file stays on the Django server — it is never transferred.
    The OFS filename is saved to the DB by send_batch_to_t24() before this
    function is called so it is always recoverable on timeout.
    """
    remote_dir  = _env_required('T24_BATCHPROCESS_DIR')
    remote_file = ofs_filename(batch)
    remote_path = f"{remote_dir}/{remote_file}"

    ofs_content = build_ofs_message(batch)
    ofs_bytes   = ofs_content.encode('utf-8')

    sftp = ssh_client.open_sftp()
    try:
        # Ensure the remote directory exists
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

        with sftp.open(remote_path, 'w') as remote_fp:
            remote_fp.write(ofs_bytes)

        logger.info(
            "Batch %s: uploaded OFS file (%d bytes) → T24:%s",
            batch.reference_number, len(ofs_bytes), remote_path,
        )
    finally:
        sftp.close()

    return remote_path, remote_file


# ---------------------------------------------------------------------------
# Poll for results via SFTP
# ---------------------------------------------------------------------------

def poll_for_results_sftp(batch, ofs_file_name: str, ssh_client) -> Optional[str]:
    """
    Poll BATCHPROCESSED/ over SFTP until Results_for__<ofs_filename>.txt appears.
    Returns file contents as a string, or None on timeout.

    T24 writes:  Results_for__<original_filename>.txt  (double underscore).
    e.g.         Results_for__Loans_20260601_1_20260612143022.OFS.txt
    """
    remote_dir       = _env_required('T24_BATCHPROCESSED_DIR')
    results_filename = f"Results_for__{ofs_file_name}.txt"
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
                pass  # not there yet — keep waiting
            time.sleep(interval)
    finally:
        sftp.close()

    logger.error(
        "Batch %s: timed out waiting for T24 results after %ds. "
        "OFS file on T24 server: %s",
        batch.reference_number, timeout, ofs_file_name,
    )
    return None


# ---------------------------------------------------------------------------
# OFS result parser
# ---------------------------------------------------------------------------
# T24 writes one result line per transaction in the same order as the input.
#
# Success line:
#   FUNDS.TRANSFER,VFM.MASS.UPLOAD/I/PROCESS/FT2601234567/1,...
#   → field 3 (slash-delimited) starts with FT followed by digits
#
# Failure line:
#   FUNDS.TRANSFER,VFM.MASS.UPLOAD/I/PROCESS/null/...  or an error message
#   → field 3 does NOT start with FT

OFS_FT_ID_RE = re.compile(r'^FT\d+', re.IGNORECASE)


def parse_ofs_line(line: str) -> Dict:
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
    return [p for line in content.splitlines() if (p := parse_ofs_line(line))]


# ---------------------------------------------------------------------------
# Write OFS results back to BatchTransaction rows
# ---------------------------------------------------------------------------

def apply_ofs_results_to_transactions(batch, ofs_results: List[Dict]) -> Tuple[int, int]:
    """
    Match OFS results (positionally) to valid transactions ordered by row_number.
    Updates external_reference, status, processing_message, processed_at.
    Returns (success_count, failure_count).

    FIX 3 — Result count mismatch detection:
    If T24 returns fewer result lines than transactions sent, the unmatched
    transactions are explicitly marked as failed with a clear error message
    rather than being silently left in 'pending' status.
    """
    transactions  = list(batch.transactions.filter(is_valid=True).order_by('row_number'))
    success_count = 0
    failure_count = 0

    # FIX 3: detect and handle result count mismatch
    if len(ofs_results) != len(transactions):
        logger.error(
            "Batch %s: result count mismatch — sent %d transaction(s), "
            "received %d result line(s). Unmatched rows will be marked failed.",
            batch.reference_number, len(transactions), len(ofs_results),
        )

    for idx, txn in enumerate(transactions):
        if idx < len(ofs_results):
            result = ofs_results[idx]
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
            # FIX 3: no result line returned for this transaction
            txn.status             = 'failed'
            txn.processing_message = (
                f"No result line returned by T24 for this transaction "
                f"(T24 returned {len(ofs_results)} lines for {len(transactions)} sent). "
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
# Move processed OFS file from queue → archive
# ---------------------------------------------------------------------------

def archive_ofs_to_archive(batch, remote_ofs_path: str, ofs_file_name: str, ssh_client) -> None:
    """
    Move the .OFS file from BATCHPROCESS/ → BATCHARCHIVE/ once processing is done.

    The archive directory is read from T24_BATCHARCHIVE_DIR in .env.
    Uses SFTP rename (atomic move on same filesystem).

    Non-fatal if the move fails — logs a warning for manual cleanup
    so the batch is never blocked from reaching its final status.

    After this call:
        BATCHPROCESS/   → empty
        BATCHARCHIVE/   → <ref>_<timestamp>.OFS          (original OFS — audit trail)
        BATCHPROCESSED/ → Results_for__<filename>.OFS.txt (T24 results — audit trail)
    """
    archive_dir  = _env_required('T24_BATCHARCHIVE_DIR')
    archive_path = f"{archive_dir}/{ofs_file_name}"

    sftp = ssh_client.open_sftp()
    try:
        # Ensure archive directory exists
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

        sftp.rename(remote_ofs_path, archive_path)
        logger.info(
            "Batch %s: moved OFS file to archive → %s",
            batch.reference_number, archive_path,
        )
    except Exception as exc:
        # Non-fatal — log and continue; final status is not blocked
        logger.warning(
            "Batch %s: could not move OFS file to archive (%s). "
            "Manual cleanup needed. Source: %s  Destination: %s",
            batch.reference_number, exc, remote_ofs_path, archive_path,
        )
    finally:
        sftp.close()


# ---------------------------------------------------------------------------
# Public exception
# ---------------------------------------------------------------------------

class T24SendError(Exception):
    """Raised when T24 submission fails; batch must NOT be marked APPROVED."""


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def send_batch_to_t24(batch, wait_for_results: bool = False) -> Tuple[int, int]:
    """
    Full T24 OFS submission pipeline.

    Call this from update_approval_status() once all approval groups are
    complete. This function owns the status transition:

        PENDING_APPROVAL → PROCESSING  (atomic DB claim — Layer 1 double-send guard)
        PROCESSING → stays PROCESSING  (caller sets final status: APPROVED / REJECTED)

    Returns (success_count, failure_count). By default this returns immediately
    after the OFS file is uploaded so the approval request does not sit loading
    while waiting for T24's processed results file. Use wait_for_results=True
    from a background/recovery job when results should be consumed.
    Raises T24SendError on any unrecoverable failure — caller must set
    batch status to REJECTED in that case.

    Five-layer double-send protection:
        Layer 1 – Atomic DB transition (this function, _claim_batch_for_processing)
        Layer 2 – OFS filename persisted to DB before upload (_save_ofs_filename)
        Layer 3 – Unique filename per run (ofs_filename)
        Layer 4 – T24 rejects duplicate transaction references
        Layer 5 – Archive moves OFS out of BATCHPROCESS queue after completion
    """
    # FIX 1: atomically claim the batch — concurrent callers get T24SendError here
    batch = _claim_batch_for_processing(batch)

    # FIX 5: initialise counts so the finally-block logger never hits UnboundLocalError
    success_count = 0
    failure_count = 0

    logger.info("Batch %s: starting T24 OFS pipeline.", batch.reference_number)

    try:
        ssh = _get_ssh_client()
    except Exception as exc:
        raise T24SendError(f"Cannot connect to T24 server: {exc}") from exc

    try:
        # FIX 2: generate filename and persist it to the DB BEFORE the upload.
        # If the upload succeeds but results polling times out, the filename is
        # in the DB so you can find the file in BATCHPROCESS/ on the T24 server.
        remote_dir  = _env_required('T24_BATCHPROCESS_DIR')
        fname       = ofs_filename(batch)
        remote_path = f"{remote_dir}/{fname}"
        _save_ofs_filename(batch, fname)

        # 1. Build and persist the exact OFS message before upload. This gives
        # Django-side proof of what was submitted even if the T24 archive is
        # unavailable later.
        ofs_content = build_ofs_message(batch)
        submission = _create_t24_submission(batch, fname, remote_path, ofs_content)

        # 2. Upload .OFS file to T24
        #    (the raw CSV stays on Django — it is never transferred)
        try:
            ofs_bytes   = ofs_content.encode('utf-8')

            sftp = ssh.open_sftp()
            try:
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

                try:
                    sftp.stat(remote_path)
                except FileNotFoundError:
                    pass
                else:
                    raise T24SendError(
                        "A file with the same name already exists on the T24 server. "
                        "No new file was uploaded. Please contact Operations to verify "
                        f"the existing file before retrying. File: {fname}"
                    )

                with sftp.open(remote_path, 'w') as remote_fp:
                    remote_fp.write(ofs_bytes)

                submission.status = 'uploaded'
                submission.uploaded_at = timezone.now()
                submission.save(update_fields=['status', 'uploaded_at', 'updated_at'])
                logger.info(
                    "Batch %s: uploaded OFS file (%d bytes) → T24:%s",
                    batch.reference_number, len(ofs_bytes), remote_path,
                )
            finally:
                sftp.close()

        except T24SendError:
            raise
        except Exception as exc:
            submission.status = 'failed'
            submission.error_message = f"OFS file upload failed: {exc}"
            submission.completed_at = timezone.now()
            submission.save(update_fields=['status', 'error_message', 'completed_at', 'updated_at'])
            raise T24SendError(f"OFS file upload failed: {exc}") from exc

        if not wait_for_results:
            success_count = submission.transaction_count
            logger.info(
                "Batch %s: OFS uploaded to T24; returning without waiting for results.",
                batch.reference_number,
            )
            return success_count, 0

        # 3. Poll BATCHPROCESSED/ for the results file
        results_content = poll_for_results_sftp(batch, fname, ssh)
        submission.last_checked_at = timezone.now()
        submission.save(update_fields=['last_checked_at', 'updated_at'])
        if results_content is None:
            submission.status = 'manual_review'
            submission.error_message = (
                f"Timed out waiting for T24 results after {_env_int('T24_RESULT_POLL_TIMEOUT', 300)}s. "
                f"OFS file on T24 server: {fname}"
            )
            submission.save(update_fields=['status', 'error_message', 'updated_at'])
            raise T24SendError(
                f"Timed out waiting for T24 results after "
                f"{_env_int('T24_RESULT_POLL_TIMEOUT', 300)}s. "
                f"OFS file on T24 server: {fname}"
            )

        # 3. Parse OFS result lines
        submission.results_content = results_content
        submission.results_received_at = timezone.now()
        submission.save(update_fields=['results_content', 'results_received_at', 'updated_at'])

        ofs_results = parse_results_file(results_content)
        if not ofs_results:
            raise T24SendError("T24 results file was empty or could not be parsed.")

        # 4. Write FT IDs / errors back to BatchTransaction rows
        #    FIX 3 (result mismatch) is inside apply_ofs_results_to_transactions
        success_count, failure_count = apply_ofs_results_to_transactions(batch, ofs_results)
        submission.status = 'results_applied' if failure_count == 0 else 'failed'
        submission.completed_at = timezone.now()
        if failure_count:
            submission.error_message = f"{failure_count} T24 transaction(s) failed."
        submission.save(update_fields=['status', 'completed_at', 'error_message', 'updated_at'])

        # 5. Move the .OFS file from BATCHPROCESS/ → BATCHARCHIVE/ — queue is now clean
        #    BATCHPROCESS/   → empty
        #    BATCHARCHIVE/   → original OFS kept as audit trail
        #    BATCHPROCESSED/ → T24 results kept as audit trail
        archive_ofs_to_archive(batch, remote_path, fname, ssh)

    finally:
        try:
            ssh.close()
        except Exception:
            pass

    # FIX 5: success_count / failure_count are always bound here — initialised at top
    logger.info(
        "Batch %s: T24 pipeline complete — %d succeeded, %d failed.",
        batch.reference_number, success_count, failure_count,
    )
    return success_count, failure_count