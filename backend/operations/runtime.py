"""Bounded operational snapshots from authorized database task truth."""
from datetime import timedelta

from django.conf import settings
from django.db import DatabaseError
from django.db.models import Count, Exists, F, OuterRef, Q, Sum
from django.utils import timezone
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view
from rest_framework.response import Response

from conversation.models import ConversationExecution, ConversationRun
from agents.models import AgentRun
from documents.models import DocumentEvent, DocumentVersion, UploadSession
from documents.views import _visible_versions
from ingestion.models import ParseTask
from knowledge_bases.services import visible_to
from knowledge_bases.models import KnowledgeBase
from identity.models import IdentityState
from retrieval.models import IndexGeneration
from .models import QuotaBucket
from .quota import quota_threshold


def _group(query, sample_query, limit, *, errors=(), fallback='task_failed', alerts=None):
    counts = {row['status']: row['count'] for row in query.values('status').annotate(count=Count('pk'))}
    samples = []
    for row in sample_query.order_by('-pk').values('pk', 'status', 'error_code')[:limit]:
        error = row['error_code']
        samples.append({'id': row['pk'], 'status': row['status'],
                        'error_code': error if error in errors else fallback if error else ''})
    return {'counts': counts, 'samples': samples, 'alerts': alerts or {}}


def _scope_available(user, library_id):
    return any(visible_to(user, action).filter(pk=library_id).exists()
               for action in ('read', 'upload', 'review', 'manage', 'operate'))


def _quota_group(library_id, *, detailed):
    """Expose budget detail only to workflow/operations roles."""
    if not detailed:
        return {'counts': {}, 'samples': [], 'alerts': {}}
    rows = list(QuotaBucket.objects.filter(scope_kind=QuotaBucket.Scope.KNOWLEDGE_BASE,
        scope_key=f'kb:{library_id}', enabled=True).order_by('metric', 'window_key', 'pk'))
    samples = []
    alerts = {'warning': 0, 'high': 0, 'critical': 0, 'config_missing': 0}
    for row in rows:
        used = row.reserved + row.consumed
        threshold = quota_threshold(used, row.limit)
        samples.append({'metric': row.metric, 'window_key': row.window_key, 'used': used,
                        'reserved': row.reserved, 'consumed': row.consumed, 'limit': row.limit,
                        'threshold': threshold})
        if threshold in alerts:
            alerts[threshold] += 1
    if not rows:
        alerts['config_missing'] = 1
    return {'counts': {row.metric: row.reserved + row.consumed for row in rows},
            'samples': samples, 'alerts': alerts}


def _runtime_revision(user, library_id):
    return (
        KnowledgeBase.objects.filter(pk=library_id).values_list('policy_version', flat=True).first(),
        IdentityState.objects.filter(user_id=getattr(user, 'pk', None)).values_list('revision', flat=True).first(),
    )


