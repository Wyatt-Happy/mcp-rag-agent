"""Clarification with its own reply window on the original run and ledger.

This is a fixed after-retrieval checkpoint, not another workflow engine. It
stores source references and existing replay metadata, never a prompt, hidden
reasoning, model objects, credentials or serialized executable objects.
"""
from copy import deepcopy
from datetime import datetime, timedelta
import json
import re

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists, F, OuterRef
from django.utils import timezone

from documents.read_binding import bind_read_service
from identity.models import IdentityState, ManagedLocalIdentity
from knowledge_bases.models import KnowledgeBase
from model_gateway.configuration import snapshot_is_current
from operations.quota import QuotaError, release_quota

from .asset_access import current_session_matches
from .automatic_scope import run_library_ids, run_version_ids
from .models import Conversation, ConversationClarification, ConversationExecution, ConversationMessage, ConversationRun
from .replay import (
    Unreplayable, _digest, _metadata, _replay_source, _scope_fingerprint, _source_record, capture_run, seal_run,
)


MAX_CHECKPOINT_BYTES = 262144
MAX_CHECKPOINT_SOURCES = 125  # Five hits/four parents, plus four original history turns.
_REPLY_WINDOW = timedelta(minutes=5)
_STEPS = ['scope_resolution', 'retrieval', 'evidence_validation']
_CHECKPOINT_FIELDS = {
    'schema_version', 'stage', 'scope_fingerprint', 'deadline_at', 'paused_generation',
    'library_ids', 'version_ids', 'primary_chunk_ids', 'history_chunk_ids', 'parent_chunk_ids',
    'completed_steps', 'budget', 'capture', 'citations',
}
_CAPTURE_FIELDS = {
    'scope_fingerprint', 'policy_version', 'query_fingerprint', 'temporal_mode', 'as_of',
    'model_revision', 'model_quantization', 'inference_backend', 'tokenizer_version',
    'sampling_fingerprint', 'prompt_version', 'prompt_fingerprint', 'index_version',
    'embedding_version', 'reranker_version', 'candidates', 'citations', 'tool_trace',
    'output_fingerprint', 'status', 'sources', 'limitations',
}
_INDEX_FIELDS = {'generation_id', 'generation', 'parser_version', 'embedding_version',
                 'reranker_version', 'context_version', 'projection_fingerprint'}


class ClarificationConflict(ValueError):
    pass


def _positive(value):
    return type(value) is int and 0 < value < 2**63


def _ids(value, maximum, *, nonempty=False):
    return (isinstance(value, list) and (not nonempty or bool(value))
            and len(value) <= maximum and all(_positive(item) for item in value)
            and len(set(value)) == len(value))


def _utc(value):
    try:
        moment = datetime.fromisoformat(value)
        if not isinstance(value, str) or not timezone.is_aware(moment):
            raise ValueError
        return moment
    except (ValueError, TypeError):
        raise ClarificationConflict('clarification_checkpoint_invalid') from None


def _validate_question(value):
    if (not isinstance(value, dict) or set(value) != {
            'kind', 'question', 'options', 'selection_min', 'selection_max'}
            or value['kind'] not in ConversationClarification.Kind.values
            or not isinstance(value['question'], str) or not value['question'].strip()
            or not isinstance(value['options'], list) or len(value['options']) > 20
            or type(value['selection_min']) is not int or type(value['selection_max']) is not int):
        raise ValueError('Invalid clarification question')
    ids = []
    for row in value['options']:
        if (not isinstance(row, dict) or set(row) != {'id', 'label'}
                or not isinstance(row['id'], str) or re.fullmatch(r'version:[1-9][0-9]{0,18}', row['id']) is None
                or not _positive(int(row['id'].split(':')[1]))
                or not isinstance(row['label'], str) or not 1 <= len(row['label'].strip()) <= 200):
            raise ValueError('Invalid clarification option')
        ids.append(row['id'])
    if (len(set(ids)) != len(ids)
            or value['kind'] == 'comparison_scope' and not (
                len(ids) > 2 and value['selection_min'] == value['selection_max'] == 2)
            or value['kind'] == 'missing_condition' and not (
                ids == [] and value['selection_min'] == value['selection_max'] == 0)):
        raise ValueError('Invalid clarification selection')
    return value


