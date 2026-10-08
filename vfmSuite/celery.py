"""Celery application for VFM Suite.

Run a worker with:
    celery -A vfmSuite worker -l info
"""

import os
import pickle
import dbm
import shelve
import shutil
from datetime import datetime
from pathlib import Path

from celery import Celery
from dotenv import load_dotenv

DBM_ERRORS = tuple(dbm.error) if isinstance(dbm.error, (tuple, list)) else (dbm.error,)

load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'vfmSuite.settings')

from django.conf import settings


def _recover_corrupt_beat_schedule(schedule_path):
    """Recover from a corrupted Celery beat shelve file by moving it aside."""
    if not schedule_path:
        return

    path = Path(schedule_path).expanduser().resolve()
    if not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)

    candidate_paths = [path]
    candidate_paths.extend([
        Path(str(path) + '.dat'),
        Path(str(path) + '.dir'),
        Path(str(path) + '.bak'),
    ])

    existing_candidates = [candidate for candidate in candidate_paths if candidate.exists()]
    if not existing_candidates:
        return

    try:
        with shelve.open(str(path), flag='r') as db:
            db['entries']
        return
    except (*DBM_ERRORS, EOFError, pickle.UnpicklingError, AttributeError, ValueError, KeyError):
        pass

    backup_dir = path.parent / f"{path.name}.corrupt-{datetime.now().strftime('%Y%m%d%H%M%S')}"
    backup_dir.mkdir(parents=True, exist_ok=True)

    for candidate in candidate_paths:
        if candidate.exists():
            shutil.move(str(candidate), str(backup_dir / candidate.name))


def _recover_celery_beat_schedule():
    try:
        if not settings.configured:
            return
        schedule_path = getattr(settings, 'CELERY_BEAT_SCHEDULE_FILENAME', None)
    except Exception:
        return

    _recover_corrupt_beat_schedule(schedule_path)


_recover_celery_beat_schedule()

app = Celery('vfmSuite')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()
