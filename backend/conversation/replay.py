"""保存实际运行来源和摘要；受权对照清单，不自动重新调用模型。"""
import hashlib
import json
import math
from datetime import date, datetime

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from documents.storage import StorageError, object_path
from documents.read_binding import bind_read_service
from ingestion.models import ContentChunk
from model_gateway.gateway import HTTPModelClient
from operations.governance import ReplayCandidate, ReplayCitation, ReplayMetadata, diff_replays
from retrieval.services import _source_fingerprint
from retrieval.models import IndexedChunk

from .models import ConversationRun, RunReplay
from .asset_access import conversation_asset_guards_enabled, library_read_available, run_content_available
from .automatic_scope import automatic_scope_available, run_library_ids, run_version_ids


PROMPT_VERSION = 'rag-cited-answer/v1'


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _scope_fingerprint(run):
    try:
        run_library_ids(run)
    except (ValueError, TypeError, PermissionError):
        raise Unreplayable('scope_unavailable') from None
    values = {'owner_id': run.conversation.owner_id, 'knowledge_base_id': run.conversation.knowledge_base_id}
    if run.scope_mode == 'auto':
        values.update(scope_mode=run.scope_mode, scope_snapshot=run.scope_snapshot,
                      creation_binding=run.creation_binding)
    if run.applicability_context:
        values['applicability_context'] = run.applicability_context
    return _digest(values)


def query_date(temporal_mode, as_of):
    if temporal_mode not in {'current', 'historical'}:
        raise ValueError('Invalid temporal mode')
    if temporal_mode == 'current':
        if as_of is not None:
            raise ValueError('Current queries use the current business date')
        return timezone.make_aware(datetime.combine(timezone.localdate(), datetime.min.time()),
                                   timezone.get_default_timezone())
    if not isinstance(as_of, str) or len(as_of) > 40:
        raise ValueError('Historical query requires an ISO date or zoned timestamp')
    try:
        return timezone.make_aware(datetime.combine(date.fromisoformat(as_of), datetime.min.time()),
                                   timezone.get_default_timezone())
    except ValueError:
        try:
            moment = datetime.fromisoformat(as_of.replace('Z', '+00:00'))
        except ValueError as error:
            raise ValueError('Invalid historical date') from error
        if timezone.is_naive(moment):
            raise ValueError('Historical timestamp requires a timezone')
        return moment


def capture_run(run, client):
    """在执行开始冻结配置；未登记模型工件明确不可完整生成重放。"""
    registered = isinstance(client, HTTPModelClient)
    configuration = getattr(client, 'configuration', {})
    sampling = {'max_tokens': run.token_budget, 'server_defaults': True}
    if run.scope_mode == 'auto':
        bounds = run.scope_snapshot['bounds']
        sampling.update(max_tokens=bounds['answer_token_budget'], route_max_tokens=bounds['route_token_budget'])
    if registered and run.task_kind != 'compare':
        sampling['prose_output_length'] = 'provider'
    capture = {
        'scope_fingerprint': _scope_fingerprint(run),
        'policy_version': run.policy_version,
        'query_fingerprint': _digest(run.question),
        'temporal_mode': run.temporal_mode, 'as_of': run.query_as_of.isoformat(),
        'model_revision': ((client.model + '@') if registered else '') + (
            configuration.get('model_revision', getattr(settings, 'MCP_RAG_MODEL_REVISION', '')) or 'unregistered'),
        'model_quantization': configuration.get('quantization', getattr(settings, 'MCP_RAG_MODEL_QUANTIZATION', '')) or 'unregistered',
        'inference_backend': (client.provider if registered else 'injected-or-unavailable'),
        'tokenizer_version': configuration.get('tokenizer_version', getattr(settings, 'MCP_RAG_MODEL_TOKENIZER_VERSION', '')) or 'unregistered',
        # Server defaults/seed are unspecified by the current gateway payload.
        'sampling_fingerprint': _digest(sampling),
        'prompt_version': PROMPT_VERSION, 'prompt_fingerprint': _digest(None),
        'index_version': 'no-index', 'embedding_version': 'not-used',
        'reranker_version': 'not-used', 'candidates': [], 'citations': [],
        'tool_trace': [], 'output_fingerprint': None, 'status': 'unreplayable',
        'sources': [], 'limitations': ['model_artifacts_unverified', 'sampling_defaults_unregistered'],
    }
    from .text_configuration import replay_text_configuration
    try:
        text_configuration = replay_text_configuration(run.text_configuration_snapshot)
        if text_configuration is not None:
            capture['text_configuration'] = text_configuration
    except (TypeError, ValueError):
        # Execution rejects corruption inside its original guarded try. Capture
        # remains sealable so that failed runs still release budgets/terminate.
        capture['limitations'].append('text_configuration_invalid')
    return capture