def _validate_retrieval(value):
    if not isinstance(value, dict):
        raise ValueError('Invalid clarification index')
    if value == {'status': 'unindexed'}:
        return value
    if (set(value) != _INDEX_FIELDS or not _positive(value['generation_id'])
            or not _positive(value['generation'])
            or any(not isinstance(value[key], str) or len(value[key]) > 64
                   for key in ('parser_version', 'embedding_version', 'reranker_version', 'context_version'))
            or not isinstance(value['projection_fingerprint'], str)
            or re.fullmatch(r'[0-9a-f]{64}', value['projection_fingerprint']) is None):
        raise ValueError('Invalid clarification index')
    return value


def _validate_checkpoint(run, row):
    try:
        checkpoint = row.checkpoint
        if (not isinstance(checkpoint, dict) or set(checkpoint) != _CHECKPOINT_FIELDS
                or len(json.dumps(checkpoint, ensure_ascii=False, allow_nan=False).encode('utf-8')) > MAX_CHECKPOINT_BYTES
                or _digest(checkpoint) != row.checkpoint_sha256
                or type(checkpoint['schema_version']) is not int or checkpoint['schema_version'] != 1
                or checkpoint['stage'] != 'after_evidence_validation'
                or run.scope_mode != 'auto' or run.task_kind != 'compare'
                or checkpoint['completed_steps'] != _STEPS
                or not _positive(checkpoint['paused_generation'])
                or checkpoint['scope_fingerprint'] != _scope_fingerprint(run)
                or _utc(checkpoint['deadline_at']) != row.expires_at
                or not _ids(checkpoint['library_ids'], 8, nonempty=True)
                or checkpoint['library_ids'] != run_library_ids(run, require_selected=True)
                or checkpoint['version_ids'] is not None and not _ids(checkpoint['version_ids'], 10000, nonempty=True)
                or checkpoint['version_ids'] != run_version_ids(run)
                or checkpoint['budget'] != {'token_reservation': run.token_budget,
                    'answer_token_budget': run.scope_snapshot['bounds']['answer_token_budget'], 'routing_completed': True}
                or type(checkpoint['budget'].get('routing_completed')) is not bool
                or not _positive(checkpoint['budget'].get('token_reservation'))
                or not _positive(checkpoint['budget'].get('answer_token_budget'))
                or not _ids(checkpoint['primary_chunk_ids'], run.scope_snapshot['bounds']['retrieval_limit'], nonempty=True)
                or not _ids(checkpoint['history_chunk_ids'], 100)
                or not isinstance(checkpoint['parent_chunk_ids'], dict)
                or set(checkpoint['parent_chunk_ids']) != {str(item) for item in checkpoint['primary_chunk_ids']}
                or any(not _ids(items, 4) for items in checkpoint['parent_chunk_ids'].values())):
            raise ValueError
        capture = checkpoint['capture']
        if (not isinstance(capture, dict) or not _CAPTURE_FIELDS <= set(capture)
                or set(capture) - _CAPTURE_FIELDS - {'text_configuration'}
                or capture['scope_fingerprint'] != checkpoint['scope_fingerprint']
                or capture['query_fingerprint'] != _digest(run.question)
                or capture['status'] != 'unreplayable' or capture['output_fingerprint'] is not None
                or capture['citations'] != [] or not isinstance(capture['sources'], list)
                or not 1 <= len(capture['sources']) <= MAX_CHECKPOINT_SOURCES
                or capture['tool_trace'] not in (
                    ['conversation.route', 'retrieval.search'],
                    ['conversation.route', 'retrieval.search', 'conversation.history'])):
            raise ValueError
        _metadata(capture)  # The original strict, metadata-only replay contract.
        from .text_configuration import replay_text_configuration
        if (capture['policy_version'] != run.policy_version or capture['temporal_mode'] != run.temporal_mode
                or capture['as_of'] != run.query_as_of.isoformat()
                or capture.get('text_configuration') != replay_text_configuration(run.text_configuration_snapshot)
                or not isinstance(capture['limitations'], list)
                or any(not isinstance(item, str) or item not in {
                    'model_artifacts_unverified', 'sampling_defaults_unregistered',
                    'candidate_scores_unregistered', 'text_configuration_invalid'} for item in capture['limitations'])):
            raise ValueError
        sources = {}
        required = {'chunk_id', 'version_id', 'parse_artifact_id', 'parser_version', 'source_sha256', 'fingerprint'}
        for source in capture['sources']:
            if (not isinstance(source, dict) or not required <= set(source)
                    or set(source) - required - {'standard_context', 'retrieval'}
                    or not _positive(source['chunk_id']) or source['chunk_id'] in sources
                    or not _positive(source['version_id'])
                    or source['parse_artifact_id'] is not None and not _positive(source['parse_artifact_id'])
                    or not isinstance(source['parser_version'], str) or not 1 <= len(source['parser_version']) <= 128
                    or any(not isinstance(source[key], str) or re.fullmatch(r'[0-9a-f]{64}', source[key]) is None
                           for key in ('source_sha256', 'fingerprint'))):
                raise ValueError
            if source['chunk_id'] in checkpoint['primary_chunk_ids']:
                _validate_retrieval(source.get('retrieval'))
            elif 'retrieval' in source:
                raise ValueError
            if _digest(source.get('standard_context')) != _digest(
                    run.standard_source_contexts.get(str(source['version_id']))):
                raise ValueError
            sources[source['chunk_id']] = source
        expected = set(checkpoint['primary_chunk_ids']) | set(checkpoint['history_chunk_ids'])
        expected.update(item for items in checkpoint['parent_chunk_ids'].values() for item in items)
        if (set(sources) != expected
                or sorted({source['version_id'] for source in sources.values()}) != sorted(run.source_version_ids)
                or [row['candidate_id'] for row in capture['candidates']]
                    != [f'evidence:{item}' for item in checkpoint['primary_chunk_ids']]
                or not isinstance(checkpoint['citations'], list)
                or len(checkpoint['citations']) != len(checkpoint['primary_chunk_ids'])):
            raise ValueError
        indexes = [sources[item]['retrieval'] for item in checkpoint['primary_chunk_ids']]
        if (capture['index_version'] != _digest(indexes)
                or capture['embedding_version'] != _digest([item.get('embedding_version', 'not-used') for item in indexes])
                or capture['reranker_version'] != _digest([item.get('reranker_version', 'not-used') for item in indexes])):
            raise ValueError
        return checkpoint
    except (KeyError, TypeError, ValueError, RecursionError, UnicodeError, Unreplayable):
        raise ClarificationConflict('clarification_checkpoint_invalid') from None


