"""Celery application for VFM Suite.

Run a worker with:
    celery -A vfmSuite worker -l info
"""

import os

from celery import Celery

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'vfmSuite.settings')

app = Celery('vfmSuite')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()
