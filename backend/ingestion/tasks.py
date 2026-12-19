"""有界扫描主库真值，broker不保存正文、权限或完成状态。"""
import logging
from urllib.parse import urlparse

from celery import shared_task
from django.conf import settings

from agent_runtime.diagnostics import Fault, report_failure
from model_gateway.gateway import _private_endpoint_host

from .models import ParseTask
from .services import (
    _ordinary_parse_queue, dispatch_document_events, process_parse_task, recover_stale_parses,
)


def _broker_allowed():
    endpoint = urlparse(settings.CELERY_BROKER_URL)
    if settings.LOCAL_MODE and endpoint.scheme == 'memory':
        return True
    return (endpoint.scheme in {'redis', 'rediss'}
            and _private_endpoint_host(endpoint.hostname)
            and not endpoint.fragment)


def schedule_progress_check(event_id, step=0):
    """A low priority cache hint. Never affect publication or depend on a browser."""
    if not _broker_allowed() or not 0 <= step < 64:
        return
    try:
        check_upload_progress.apply_async(args=(event_id, step), retry=False, expires=600)
    except Exception:
        logging.getLogger(__name__).info('Upload progress refresh unavailable for event %s', event_id)


@shared_task(name='ingestion.check_upload_progress', ignore_result=True)
def check_upload_progress(event_id, step):
    from documents.upload_progress import warm_upload_progress
    if type(event_id) is not int or event_id <= 0 or type(step) is not int or not 0 <= step < 64:
        return
    if warm_upload_progress(event_id):
        schedule_progress_check(event_id, step + 1)


@shared_task(name='ingestion.parse', acks_late=True, reject_on_worker_lost=True, ignore_result=True)
def run_parse_task(task_id, generation, identity_revision):
    from operations.resource_pressure import ResourcePressureError
    if any(type(value) is not int or value < 1 for value in (task_id, generation, identity_revision)):
        raise ValueError('Invalid parse notification')
    try:
        task = process_parse_task(task_id, expected_generation=generation,
                                  expected_identity_revision=identity_revision,
                                  service_account_id=settings.MCP_RAG_PARSE_SERVICE_ACCOUNT_ID,
                                  service_credential_revision=settings.MCP_RAG_PARSE_SERVICE_CREDENTIAL_REVISION)
    except ResourcePressureError as error:
        return {'task_id': task_id, 'status': 'queued', 'pause_reason': error.code}
    except (ValueError, ParseTask.DoesNotExist):
        # Duplicate/stale notifications have no authority to claim again.
        return {'task_id': task_id, 'status': 'ignored'}
    return {'task_id': task.pk, 'status': task.status}


def deliver_ingestion(*, worker_id='celery-outbox', limit=None, stale_seconds=None):
    from operations.resource_pressure import require_resource_capacity, ResourcePressureError
    if limit is None:
        limit = settings.MCP_RAG_INGESTION_DELIVERY_LIMIT
    if stale_seconds is None:
        stale_seconds = max(60, settings.MCP_RAG_PARSE_TIMEOUT_SECONDS + 30)
    if (type(limit) is not int or not 0 < limit <= 1000
            or type(stale_seconds) is not int or not 60 <= stale_seconds <= 86400):
        raise ValueError('Invalid delivery bounds')
    from operations.recovery_gate import recovery_locked
    if recovery_locked():
        return {'dispatched': 0, 'recovered': 0, 'delivered': 0,
                'delivery_failed': 0, 'pause_reason': 'recovery_in_progress'}
    from documents.upload_group_sharing import consume_upload_group_shares
    consume_upload_group_shares(limit=limit)
    recovered = recover_stale_parses(stale_seconds, limit)
    from .services import requeue_lost_parses
    requeue_lost_parses(limit)
    dispatched = dispatch_document_events(worker_id, limit)
    try:
        require_resource_capacity('parse')
    except ResourcePressureError as error:
        return {'dispatched': dispatched, 'recovered': recovered,
                'delivered': 0, 'delivery_failed': 0, 'pause_reason': error.code}
    queued = list(_ordinary_parse_queue().order_by('pk')[:limit])
    delivered = 0
    failed = 0
    for task in queued:
        try:
            require_resource_capacity('parse')
        except ResourcePressureError as error:
            return {'dispatched': dispatched, 'recovered': recovered,
                    'delivered': delivered, 'delivery_failed': failed, 'pause_reason': error.code}
        if recovery_locked():
            return {'dispatched': dispatched, 'recovered': recovered,
                    'delivered': delivered, 'delivery_failed': failed,
                    'pause_reason': 'recovery_in_progress'}
        if not _broker_allowed():
            failed += 1
            continue
        try:
            run_parse_task.apply_async(
                args=(task.pk, task.generation, task.source_identity_revision),
                task_id=f'parse-{task.pk}-g{task.generation}-i{task.source_identity_revision}',
                retry=False)
        except Exception as error:
            # Acceptance was already committed; a later reconciliation scans
            # this same QUEUED row even after a lost broker snapshot/ack.
            if not failed:
                report_failure(Fault.QUEUE, error, batch=task.pk, logger=logging.getLogger(__name__))
            failed += 1
        else:
            delivered += 1
    return {'dispatched': dispatched, 'recovered': recovered,
            'delivered': delivered, 'delivery_failed': failed}


@shared_task(name='ingestion.reconcile', ignore_result=True)
def reconcile_ingestion():
    from .auto_publication import deliver_publications
    result = deliver_ingestion()
    result['publication'] = deliver_publications(limit=settings.MCP_RAG_INGESTION_DELIVERY_LIMIT)
    return result


@shared_task(name='ingestion.auto_publish', ignore_result=True, acks_late=True, reject_on_worker_lost=True,
             soft_time_limit=2 * 3600 - 60, time_limit=2 * 3600)
def auto_publish(task_id):
    # Publication of a workspace upload follows its parse without a review step.
    from .auto_publication import auto_publish as publish
    version = publish(task_id)
    return {'published': version is not None}