def clarification_capture(run):
    """Use a verified checkpoint for terminal accounting; never reopen execution."""
    row = ConversationClarification.objects.filter(run=run).order_by('-created_at', '-pk').first()
    if row is not None:
        try:
            checkpoint = _qa_checkpoint(run, row) if row.task_id else _validate_checkpoint(run, row)
            return deepcopy(checkpoint['capture'])
        except ClarificationConflict:
            pass
    return capture_run(run, None)


def _restore_source(user, run, source):
    from retrieval.embedding_pipeline import validate_generation_configuration
    from retrieval.models import IndexedChunk
    from retrieval.services import _source_fingerprint

    chunk = _replay_source(user, run, source)
    if _digest(_source_record(chunk)) != _digest({key: value for key, value in source.items() if key != 'retrieval'}):
        raise PermissionError('Clarification source binding changed')
    index = source.get('retrieval', {})
    if 'generation_id' in index:
        entry = IndexedChunk.objects.select_related('generation').filter(
            generation_id=index['generation_id'], generation__status='active', chunk=chunk).first()
        if (entry is None or entry.generation.generation != index.get('generation')
                or entry.generation.parser_version != index.get('parser_version')
                or entry.generation.context_version != index.get('context_version')
                or entry.context_metadata.get('source_fingerprint') != _source_fingerprint(chunk)):
            raise PermissionError('Clarification index unavailable')
        validate_generation_configuration(entry.generation)
    if index:
        chunk.replay_index = deepcopy(index)
    return chunk


def _recovered_clarification(run, row, paused_generation, *, recover_execution):
    return (recover_execution and run.status == 'running'
            and run.concurrency_generation > paused_generation + 1
            and ConversationExecution.objects.filter(run_id=run.pk, generation=run.concurrency_generation,
                checkpoint__clarification_id=str(row.pk)).exists())


