import logging

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from vfmBatchProcessing.models import Batch, BatchT24Submission
from vfmBatchProcessing.t24_integration import (
    _get_ssh_client,
    _env_int,
    archive_ofs_to_archive,
    apply_ofs_results_to_transactions,
    parse_results_file,
    poll_for_results_sftp,
)

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Detect batches stuck in PROCESSING and either resume T24 result polling "
        "or flag them for manual review."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--older-than-minutes",
            type=int,
            default=15,
            help="Only inspect PROCESSING batches submitted at least this many minutes ago.",
        )
        parser.add_argument(
            "--resume",
            action="store_true",
            help="Reconnect to T24 and poll for results for each stale batch.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report what would be done without changing database rows.",
        )

    def handle(self, *args, **options):
        cutoff = timezone.now() - timezone.timedelta(minutes=options["older_than_minutes"])
        qs = (
            Batch.objects
            .filter(status=Batch.Status.PROCESSING, t24_submitted_at__lte=cutoff)
            .prefetch_related("t24_submissions")
            .order_by("t24_submitted_at")
        )

        batches = list(qs)
        if not batches:
            self.stdout.write(self.style.SUCCESS("No stale PROCESSING batches found."))
            return

        self.stdout.write(f"Found {len(batches)} stale PROCESSING batch(es).")

        ssh = None
        if options["resume"] and not options["dry_run"]:
            ssh = _get_ssh_client()

        try:
            for batch in batches:
                submission = batch.t24_submissions.order_by("-created_at").first()
                filename = batch.t24_ofs_filename or (submission.ofs_filename if submission else "")
                self.stdout.write(
                    f"- {batch.reference_number}: submitted={batch.t24_submitted_at}, ofs={filename or 'UNKNOWN'}"
                )

                if options["dry_run"]:
                    continue

                if not filename or not submission:
                    self._flag_manual(batch, submission, "Missing OFS filename/submission audit row; manual T24 verification required.")
                    continue

                if not options["resume"]:
                    self._flag_manual(batch, submission, "Stale PROCESSING batch detected by recovery command; run with --resume or verify manually.")
                    continue

                results_content = poll_for_results_sftp(batch, filename, ssh)
                submission.last_checked_at = timezone.now()
                if results_content is None:
                    submission.status = BatchT24Submission.Status.MANUAL_REVIEW
                    submission.error_message = (
                        f"Recovery polling timed out after {_env_int('T24_RESULT_POLL_TIMEOUT', 300)}s. "
                        "Manual T24 verification required."
                    )
                    submission.save(update_fields=["last_checked_at", "status", "error_message", "updated_at"])
                    self.stdout.write(self.style.WARNING(f"  No results found; flagged for manual review."))
                    continue

                submission.results_content = results_content
                submission.results_received_at = timezone.now()
                ofs_results = parse_results_file(results_content)
                if not ofs_results:
                    self._flag_manual(batch, submission, "Recovered results file was empty or could not be parsed.")
                    continue

                success_count, failure_count = apply_ofs_results_to_transactions(batch, ofs_results)
                with transaction.atomic():
                    locked = Batch.objects.select_for_update().get(pk=batch.pk)
                    locked.status = Batch.Status.APPROVED if failure_count == 0 else Batch.Status.REJECTED
                    locked.processed_at = timezone.now()
                    locked.save(update_fields=["status", "processed_at", "updated_at"])

                submission.status = (
                    BatchT24Submission.Status.RESULTS_APPLIED
                    if failure_count == 0 else BatchT24Submission.Status.FAILED
                )
                submission.completed_at = timezone.now()
                submission.error_message = "" if failure_count == 0 else f"{failure_count} T24 transaction(s) failed during recovery."
                submission.save(update_fields=[
                    "results_content", "results_received_at", "last_checked_at",
                    "status", "completed_at", "error_message", "updated_at",
                ])

                try:
                    archive_ofs_to_archive(batch, submission.remote_path, filename, ssh)
                except Exception as exc:  # archive is non-fatal
                    logger.warning("Recovery archive failed for batch %s: %s", batch.id, exc)

                self.stdout.write(
                    self.style.SUCCESS(
                        f"  Recovered: {success_count} succeeded, {failure_count} failed; "
                        f"batch={locked.status}."
                    )
                )
        finally:
            if ssh:
                ssh.close()

    def _flag_manual(self, batch, submission, message):
        if submission:
            submission.status = BatchT24Submission.Status.MANUAL_REVIEW
            submission.error_message = message
            submission.last_checked_at = timezone.now()
            submission.save(update_fields=["status", "error_message", "last_checked_at", "updated_at"])
        self.stdout.write(self.style.WARNING(f"  {message}"))
