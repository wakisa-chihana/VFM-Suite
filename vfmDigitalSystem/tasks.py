import logging
from datetime import date, timedelta
from itertools import islice

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from .models import Schedule, ActivityLog
from .cob_automations.models import (
    COBRun,
    COBRunArchive,
    COBRunLog,
    COBRunLogArchive,
)

logger = logging.getLogger(__name__)


@shared_task(bind=True)
def mark_completed_schedules(self):
    """Background sweep: mark schedules with end_date in the past as completed.

    This will set `is_active=False` for schedules whose `end_date` is before
    today and were left active. The backend's edit/delete protection relies on
    `end_date`/`is_edit_locked` so this helps keep the system consistent.
    """
    today = timezone.localdate()
    try:
        with transaction.atomic():
            qs = Schedule.objects.filter(is_active=True, end_date__isnull=False, end_date__lt=today)
            count = 0
            for sched in qs:
                sched.is_active = False
                sched.save(update_fields=['is_active', 'updated_at'])
                try:
                    ActivityLog.objects.create(
                        activity_type='schedule_paused',
                        title='Schedule Completed',
                        description=f'Auto-marked "{sched.name}" as completed (end_date {sched.end_date})',
                        schedule=sched,
                        user=None,
                        metadata={'auto_marked': True}
                    )
                except Exception:
                    logger.exception('Failed to log activity for schedule %s', sched.id)
                count += 1
    except Exception:
        logger.exception('Error while marking completed schedules')
        raise

    logger.info('mark_completed_schedules: marked %d schedules completed', count)
    return {'marked': count}


@shared_task
def purge_expired_cob_runs():
    """Move runs older than five days to the permanent database archive."""
    from .cob_automations import views
    from .cob_automations.consumers import _open_ssh_client
    from .cob_automations.persistent_runner import (
        read_remote_file,
        read_remote_state,
        remove_remote_run,
    )

    cutoff = timezone.now() - timedelta(days=5)
    expired = list(COBRun.objects.filter(started_at__lt=cutoff).order_by("started_at"))
    archived = 0
    retained = 0

    for environment in {run.environment for run in expired}:
        environment_runs = [run for run in expired if run.environment == environment]
        client = None
        try:
            settings_record = views.COBAutomationSettings.objects.filter(
                environment=environment
            ).first()
            configuration = views._normalize_configuration(
                settings_record.configuration if settings_record else {},
                environment,
            )
            port = configuration["conn"].get("port") or views._cob_port(environment)
            client, _, _ = _open_ssh_client(environment, port)
        except Exception:
            retained += len(environment_runs)
            logger.exception(
                "Could not connect to archive expired COB runs for environment %s",
                environment,
            )
            continue

        for run in environment_runs:
            try:
                state = read_remote_state(client, run.pk)
                if state["alive"]:
                    retained += 1
                    continue
                if run.status in {
                    COBRun.Status.STARTING,
                    COBRun.Status.RUNNING,
                    COBRun.Status.PAUSED,
                    COBRun.Status.WAITING,
                }:
                    run.status = COBRun.Status.INTERRUPTED
                    run.finished_at = timezone.now()
                    run.save(update_fields=["status", "finished_at", "updated_at"])

                for filename, offset_field, stream in (
                    ("output.log", "last_output_offset", "stdout"),
                    ("events.log", "last_event_offset", "event"),
                ):
                    offset = getattr(run, offset_field)
                    while True:
                        data = read_remote_file(client, run.pk, filename, offset)
                        if not data:
                            break
                        COBRunLog.objects.create(
                            run=run,
                            stream=stream,
                            content=data.decode("utf-8", errors="replace"),
                        )
                        offset += len(data)
                        setattr(run, offset_field, offset)
                    run.save(update_fields=[offset_field, "updated_at"])

                with transaction.atomic():
                    archive = COBRunArchive.objects.create(
                        id=run.pk,
                        environment=run.environment,
                        operator_name=run.operator_name,
                        host=run.host,
                        prompt=run.prompt,
                        remote_directory=run.remote_directory,
                        status=run.status,
                        steps=run.steps,
                        current_step=run.current_step,
                        started_at=run.started_at,
                        finished_at=run.finished_at,
                    )
                    log_rows = COBRunLog.objects.filter(run=run).order_by("sequence").values_list(
                        "sequence",
                        "captured_at",
                        "stream",
                        "content",
                    ).iterator(chunk_size=500)
                    while True:
                        batch = list(islice(log_rows, 500))
                        if not batch:
                            break
                        COBRunLogArchive.objects.bulk_create(
                            [
                                COBRunLogArchive(
                                    sequence=sequence,
                                    run=archive,
                                    captured_at=captured_at,
                                    stream=stream,
                                    content=content,
                                )
                                for sequence, captured_at, stream, content in batch
                            ],
                            batch_size=500,
                        )
                    run.delete()
                archived += 1
                try:
                    remove_remote_run(client, run.pk)
                except Exception:
                    logger.exception(
                        "Archived COB run %s in the database but could not remove remote files",
                        run.pk,
                    )
            except Exception:
                retained += 1
                logger.exception("Could not archive expired COB run %s", run.pk)
        if client:
            try:
                client.close()
            except Exception:
                logger.exception("Could not close COB archive SSH connection for %s", environment)

    logger.info("COB log retention: archived=%d retained=%d", archived, retained)
    return {"archived": archived, "retained": retained}