@bind_read_service('read')
def restore_clarification(user, run, row, *, recover_execution=False):
    from retrieval.services import _attach_parent_context
    from .services import _citation, _still_allowed
    from .standard_context import attach_source_contexts

    checkpoint = _validate_checkpoint(run, row)
    if not _still_allowed(user, run) or row.state == 'pending' and timezone.now() >= row.expires_at:
        raise PermissionError('Clarification sources unavailable')
    sources = {}
    try:
        for source in checkpoint['capture']['sources']:
            if row.state == 'pending' and timezone.now() >= row.expires_at:
                raise ClarificationConflict('clarification_expired')
            sources[source['chunk_id']] = _restore_source(user, run, source)
        chunks = [sources[item] for item in checkpoint['primary_chunk_ids']]
        history_sources = [sources[item] for item in checkpoint['history_chunk_ids']]
        _attach_parent_context(user, chunks, version_ids=run_version_ids(run))
        if any([parent.pk for parent in getattr(chunk, 'parent_chunks', ())]
               != checkpoint['parent_chunk_ids'][str(chunk.pk)] for chunk in chunks):
            raise PermissionError('Clarification parent sources changed')
        attach_source_contexts(user, run, [*chunks, *history_sources])
        if _digest([_citation(chunk) for chunk in chunks]) != _digest(checkpoint['citations']) or not _still_allowed(user, run):
            raise PermissionError('Clarification evidence changed')
        _validate_question({'kind': row.kind, 'question': row.question, 'options': row.options,
                            'selection_min': row.selection_min, 'selection_max': row.selection_max})
        if row.kind == 'comparison_scope' and {item['id'] for item in row.options} != {
                f'version:{chunk.version_id}' for chunk in chunks}:
            raise PermissionError('Clarification options changed')
        if row.state == 'pending' and run.concurrency_generation != checkpoint['paused_generation']:
            raise ClarificationConflict('clarification_checkpoint_invalid')
        if row.state == 'answered':
            _consumed_receipt(run, row)
            payload = row.answer_payload
            if ((run.concurrency_generation != checkpoint['paused_generation'] + 1
                    and not _recovered_clarification(run, row, checkpoint['paused_generation'],
                                                     recover_execution=recover_execution))
                    or not row.selection_min <= len(payload['option_ids']) <= row.selection_max
                    or not set(payload['option_ids']) <= {item['id'] for item in row.options}
                    or row.kind == 'missing_condition' and not payload['text'].strip()):
                raise ClarificationConflict('clarification_checkpoint_invalid')
    except (Unreplayable, ValueError, KeyError, TypeError) as error:
        raise PermissionError('Clarification sources unavailable') from error
    return chunks, deepcopy(checkpoint['citations']), history_sources, deepcopy(checkpoint['capture'])


def _projection(row):
    suggestions = None
    if row.task_id and row.kind == 'missing_condition':
        suggestions = row.checkpoint['tasks'][row.task_id - 1]['clarification'].get('suggestions')
    return {'schema_version': 1, 'request_id': str(row.pk), 'revision': row.revision,
            'kind': row.kind, 'question': row.question, 'options': deepcopy(row.options),
            'selection_min': row.selection_min, 'selection_max': row.selection_max,
            'expires_at': row.expires_at.isoformat(),
            **({'suggestions': deepcopy(suggestions)} if suggestions else {}),
            **({'task_id': row.task_id} if row.task_id else {})}


def close_pending_clarification(run, *, expired=False):
    """Called only under the original run lock and its terminal transaction."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError('Clarification closure requires the run transaction')
    ConversationClarification.objects.filter(run=run, state='pending').update(
        state='expired' if expired else 'cancelled', revision=F('revision') + 1)


def retire_clarification(run):
    """Remove derived content with the existing source-retirement transaction."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError('Clarification retirement requires the run transaction')
    close_pending_clarification(run)
    for row in ConversationClarification.objects.select_for_update().filter(run=run):
        row.question, row.options, row.checkpoint = '', [], {}
        row.checkpoint_sha256 = _digest({})
        if row.answer_payload is not None:
            # Keep the consumed digest/receipt as control evidence, not its body.
            row.answer_payload = {}
        row.save(update_fields=['question', 'options', 'checkpoint', 'checkpoint_sha256', 'answer_payload'])


