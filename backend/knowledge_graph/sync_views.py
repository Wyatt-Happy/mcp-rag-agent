"""Admin status and manual start of the nightly graph extraction."""
import hashlib
import json

from django.conf import settings
from django.core.cache import caches
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST
from redis.exceptions import RedisError

from documents.workspace_directory import _read_boundary
from identity.administration_views import require_workspace_administrator

from .candidates import current_sources
from .extraction import PROMPT_VERSION, pending_sources
from .models import GraphExtraction, GraphLinking
from . import window

MANUAL_MAX_VERSIONS = 5


def _binding():
    from model_gateway.configuration import current_configuration
    configuration = current_configuration('graph')
    if configuration.get('disabled') or configuration.get('purpose') != 'graph':
        return None
    return {'profile_id': configuration['profile_id'], 'model': configuration.get('model', '')}


def _status(record):
    if record.status == 'failed':
        if record.error in window.PAUSE_REASONS:
            return 'paused'
        if record.error in ('source_deleted', 'operator_cancelled'):
            return 'cancelled'
    return record.status


def _row(record):
    return {'id': record.id, 'version_id': record.version_id, 'document_name': record.version.document.name,
            'model': record.model_name, 'status': _status(record), 'error': record.error,
            'chunks': record.chunk_count, 'entities': record.entity_count, 'aliases': record.alias_count,
            'relations': record.relation_count, 'dropped': record.dropped_count,
            'started_at': record.started_at.isoformat(),
            'finished_at': record.finished_at.isoformat() if record.finished_at else None}


def _pending_count(profile_id):
    sources = list(current_sources().order_by('version_id', 'parse_artifact_id').values_list(
        'version_id', 'parse_artifact_id').distinct())
    extractions = list(GraphExtraction.objects.filter(model_profile_id=profile_id).order_by('pk').values_list(
        'pk', 'parse_artifact_id', 'status', 'attempts', 'started_at', 'finished_at'))
    stamp = hashlib.sha256(json.dumps([PROMPT_VERSION, sources, extractions], default=str).encode()).hexdigest()
    key = f'graph-sync-pending:{profile_id}:{stamp}'
    cache = caches['task_status']
    try:
        count = cache.get(key)
    except (RedisError, OSError):
        return pending_sources(profile_id).count()
    if count is None:
        count = pending_sources(profile_id).count()
        try:
            cache.set(key, count, 5)
        except (RedisError, OSError):
            pass
    return count


@_read_boundary
@require_GET
def graph_sync_status(request):
    require_workspace_administrator(request.user)
    binding = _binding()
    recent = GraphExtraction.objects.select_related('version__document').order_by('-pk')[:20]
    return JsonResponse({
        'model': binding,
        'nightly_enabled': settings.MCP_RAG_GRAPH_NIGHTLY_ENABLED,
        'machine_ready': settings.MCP_RAG_GRAPH_EXTRACT_SERVICE_ACCOUNT_ID is not None,
        'schedule': window.SCHEDULE,
        'window_open': bool(window.seconds_left()),
        'pending_versions': _pending_count(binding['profile_id']) if binding else None,
        'recent': [_row(record) for record in recent],
        'linking': [{'id': row.id, 'model': row.model_name, 'status': _status(row), 'merged': row.merged_count,
                     'error': row.error, 'finished_at': row.finished_at.isoformat() if row.finished_at else None}
                    for row in GraphLinking.objects.order_by('-pk')[:5]],
    })


@_read_boundary
@require_POST
def graph_sync_run(request):
    require_workspace_administrator(request.user)
    if _binding() is None or settings.MCP_RAG_GRAPH_EXTRACT_SERVICE_ACCOUNT_ID is None:
        return JsonResponse({'detail': 'Graph model or machine is not configured'}, status=409)
    if not window.seconds_left():
        return JsonResponse({'status': 'deferred', 'schedule': window.SCHEDULE}, status=202)
    from .tasks import extract_nightly
    transaction.on_commit(lambda: extract_nightly.delay(max_versions=MANUAL_MAX_VERSIONS))
    return JsonResponse({'status': 'queued', 'max_versions': MANUAL_MAX_VERSIONS}, status=202)
