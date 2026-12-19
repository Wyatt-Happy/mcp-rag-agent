"""Optional bounded inbox reconciliation on the existing Celery runtime."""
from celery import shared_task
from django.conf import settings

from .approval_notifications import consume_approval_notifications
from .intake_classification_tasks import process_upload_classification, reconcile_upload_classification


@shared_task(name='documents.notify_approvals', ignore_result=True)
def notify_approvals(limit=100):
    # Registration starts no jobs; deployment owns its scheduling.
    return consume_approval_notifications(limit=limit)


@shared_task(name='documents.classify_upload', acks_late=True, reject_on_worker_lost=True, ignore_result=True)
def classify_upload(session_id, expected_revision):
    # Notifications carry no actor, catalog, result, credential, or target.
    return process_upload_classification(session_id, expected_revision=expected_revision,
        service_account_id=settings.MCP_RAG_INTAKE_CLASSIFY_SERVICE_ACCOUNT_ID,
        service_credential_revision=settings.MCP_RAG_INTAKE_CLASSIFY_SERVICE_CREDENTIAL_REVISION)


@shared_task(name='documents.reconcile_upload_classification', ignore_result=True)
def reconcile_classification():
    return reconcile_upload_classification(limit=20)


@shared_task(name='documents.warm_docx_prefix', ignore_result=True)
def warm_docx_prefix(session_id, expected_revision, binding):
    from .docx_prefix import start
    start(session_id, expected_revision, binding)