@transaction.atomic
@bind_read_service('read')
def pause_for_clarification(user, run, question, chunks, citations, history_sources, capture):
    from .services import RunConflict, _authorized_run, _require_run_model, _still_allowed
    _validate_question(question)
    _require_run_model(run, lock=True)
    current = _authorized_run(user, run.pk, lock=True)
    if (current.status != 'running' or current.concurrency_generation != run.concurrency_generation
            or current.answer or current.citations or not _still_allowed(user, current)
            or ConversationClarification.objects.filter(run=current).exists()):
        raise RunConflict('Clarification cannot pause this run')
    expires_at = timezone.now() + _REPLY_WINDOW
    checkpoint = {'schema_version': 1, 'stage': 'after_evidence_validation',
        'scope_fingerprint': _scope_fingerprint(current), 'deadline_at': expires_at.isoformat(),
        'paused_generation': current.concurrency_generation,
        'library_ids': run_library_ids(current, require_selected=True), 'version_ids': run_version_ids(current),
        'primary_chunk_ids': [chunk.pk for chunk in chunks],
        'history_chunk_ids': [chunk.pk for chunk in history_sources],
        'parent_chunk_ids': {str(chunk.pk): [parent.pk for parent in getattr(chunk, 'parent_chunks', ())] for chunk in chunks},
        'completed_steps': list(_STEPS), 'budget': {'token_reservation': current.token_budget,
            'answer_token_budget': current.scope_snapshot['bounds']['answer_token_budget'], 'routing_completed': True},
        'capture': deepcopy(capture), 'citations': deepcopy(citations)}
    digest = _digest(checkpoint)
    row = ConversationClarification(run=current, expires_at=expires_at,
                                    checkpoint=checkpoint, checkpoint_sha256=digest, **question)
    # Reuse current source/index/locator proofs before making the question visible.
    restore_clarification(user, current, row)
    return _publish_wait(user, current, row)


def _publish_wait(user, current, row):
    from .services import RunConflict, _emit, _run_reservation

    slot = _run_reservation(current, 'qa_concurrency')
    token = _run_reservation(current, 'model_tokens')
    if slot.state != 'reserved' or token.state != 'reserved':
        raise RunConflict('Model budget unavailable')
    row.save()
    event = _emit(current.pk, 'clarification', _projection(row), user=user,
                  execution_generation=current.concurrency_generation)
    release_quota(slot.idempotency_key)
    current.status = 'awaiting_input'
    current.save(update_fields=['status'])
    return event


def _qa_checkpoint(run, row, *, recover_execution=False):
    from .turn_tasks import MAX_TASKS, dialogue_enabled, enabled

    try:
        data = row.checkpoint
        tasks = data['tasks']
        capture = data['capture']
        fields = {'schema_version', 'scope_fingerprint', 'paused_generation', 'tasks',
                  'effective_question', 'history_chunk_ids', 'parents', 'capture'}
        version = data['schema_version']
        if type(data.get('feedback')) is bool:
            fields.add('feedback')
        if 'inherited' in data:
            origins = data['inherited']
            if (not isinstance(origins, dict)
                    or not set(origins) <= {str(i) for i in range(1, len(tasks) + 1)}
                    or any(not _positive(source) or source >= run.pk for source in origins.values())):
                raise ValueError
            fields.add('inherited')
        if version == 3:
            fields.add('business_cursor')
            cursor = data['business_cursor']
            if (not dialogue_enabled(run) or type(cursor) is not int
                    or not 0 <= cursor <= run.last_event_sequence):
                raise ValueError
        if (set(data) != fields or version not in (2, 3)
                or run.task_kind != 'qa' or not enabled(run)
                or len(json.dumps(data, ensure_ascii=False).encode()) > MAX_CHECKPOINT_BYTES
                or _digest(data) != row.checkpoint_sha256 or _scope_fingerprint(run) != data['scope_fingerprint']
                or not _positive(data['paused_generation'])
                or not 1 <= row.task_id <= len(tasks) <= MAX_TASKS
                or [task['task_id'] for task in tasks] != list(range(1, len(tasks) + 1))
                or tasks[row.task_id - 1]['clarification']['question'] != row.question
                or row.kind != 'missing_condition' or row.options or row.selection_min or row.selection_max
                or capture['scope_fingerprint'] != data['scope_fingerprint']
                or capture['query_fingerprint'] != _digest(run.question)
                or not _ids(data['history_chunk_ids'], 100)):
            raise ValueError
        _metadata(capture)
        recovered = False
        if row.state == 'pending' and run.concurrency_generation != data['paused_generation']:
            raise ValueError
        if row.state == 'answered':
            _consumed_receipt(run, row)
            recovered = _recovered_clarification(run, row, data['paused_generation'],
                                                 recover_execution=recover_execution)
            if run.concurrency_generation != data['paused_generation'] + 1 and not recovered:
                raise ValueError
        original_versions = {source['version_id'] for source in capture['sources']}
        if sorted(original_versions) != run.source_version_ids and not (
                recovered and run.source_version_ids is not None and original_versions.issubset(run.source_version_ids)):
            raise ValueError
        return data
    except (KeyError, TypeError, AttributeError, ValueError, RecursionError, UnicodeError):
        raise ClarificationConflict('clarification_checkpoint_invalid') from None