def _source_record(chunk, *, source_fingerprint=None):
    result = {'chunk_id': chunk.pk, 'version_id': chunk.version_id,
            'parse_artifact_id': chunk.parse_artifact_id,
            'parser_version': chunk.parser_version,
            'source_sha256': chunk.version.sha256,
            'fingerprint': _digest({'chunk': source_fingerprint if source_fingerprint is not None else _source_fingerprint(chunk),
                                    'governance_revision': chunk.version.governance_revision,
                                    'version_metadata': chunk.version.metadata,
                                    'effective_from': str(chunk.version.effective_from),
                                    'effective_to': str(chunk.version.effective_to)})}
    context = getattr(chunk, 'standard_context', None)
    if context and context.get('status') != 'normal':
        result['standard_context'] = context
    return result


def freeze_retrieval(capture, chunks, prompt, *, history_sources=()):
    capture['prompt_fingerprint'] = _digest(prompt)
    capture['tool_trace'] = ['retrieval.search']
    sources = {}
    if history_sources:
        capture['tool_trace'].append('conversation.history')
        for source in history_sources:
            sources[source.pk] = _source_record(source)
    indexes = []
    candidates = []
    for rank, chunk in enumerate(chunks, 1):
        score = getattr(chunk, 'retrieval_score', None)
        if type(score) not in (int, float) or not math.isfinite(score):
            score = 0.0
            if 'candidate_scores_unregistered' not in capture['limitations']:
                capture['limitations'].append('candidate_scores_unregistered')
        candidates.append(ReplayCandidate(chunk.evidence_reference, rank, score).__dict__)
        for source in [chunk, *getattr(chunk, 'parent_chunks', ())]:
            record = _source_record(source)
            # A primary hit can also be another hit's parent. Keep its original
            # index proof when refreshing the same source's parent projection.
            if 'retrieval' in sources.get(source.pk, {}):
                record['retrieval'] = sources[source.pk]['retrieval']
            sources[source.pk] = record
        index = getattr(chunk, 'replay_index', {'status': 'unindexed'})
        sources[chunk.pk]['retrieval'] = index
        indexes.append(index)
    capture['candidates'] = candidates
    capture['sources'] = list(sources.values())
    capture['index_version'] = _digest(indexes)
    capture['embedding_version'] = _digest([item.get('embedding_version', 'not-used') for item in indexes])
    capture['reranker_version'] = _digest([item.get('reranker_version', 'not-used') for item in indexes])


def _metadata(payload):
    values = {key: value for key, value in payload.items()
              if key not in {'sources', 'limitations'}}
    values['candidates'] = tuple(ReplayCandidate(**item) for item in values['candidates'])
    values['citations'] = tuple(ReplayCitation(**item) for item in values['citations'])
    values['tool_trace'] = tuple(values['tool_trace'])
    return ReplayMetadata(**values)


@transaction.atomic
def seal_run(run_id, capture):
    run = ConversationRun.objects.select_for_update().get(pk=run_id)
    if run.status not in {'completed', 'failed', 'cancelled'}:
        return None
    if existing := RunReplay.objects.filter(run=run).first():
        return existing
    values = dict(capture)
    values['status'] = run.status
    values['output_fingerprint'] = _digest(run.answer) if run.status == 'completed' else None
    # Public web pages are not replay candidates; the tool trace records the search.
    values['citations'] = [ReplayCitation(item['chunk_id'], _digest(item['locator'])).__dict__
                           for item in run.citations if item.get('kind') != 'web']
    manifest = _metadata(values).to_dict()
    sources = values['sources']
    limitations = values['limitations']
    return RunReplay.objects.create(run=run, manifest=manifest, sources=sources,
                                    limitations=limitations,
                                    sha256=_digest([manifest, sources, limitations]))


class Unreplayable(ValueError):
    pass


