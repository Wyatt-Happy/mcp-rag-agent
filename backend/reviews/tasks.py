"""Optional Celery notification for the durable local screening consumer."""
from celery import shared_task
from django.conf import settings
from django.contrib.auth import get_user_model

from .local_screening import consume_local_screening


@shared_task(name='reviews.screen_local', ignore_result=True)
def screen_local(actor_id, library_id, service_account_id, credential_revision, limit=10):
    # Scheduling and scope remain operator-owned; registration starts no jobs.
    if getattr(settings, 'MCP_RAG_LOCAL_SCREENING_SCHEDULE_ENABLED', False) is not True:
        return {'enabled': False}
    actor = get_user_model().objects.filter(pk=actor_id, is_active=True).first()
    if actor is None:
        return {'enabled': True, 'stale': 1}
    return consume_local_screening(actor, library_id, service_account_id=service_account_id,
                                   credential_revision=credential_revision, limit=limit)