@bind_read_service('read')
def restore_task_clarification(user, run, row, *, recover_execution=False):
    from retrieval.services import _attach_parent_context
    from .services import _still_allowed
    from .standard_context import attach_source_contexts

    data = _qa_checkpoint(run, row, recover_execution=recover_execution)
    if not _still_allowed(user, run) or row.state == 'pending' and timezone.now() >= row.expires_at:
        raise PermissionError('Clarification sources unavailable')
    try:
        sources = {source['chunk_id']: _restore_source(user, run, source)
                   for source in data['capture']['sources']}
        chunks = [sources[int(candidate['candidate_id'].split(':')[1])]
                  for candidate in data['capture']['candidates']]
        history_sources = [sources[pk] for pk in data['history_chunk_ids']]
        _attach_parent_context(user, chunks, version_ids=run_version_ids(run))
        if _parent_ids(chunks) != data['parents']:
            raise PermissionError('Clarification parents changed')
        attach_source_contexts(user, run, [*chunks, *history_sources])
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise PermissionError('Clarification sources unavailable') from error
    return deepcopy(data), chunks, history_sources


def _parent_ids(chunks):
    return {str(chunk.pk): [parent.pk for parent in getattr(chunk, 'parent_chunks', ())] for chunk in chunks}


@transaction.atomic
@bind_read_service('read')
def pause_for_task_clarification(user, run, task, tasks, effective_question, chunks, history_sources, capture,
                                 *, feedback=None, inherited=None):
    from .services import RunConflict, _authorized_run, _require_run_model, _still_allowed
    from .turn_tasks import dialogue_enabled

    question = _validate_question({'kind': 'missing_condition', 'question': task['clarification']['question'],
                                   'options': [], 'selection_min': 0, 'selection_max': 0})
    _require_run_model(run, lock=True)
    current = _authorized_run(user, run.pk, lock=True)
    if (current.status != 'running' or current.concurrency_generation != run.concurrency_generation
            or not _still_allowed(user, current)
            or ConversationClarification.objects.filter(run=current, task_id=task['task_id']).exists()):
        raise RunConflict('Clarification cannot pause this run')
    checkpoint = {'schema_version': 2, 'scope_fingerprint': _scope_fingerprint(current),
                  'paused_generation': current.concurrency_generation, 'tasks': tasks,
                  'effective_question': effective_question,
                  'history_chunk_ids': [chunk.pk for chunk in history_sources],
                  'parents': _parent_ids(chunks), 'capture': capture}
    if type(feedback) is bool:
        checkpoint['feedback'] = feedback
    if inherited:
        checkpoint['inherited'] = inherited
    if dialogue_enabled(current):
        checkpoint.update(schema_version=3, business_cursor=current.last_event_sequence)
    row = ConversationClarification(run=current, task_id=task['task_id'], expires_at=timezone.now() + _REPLY_WINDOW,
                                    checkpoint=deepcopy(checkpoint), checkpoint_sha256=_digest(checkpoint), **question)
    restore_task_clarification(user, current, row)
    return _publish_wait(user, current, row)


def verify_clarification(user, run, row):
    if row.task_id:
        restore_task_clarification(user, run, row)
    else:
        restore_clarification(user, run, row)


def _close_wait(run, *, reason):
    from .services import _cancel_locked_run, _emit, _set_status
    if reason == 'clarification_expired':
        capture = clarification_capture(run)
        _set_status(run.pk, 'failed', error_code=reason)
        _emit(run.pk, 'error', {'code': reason})
        seal_run(run.pk, capture)
    else:
        _cancel_locked_run(run, reason=reason, defer_quota=True)


@bind_read_service('read')
def pending_clarification(user, run_id):
    """A read may close invalid waiting work; it never answers or resumes it."""
    from .business_receipts import business_clarification_projection, business_hidden_tasks
    from .services import _authorized_run, _still_allowed
    if not ConversationRun.objects.filter(pk=run_id, conversation__owner_id=getattr(user, 'pk', None),
            conversation__deleted_at__isnull=True, content_retired_at__isnull=True,
            status='awaiting_input').exists():
        return None
    with transaction.atomic():
        run = _authorized_run(user, run_id, lock=True)
        if run.status != 'awaiting_input':
            return None
        row = ConversationClarification.objects.select_for_update().filter(run=run, state='pending').first()
        if row is None or row.expires_at <= timezone.now():
            _close_wait(run, reason='clarification_expired')
            return None
        if not snapshot_is_current(run.model_configuration, 'chat'):
            _close_wait(run, reason='model_changed')
            return None
        try:
            if not _still_allowed(user, run):
                raise PermissionError
            verify_clarification(user, run, row)
        except (PermissionError, ClarificationConflict):
            _close_wait(run, reason='access_revoked')
            return None
        return business_clarification_projection(_projection(row), business_hidden_tasks(user, run))