def _replay_source(user, run, source, *, purpose='qa'):
    """Verify one original source binding; history previews use browse only."""
    try:
        library_ids = run_library_ids(run, require_selected=True)
        version_ids = run_version_ids(run)
    except (ValueError, TypeError, PermissionError):
        raise Unreplayable('scope_unavailable') from None
    if version_ids is not None and source['version_id'] not in version_ids:
        raise Unreplayable('source_outside_selection')
    query = ContentChunk.objects.select_related('version__document').filter(
        pk=source['chunk_id'], version_id=source['version_id'],
        version__document__knowledge_base_id__in=library_ids,
        version__deletion_request__isnull=True,
        version__status='searchable', is_current=True)
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        from documents.workspace import visible_file_versions
        query = query.filter(version_id__in=visible_file_versions(user, purpose=purpose).values('pk'))
    chunk = query.first()
    if chunk is None:
        raise Unreplayable('source_unavailable')
    if chunk.version.retention_until is not None and chunk.version.retention_until <= timezone.now():
        raise Unreplayable('source_expired')
    if context := run.standard_source_contexts.get(str(chunk.version_id)):
        chunk.standard_context = context
    try:
        original = object_path(chunk.version.object_key)
        if not original.is_file() or original.stat().st_size != chunk.version.size:
            raise Unreplayable('original_unavailable')
    except (OSError, StorageError) as error:
        raise Unreplayable('original_unavailable') from error
    if _source_record(chunk) != {key: value for key, value in source.items() if key != 'retrieval'}:
        raise Unreplayable('source_changed')
    index = source.get('retrieval', {})
    if 'generation_id' in index:
        entry = IndexedChunk.objects.filter(
            generation_id=index['generation_id'], chunk=chunk).first()
        if entry is None or hashlib.sha256(entry.search_text.encode()).hexdigest() != index['projection_fingerprint']:
            raise Unreplayable('index_artifact_unavailable')
    return chunk


@bind_read_service('read')
def _authorized_snapshot(user, run_id):
    if type(run_id) is not int or run_id < 1:
        raise PermissionError('Run not found')
    run = ConversationRun.objects.select_related('conversation__knowledge_base').filter(
        pk=run_id, conversation__owner_id=getattr(user, 'pk', None),
        conversation__deleted_at__isnull=True).first()
    if (run is None or run.content_retired_at is not None):
        raise PermissionError('Run not found')
    try:
        run_library_ids(run, require_selected=True)
    except (ValueError, TypeError, PermissionError):
        raise PermissionError('Run not found') from None
    if (not (automatic_scope_available(user, run) if run.scope_mode == 'auto'
             else library_read_available(user, run.conversation.knowledge_base_id))):
        raise PermissionError('Run not found')
    if (run.scope_mode == 'auto' or conversation_asset_guards_enabled()) and not run_content_available(user, run):
        raise PermissionError('Run not found')
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        from .deletion import sources_available
        if not sources_available(run, user=user):
            raise PermissionError('Run not found')
    snapshot = RunReplay.objects.filter(run=run).first()
    if snapshot is None:
        raise Unreplayable('manifest_missing')
    if snapshot.sha256 != _digest([snapshot.manifest, snapshot.sources, snapshot.limitations]):
        raise Unreplayable('manifest_integrity_failed')
    if snapshot.manifest.get('scope_fingerprint') != _scope_fingerprint(run):
        raise Unreplayable('query_scope_changed')
    from .text_configuration import validate_run_text_configuration, replay_text_configuration
    try:
        text_configuration = replay_text_configuration(validate_run_text_configuration(run))
    except (TypeError, ValueError):
        raise Unreplayable('text_configuration_invalid') from None
    if snapshot.manifest.get('text_configuration') != text_configuration:
        raise Unreplayable('text_configuration_changed')
    from .standard_context import standard_sources_current
    version_ids = sorted({source['version_id'] for source in snapshot.sources})
    if (run.scope_mode == 'auto' or conversation_asset_guards_enabled()) and version_ids != sorted(run.source_version_ids):
        raise Unreplayable('source_binding_mismatch')
    for source in snapshot.sources:
        _replay_source(user, run, source)
    if not standard_sources_current(user, run, version_ids):
        raise Unreplayable('standard_proof_changed')
    if not (automatic_scope_available(user, run) if run.scope_mode == 'auto'
            else library_read_available(user, run.conversation.knowledge_base_id)):
        raise PermissionError('Run not found')
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) and not sources_available(run, user=user):
        raise PermissionError('Run not found')
    if not ConversationRun.objects.filter(pk=run_id, conversation__owner_id=getattr(user, 'pk', None),
            conversation__deleted_at__isnull=True).exists():
        raise PermissionError('Run not found')
    return snapshot


def replay_manifest(user, run_id, *, compare_to=None):
    from .business_receipts import business_hidden_tasks

    def authorized_replay(target):
        current = _authorized_snapshot(user, target)
        if business_hidden_tasks(user, current.run):
            raise PermissionError('Run not found')
        return current

    snapshot = authorized_replay(run_id)
    payload = {'run_id': run_id, 'manifest': snapshot.manifest, 'sha256': snapshot.sha256,
               'sources': snapshot.sources, 'limitations': snapshot.limitations,
               'generation_replayable': False, 'retention_mode': 'metadata-only'}
    if compare_to is not None:
        other = authorized_replay(compare_to)
        changed = list(diff_replays(_metadata(snapshot.manifest), _metadata(other.manifest)))
        if snapshot.sources != other.sources:
            changed.append('source_versions')
        payload['compare_to'] = compare_to
        payload['changed_fields'] = changed
    # Comparing another run can race a revocation of the first scope.
    authorized_replay(run_id)
    return payload