def runtime_snapshot(user, library_id, limit=20):
    scope_revision = _runtime_revision(user, library_id)
    if not _scope_available(user, library_id):
        raise PermissionError
    operator = visible_to(user, 'operate').filter(pk=library_id).exists()
    workflow = any(visible_to(user, action).filter(pk=library_id).exists() for action in ('review', 'manage'))
    upload = visible_to(user, 'upload').filter(pk=library_id).exists()
    readable = visible_to(user, 'read').filter(pk=library_id).exists()
    content_versions = _visible_versions(user).filter(document__knowledge_base_id=library_id)
    if upload:
        content_versions = DocumentVersion.objects.filter(document__knowledge_base_id=library_id).filter(
            Q(pk__in=content_versions.values('pk')) | Q(completed_uploads__user=user)).distinct()
    summary_versions = DocumentVersion.objects.filter(document__knowledge_base_id=library_id) if operator else content_versions
    parsers = ParseTask.objects.filter(version__in=summary_versions)
    parser_samples = ParseTask.objects.filter(version__in=content_versions)
    events = DocumentEvent.objects.filter(version__in=summary_versions)
    event_samples = DocumentEvent.objects.filter(version__in=content_versions)
    uploads = UploadSession.objects.filter(knowledge_base_id=library_id)
    if not workflow and not operator:
        uploads = uploads.filter(user=user) if upload else uploads.none()
    upload_samples = uploads if workflow else uploads.filter(user=user) if upload else uploads.none()
    own_runs = ConversationRun.objects.filter(conversation__owner=user, conversation__knowledge_base_id=library_id,
        conversation__knowledge_base_id__in=visible_to(user, 'read').values('pk'),
        policy_version=F('conversation__knowledge_base__policy_version'))
    runs = ConversationRun.objects.filter(conversation__knowledge_base_id=library_id,
        policy_version=F('conversation__knowledge_base__policy_version')) if operator else own_runs
    indexes = IndexGeneration.objects.filter(knowledge_base_id=library_id) if readable or workflow or operator else IndexGeneration.objects.none()
    budget_runs = runs.filter(status__in=[ConversationRun.Status.QUEUED,
                                          ConversationRun.Status.RUNNING,
                                          ConversationRun.Status.AWAITING_INPUT])
    reserved_tokens = budget_runs.aggregate(total=Sum('token_budget'))['total'] or 0
    now = timezone.now()
    live_stream = ConversationExecution.objects.filter(run_id=OuterRef('pk'),
        generation=OuterRef('concurrency_generation'), lease_expires_at__gt=now)
    own_agents = AgentRun.objects.filter(
        user=user, knowledge_base_id=library_id, content_retired_at__isnull=True,
        knowledge_base_id__in=visible_to(user, 'read').values('pk'),
        policy_version=F('knowledge_base__policy_version'),
        identity_revision=F('user__identitystate__revision'))
    agent_runs = AgentRun.objects.filter(knowledge_base_id=library_id) if operator else own_agents
    groups = {
        'agents': {
            'counts': {row['status']: row['count'] for row in agent_runs.values('status').annotate(count=Count('pk'))},
            'samples': [{'id': row['pk'], 'status': row['status'], 'error_code': ''}
                        for row in own_agents.order_by('-pk').values('pk', 'status')[:limit]],
            'alerts': {'expired_runs': agent_runs.filter(
                status__in=['pending', 'running', 'paused'], deadline_at__lte=now).count()},
        },
        'parsing': _group(parsers, parser_samples, limit, errors=('worker_timeout', 'parse_failed', 'pdf_invalid',
            'source_hash_mismatch', 'source_unavailable', 'unsupported_format', 'conversion_required', 'cancelled'),
            fallback='parse_failed', alerts={'expired_claims': parsers.filter(status='processing',
                started_at__lte=now - timedelta(hours=1)).count()}),
        'outbox': {'counts': {row['status']: row['count'] for row in events.values('status').annotate(count=Count('pk'))},
            'samples': [{'id': row['pk'], 'status': row['status'],
                         'attempts': row['attempts'],
                         'error_code': 'delivery_failed' if row['last_error'] else ''}
                        for row in event_samples.order_by('-pk').values(
                            'pk', 'status', 'attempts', 'last_error')[:limit]],
            'alerts': {
                'expired_claims': events.filter(status='processing', locked_until__lte=now).count(),
                'dead_letter': events.filter(
                    status='failed', attempts__gte=settings.MCP_RAG_MAX_OUTBOX_ATTEMPTS).count(),
            }},
        'uploads': _group(uploads, upload_samples, limit, errors=('upload_expired', 'source_fingerprint_mismatch'),
            fallback='upload_rejected', alerts={'cleanup_pending': uploads.filter(staging_cleanup_pending=True).count(),
                'cleanup_failed': uploads.exclude(cleanup_error='').count(),
                'expired_sessions': uploads.filter(status='uploading', updated_at__lte=now - timedelta(
                    seconds=settings.MCP_RAG_UPLOAD_IDLE_TIMEOUT_SECONDS)).count()}),
        'conversation': _group(runs, own_runs, limit, errors=('worker_timeout', 'identity_disabled', 'cancelled'),
            fallback='run_failed', alerts={'expired_runs': runs.filter(status='running').filter(~Exists(live_stream)).count()}),
        'index': {'counts': {row['status']: row['count'] for row in indexes.values('status').annotate(count=Count('pk'))},
                  'samples': [], 'alerts': {}},
        'model_budget': {
            'counts': {'reserved_tokens': reserved_tokens,
                       'limit_tokens': settings.MCP_RAG_KB_MODEL_TOKEN_BUDGET},
            'samples': [],
            'alerts': {'near_limit': 1 if reserved_tokens * 10 >= settings.MCP_RAG_KB_MODEL_TOKEN_BUDGET * 8 else 0},
        },
        'quota': _quota_group(library_id, detailed=workflow or operator),
    }
    if not _scope_available(user, library_id):
        raise PermissionError
    # An ACL change during aggregation invalidates the entire snapshot.
    if (operator != visible_to(user, 'operate').filter(pk=library_id).exists()
            or upload != visible_to(user, 'upload').filter(pk=library_id).exists()
            or readable != visible_to(user, 'read').filter(pk=library_id).exists()
            or workflow != any(visible_to(user, action).filter(pk=library_id).exists() for action in ('review', 'manage'))):
        raise PermissionError
    # Revoke then regrant can restore the same booleans while invalidating all
    # samples assembled under the old policy or identity generation.
    if scope_revision != _runtime_revision(user, library_id):
        raise PermissionError
    return {'knowledge_base_id': library_id, 'observed_at': now.isoformat(), 'groups': groups,
            'probes': {name: 'unknown' for name in ('model', 'replication', 'backup', 'object_storage', 'certificate')}}


@never_cache
@api_view(['GET'])
def runtime_status(request):
    try:
        library_id = int(request.query_params.get('knowledge_base_id', ''))
        limit = int(request.query_params.get('limit', 20))
        if not 0 < library_id < 2**63 or not 1 <= limit <= 100:
            raise ValueError
        return Response(runtime_snapshot(request.user, library_id, limit))
    except PermissionError:
        return Response({'detail': 'Not found'}, status=404)
    except (ValueError, TypeError):
        return Response({'detail': 'Invalid runtime filter'}, status=400)
    except DatabaseError:
        return Response({'detail': 'Runtime status unavailable'}, status=503)