def _answer_payload(expected_revision, option_ids, text):
    if (not _positive(expected_revision) or not isinstance(option_ids, list) or len(option_ids) > 20
            or any(not isinstance(item, str) or re.fullmatch(r'version:[1-9][0-9]{0,18}', item) is None
                   for item in option_ids) or len(set(option_ids)) != len(option_ids)
            or not isinstance(text, str) or len(text) > 4000):
        raise ValueError('Invalid clarification answer')
    return {'expected_revision': expected_revision, 'option_ids': sorted(option_ids), 'text': text}


def _consumed_receipt(run, row):
    """Validate persisted consumption without reopening a completed execution."""
    try:
        payload = row.answer_payload
        if (row.state != 'answered' or not isinstance(payload, dict)
                or set(payload) != {'expected_revision', 'option_ids', 'text'}
                or _digest(_answer_payload(**payload)) != _digest(payload)
                or _digest(payload) != row.answer_sha256
                or not _positive(row.revision) or row.revision != payload['expected_revision'] + 1
                or row.answered_at is None or row.answered_at >= row.expires_at
                or _digest(row.receipt) != _digest(_receipt(run, row))
                or not ConversationMessage.objects.filter(pk=row.answer_message_id, run=run,
                    conversation_id=run.conversation_id, role='user',
                    **({'content': payload['text']} if not payload['option_ids'] else {})).exists()):
            raise ValueError
    except (ValueError, TypeError, KeyError, RecursionError, UnicodeError):
        raise ClarificationConflict('clarification_checkpoint_invalid') from None
    return deepcopy(row.receipt)


def summary_supplements(run, numbers):
    """Recheck each consumed answer before presenting it to the closing generation."""
    result = {}
    for row in run.clarification_request.filter(state='answered', task_id__in=numbers).order_by(
            'answer_message__sequence'):
        _consumed_receipt(run, row)
        if row.kind != 'missing_condition' or row.answer_payload['option_ids'] or row.task_id in result:
            raise ClarificationConflict('clarification_checkpoint_invalid')
        result[row.task_id] = row.answer_payload['text']
    return result


def clarification_reply(run, *, hidden_tasks=()):
    """The associated user message, read only after the caller's history/run guard."""
    if None in hidden_tasks:
        return None
    messages = ConversationMessage.objects.filter(run=run, conversation_id=run.conversation_id,
        role='user', clarification_answer__run=run, clarification_answer__state='answered')
    if hidden_tasks:
        messages = messages.exclude(clarification_answer__task_id__in=hidden_tasks)
    message = messages.order_by('-sequence').first()
    return message.content if message is not None else None


def _receipt(run, row):
    return {'run_id': run.pk, 'request_id': str(row.pk), 'revision': row.revision, 'status': 'queued',
            **({'task_id': row.task_id} if row.task_id else {})}


