"""Run graph extraction on the existing Celery runtime during the quiet window."""
from celery import shared_task
from django.conf import settings

from . import window
from .extraction import _model_client, run_extraction
from .admission import GraphAccess


def _machine():
    return {'service_account_id': settings.MCP_RAG_GRAPH_EXTRACT_SERVICE_ACCOUNT_ID,
            'credential_revision': settings.MCP_RAG_GRAPH_EXTRACT_SERVICE_CREDENTIAL_REVISION}


@shared_task(name='knowledge_graph.extract_published', ignore_result=True, acks_late=False)
def extract_published(version_id):
    if settings.MCP_RAG_GRAPH_EXTRACT_SERVICE_ACCOUNT_ID is None:
        return {'enabled': False}
    if not window.seconds_left():
        # The nightly source scan will pick up this file during the quiet window.
        return {'status': 'deferred', 'versions': 0}
    return run_extraction(**_machine(), version_ids=[version_id], max_versions=1)


@shared_task(name='knowledge_graph.extract_nightly', ignore_result=True, acks_late=False)
def extract_nightly(max_versions=40):
    if settings.MCP_RAG_GRAPH_EXTRACT_SERVICE_ACCOUNT_ID is None:
        return {'enabled': False}
    seconds_left = window.seconds_left()
    if not seconds_left:
        return {'status': 'deferred', 'versions': 0}
    # The worker also checks the wall clock while waiting and during generation.
    summary = run_extraction(**_machine(), max_versions=max_versions,
                             budget_seconds=seconds_left)
    if summary.get('status') in ('model_unbound', 'deferred', 'budget_exhausted') or not window.seconds_left():
        return summary
    model = _model_client('graph')
    if model is not None:
        from knowledge_bases.models import KnowledgeBase
        from .linking import link_entities
        client, profile_id, model_name = model
        record = link_entities(client, profile_id=profile_id, model_name=model_name,
                               access=GraphAccess.for_client(client, **_machine()),
                               library_ids=list(KnowledgeBase.objects.order_by('pk').values_list('pk', flat=True)))
        summary['linking'] = {'status': record.status, 'merged': record.merged_count}
    return summary
