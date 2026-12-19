"""Celery只承载可重投的任务通知；主库保存任务状态。"""
import os

from celery import Celery
from django.core.exceptions import ImproperlyConfigured

from . import diagnostics  # noqa: F401 - register lifecycle signals once


def check_broker_environment():
    # Celery reads these directly, ahead of the project's validated Django settings.
    for name in ('CELERY_BROKER_URL', 'CELERY_BROKER_READ_URL', 'CELERY_BROKER_WRITE_URL',
                 'CELERY_RESULT_BACKEND'):
        if os.environ.get(name):
            raise ImproperlyConfigured(
                f'Unset {name} before startup. Configure MCP_RAG_CELERY_BROKER_URL for this instance.'
            )


check_broker_environment()
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
app = Celery('mcp_rag')
app.config_from_object('django.conf:settings', namespace='CELERY')
app.autodiscover_tasks()