@bind_read_service('read')
def answer_clarification(user, run_id, request_id, *, expected_revision, option_ids, text):
    from operations.resource_pressure import require_resource_capacity
    from .business_receipts import business_hidden_tasks, business_task_hidden
    from .services import (
        RunConflict, _authorized_run, _emit, _reserve_resume_slot, _require_run_model, _still_allowed,
    )
    payload = _answer_payload(expected_revision, option_ids, text)
    digest = _digest(payload)
    failure, receipt = None, None
    with transaction.atomic():
        subject = get_user_model().objects.select_for_update(no_key=True).filter(pk=getattr(user, 'pk', None)).first()
        state = IdentityState.objects.select_for_update().filter(user=subject).first()
        lifecycle = ManagedLocalIdentity.objects.select_for_update().filter(user=subject).first()
        if subject is None or state is None or lifecycle is None or not current_session_matches(user):
            raise PermissionError('Run not found')
        candidate = _authorized_run(user, run_id)
        try:
            _require_run_model(candidate, lock=True)
            model_current = True
        except RunConflict:
            model_current = False
        run = _authorized_run(user, run_id, lock=True)
        row = ConversationClarification.objects.select_for_update().filter(pk=request_id, run=run).first()
        if row is None:
            raise PermissionError('Run not found')
        if row.task_id and business_task_hidden(business_hidden_tasks(user, run), row.task_id):
            raise ClarificationConflict('clarification_scope_unavailable')
        if row.state == 'answered':
            original_receipt = _consumed_receipt(run, row)
            if (_digest(row.answer_payload) == digest
                    and row.revision == expected_revision + 1 and _still_allowed(user, run)):
                return original_receipt
            raise ClarificationConflict('clarification_already_answered')
        if row.revision != expected_revision or row.state != 'pending' or run.status != 'awaiting_input':
            raise ClarificationConflict('clarification_not_pending')
        if row.expires_at <= timezone.now():
            _close_wait(run, reason='clarification_expired')
            failure = 'clarification_expired'
        elif not model_current:
            _close_wait(run, reason='model_changed')
            failure = 'model_changed'
        else:
            try:
                verify_clarification(user, run, row)
            except (PermissionError, ClarificationConflict):
                _close_wait(run, reason='access_revoked')
                failure = 'clarification_sources_unavailable'
        if failure is None:
            allowed = {item['id']: item['label'] for item in row.options}
            if (not row.selection_min <= len(payload['option_ids']) <= row.selection_max
                    or not set(payload['option_ids']) <= set(allowed)
                    or row.kind == 'missing_condition' and not text.strip()):
                raise ValueError('Answer does not satisfy clarification selection')
            require_resource_capacity('generate')
            try:
                _reserve_resume_slot(run)
            except QuotaError as error:
                raise RunConflict('Model budget unavailable') from error
            conversation = Conversation.objects.select_for_update().get(pk=run.conversation_id)
            last = conversation.messages.order_by('-sequence').values_list('sequence', flat=True).first() or 0
            content = ('选择：' + '；'.join(allowed[item] for item in payload['option_ids'])
                       if payload['option_ids'] else '')
            if text:
                content += ('\n' if content else '') + text
            message = ConversationMessage.objects.create(conversation=conversation, run=run, sequence=last + 1,
                role=ConversationMessage.Role.USER, content=content)
            row.state, row.revision = 'answered', row.revision + 1
            row.answer_payload, row.answer_sha256 = payload, digest
            row.answer_message, row.answered_at = message, timezone.now()
            receipt = _receipt(run, row)
            row.receipt = receipt
            row.save(update_fields=['state', 'revision', 'answer_payload', 'answer_sha256',
                                    'answer_message', 'answered_at', 'receipt'])
            run.status = 'queued'
            run.save(update_fields=['status'])
            if timezone.now() >= row.expires_at:
                # Roll back the entire consumption/new slot/message if the
                # deadline elapsed while the request was acquiring its locks.
                raise ClarificationConflict('clarification_expired')
            _emit(run.pk, 'clarification_answered', receipt, user=user, execution_generation=run.concurrency_generation)
            if row.task_id:
                from .continuation import clarified_progress
                if progress := clarified_progress(run, row):
                    ConversationExecution.objects.filter(run=run).update(
                        generation=run.concurrency_generation, checkpoint=progress)
    if failure is not None:
        raise ClarificationConflict(failure)
    return receipt


def expire_pending_clarifications(*, limit=100):
    """Bounded maintenance, without inventing a human/admin session."""
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError('Invalid clarification expiry bound')
    at = timezone.now()
    waiting = ConversationClarification.objects.filter(run_id=OuterRef('pk'), state='pending', expires_at__gt=at)
    ids = list(ConversationRun.objects.filter(status='awaiting_input').filter(~Exists(waiting))
               .order_by('pk').values_list('pk', flat=True)[:limit])
    expired = 0
    for run_id in ids:
        with transaction.atomic():
            candidate = ConversationRun.objects.select_related('conversation').get(pk=run_id)
            list(KnowledgeBase.objects.select_for_update().filter(pk__in=run_library_ids(candidate)).order_by('pk'))
            run = ConversationRun.objects.select_for_update().select_related('conversation').get(pk=run_id)
            if run.status != 'awaiting_input':
                continue
            row = ConversationClarification.objects.select_for_update().filter(run=run, state='pending').first()
            if row is None or row.expires_at <= at:
                _close_wait(run, reason='clarification_expired')
                expired += 1
    return expired
