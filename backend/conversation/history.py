"""有界会话历史；旧内容与续问记忆均重新核验来源。"""
import base64
import binascii
import json
import re
from datetime import datetime, timezone

from agent_runtime.turn import answer_excerpt
from django.conf import settings
from django.db.models import F, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from ingestion.models import ContentChunk
from documents.read_binding import bind_read_service
from knowledge_bases.services import visible_to

from .models import Conversation, ConversationMessage, ConversationRun, RunReplay
from .answer_generation import REFUSAL
from .replay import Unreplayable, _authorized_snapshot, _digest, _replay_source, _scope_fingerprint
from .asset_access import library_read_available, workspace_history_session
from .automatic_scope import run_library_ids, run_version_ids
from .business_receipts import (
    BUSINESS_ACTIVITY_EVENTS, BUSINESS_RECEIPT_EVENT, business_clarification_projection,
    business_content_projection, business_hidden_tasks,
)
from .run_artifacts import active_stream_prefix, build_run_artifacts_map, empty_artifacts
from .turn_tasks import answer_citations, continuation_links, dialogue_enabled, enabled as task_run_enabled, task_snapshot


# Historical compatibility for the pre-semantic router's empty retries.
_LEGACY_RETRY_TEXT = re.compile(
    r'(?:请\s*)?(?:(?:继续|接着)(?:\s*(?:回答|说|讲))?|重新\s*回答|重试)吧?\s*[。.!！?？]*')
_RETRY_INTERRUPTION_REASONS = {
    'cancelled': 'user_cancelled',
    'client_disconnected': 'client_disconnected',
}
# Only known generation failures can leave a transferable checkpoint. Scope,
# quota, identity and unknown execution failures are deliberately excluded.
RETRYABLE_GENERATION_ERRORS = frozenset({
    'model_unavailable', 'model_upstream_unavailable', 'model_incomplete_response',
    'model_invalid_response', 'invalid_model_response', 'answer_calculation_invalid',
})
_NO_PREVIOUS_QUESTION = '这段对话里没有可回顾的上一条提问。把你想接着聊的问题发给我就可以继续。'


def _retry_scope(run):
    selection = run.scope_snapshot.get('selection', {})
    # A group's first turn has all ∩ group, and later turns have group ∩ all.
    definitions = {json.dumps(definition, sort_keys=True)
                   for key in ('base_definition', 'request_definition')
                   if (definition := selection.get(key)) and definition['mode'] != 'all'}
    return selection.get('project_id'), definitions


def _scope(user, knowledge_base_id):
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        if knowledge_base_id is None:
            if not workspace_history_session(user):
                raise PermissionError('Conversation not found')
            return
        if (type(knowledge_base_id) is not int or knowledge_base_id < 1
                or not workspace_history_session(user)
                or not (Conversation.objects.filter(owner=user, knowledge_base_id=knowledge_base_id,
                                                    deleted_at__isnull=True).exists()
                        or library_read_available(user, knowledge_base_id))):
            raise PermissionError('Conversation not found')
        return
    if (type(knowledge_base_id) is not int or knowledge_base_id < 1
            or not visible_to(user, 'read').filter(pk=knowledge_base_id).exists()):
        raise PermissionError('Conversation not found')


def _page(query, before):
    if before is not None:
        if type(before) is not int or before < 1:
            raise ValueError('Invalid history cursor')
        query = query.filter(pk__lt=before)
    rows = list(query.order_by('-pk')[:21])
    return rows[:20], rows[19].pk if len(rows) > 20 else None


def conversation_list(user, knowledge_base_id=None, *, before=None):
    _scope(user, knowledge_base_id)
    query = Conversation.objects.filter(owner=user, deleted_at__isnull=True)
    if knowledge_base_id is not None:
        query = query.filter(knowledge_base_id=knowledge_base_id)
    rows, cursor = _page(query, before)
    # Titles derived from old questions may disclose withdrawn evidence.
    result = [{'id': row.pk, 'created_at': row.created_at.isoformat()} for row in rows]
    _scope(user, knowledge_base_id)
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        current_ids = set(query.filter(pk__in=[row['id'] for row in result]).values_list('pk', flat=True))
        result = [row for row in result if row['id'] in current_ids]
    return {'results': result, 'next_before': cursor}


def _sidebar_cursor(cursor):
    if cursor is None:
        return None

    def unique(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError('Duplicate cursor field')
        return fields

    try:
        if (type(cursor) is not str or not cursor or len(cursor) > 256
                or re.fullmatch(r'[A-Za-z0-9_-]+={0,2}', cursor) is None):
            raise ValueError('Invalid cursor encoding')
        raw = base64.b64decode(cursor + '=' * (-len(cursor) % 4), altchars=b'-_', validate=True)
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=unique)
        if (type(value) is not dict or set(value) != {'v', 'at', 'id'}
                or type(value['v']) is not int or value['v'] != 1
                or type(value['id']) is not int or not 0 < value['id'] < 2**63
                or type(value['at']) is not str):
            raise ValueError('Invalid cursor fields')
        # Exact scalar types also reject JSON NaN/Infinity in this flat schema.
        at = datetime.fromisoformat(value['at'])
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValueError('Cursor timezone required')
        return at.astimezone(timezone.utc), value['id']
    except (binascii.Error, ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError('Invalid history cursor') from None


def _sidebar_group(row):
    """The project group a chat belongs to, shown as its sidebar section; plain chats have none."""
    from documents.models import WorkspaceGroup
    definition = row.scope_definition
    if not isinstance(definition, dict) or definition.get('mode') != 'group':
        return None
    group = WorkspaceGroup.objects.filter(pk=definition.get('group_id'), active=True).values('pk', 'name').first()
    return {'id': group['pk'], 'name': group['name']} if group else None


def conversation_sidebar(user, *, cursor=None, project_id=None):
    """Read-only, owner-scoped recent conversations; no generation or title cache."""
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) is not True:
        raise ValueError('Sidebar requires workspace mode')
    _scope(user, None)
    position = _sidebar_cursor(cursor)
    latest = ConversationRun.objects.filter(conversation_id=OuterRef('pk')).order_by('-created_at', '-pk')
    first = ConversationRun.objects.filter(conversation_id=OuterRef('pk'),
        content_retired_at__isnull=True).order_by('created_at', 'pk')
    query = Conversation.objects.filter(owner=user, deleted_at__isnull=True).annotate(
        sidebar_activity=Coalesce(Subquery(latest.values('created_at')[:1]), F('created_at')),
        sidebar_question=Subquery(first.values('question')[:1]),
        sidebar_run_id=Subquery(latest.values('pk')[:1]),
        sidebar_run_status=Subquery(latest.values('status')[:1]))
    if project_id is not None:
        if type(project_id) is not int or not 0 < project_id < 2**63:
            raise ValueError('Invalid conversation project')
        query = query.filter(conversation_project_id=project_id, knowledge_base__isnull=True)
    if position is not None:
        at, before_id = position
        query = query.filter(Q(sidebar_activity__lt=at) | Q(sidebar_activity=at, pk__lt=before_id))
    rows = list(query.order_by('-sidebar_activity', '-pk')[:21])
    page = rows[:20]
    result = []
    for row in page:
        title = ' '.join((row.sidebar_question or '').split())
        result.append({'id': row.pk,
            'title': (title[:40] + ('…' if len(title) > 40 else '')) if title else '新对话',
            'created_at': row.created_at.isoformat(), 'last_activity_at': row.sidebar_activity.isoformat(),
            'latest_run': {'id': row.sidebar_run_id, 'status': row.sidebar_run_status}
                if row.sidebar_run_id is not None else None})
        group = _sidebar_group(row)
        if group is not None:
            result[-1]['group'] = group
    _scope(user, None)
    ids = {row.pk for row in page}
    current = Conversation.objects.filter(owner=user, pk__in=ids, deleted_at__isnull=True)
    if project_id is not None:
        current = current.filter(conversation_project_id=project_id, knowledge_base__isnull=True)
    current_ids = set(current.values_list('pk', flat=True))
    if current_ids != ids:
        raise PermissionError('Conversation not found')
    next_cursor = None
    if len(rows) > 20:
        last = page[-1]
        payload = json.dumps({'v': 1, 'at': last.sidebar_activity.isoformat(), 'id': last.pk},
                            separators=(',', ':')).encode('utf-8')
        next_cursor = base64.urlsafe_b64encode(payload).decode('ascii').rstrip('=')
    return {'results': result, 'next_cursor': next_cursor}


HISTORY_SOURCE_CACHE_SECONDS = 3600


def _visible_versions(user):
    from documents.workspace import visible_file_versions
    return sorted(visible_file_versions(user, purpose='browse').values_list('pk', 'status'))


def _browse_citations(user, run):
    """Reuses the last source check while the user's visible files and the run are unchanged;
    any added, removed, hidden or withdrawn file gives a new key and a full re-check."""
    from django.core.cache import cache
    stamp = _digest([user.pk, run.pk, str(getattr(run, 'created_at', '')), run.status, str(run.content_retired_at),
                    run.citations, _visible_versions(user)])
    key = f'mra:history-sources:{user.pk}:{run.pk}:{stamp}'
    result = cache.get(key)
    if result is None:
        result = _check_citations(user, run)
        cache.set(key, result, HISTORY_SOURCE_CACHE_SECONDS)
    return result


def _check_citations(user, run):
    from documents.evidence_preview import preview_locator
    from documents.workspace import visible_file_versions
    if task_run_enabled(run) and run.status in {'awaiting_input', 'queued', 'running'}:
        from .services import _check_status_citations, _still_allowed
        try:
            if not _still_allowed(user, run):
                raise PermissionError
            _check_status_citations(run, run.citations)
        except PermissionError:
            return [{'source_available': False} for _ in run.citations]
        versions = set(visible_file_versions(user, purpose='browse').filter(pk__in=[
            item['version_id'] for item in run.citations if item.get('kind') != 'web'
        ]).values_list('pk', flat=True))
        return [({**item, 'source_available': True}
                 if item.get('kind') == 'web' or item['version_id'] in versions else {'source_available': False})
                for item in run.citations]
    snapshot = RunReplay.objects.filter(run=run).first()
    try:
        valid = (snapshot is not None and isinstance(snapshot.sources, list)
                 and snapshot.sha256 == _digest([snapshot.manifest, snapshot.sources, snapshot.limitations])
                 and snapshot.manifest.get('scope_fingerprint') == _scope_fingerprint(run))
    except (ValueError, TypeError, RecursionError, Unreplayable):
        valid = False
    sources = {f"evidence:{source['chunk_id']}": source for source in snapshot.sources
               if isinstance(source, dict) and type(source.get('chunk_id')) is int} if valid else {}
    result = []
    for citation in run.citations:
        if isinstance(citation, dict) and citation.get('kind') == 'web':
            result.append({**citation, 'source_available': True})  # a public page, shown as a link
            continue
        unavailable = {'source_available': False}
        source = sources.get(citation.get('chunk_id')) if isinstance(citation, dict) else None
        try:
            if source is None or source['version_id'] != citation.get('version_id'):
                raise Unreplayable('source_unavailable')
            chunk = _replay_source(user, run, source, purpose='browse')
            if (chunk.chunk_id != citation.get('source_chunk_id')
                    or chunk.parse_artifact_id != citation.get('parse_artifact_id')
                    or _digest(preview_locator(chunk)) != _digest(citation.get('locator'))):
                raise Unreplayable('source_changed')
            if not visible_file_versions(user, purpose='browse').filter(pk=chunk.version_id).exists():
                raise Unreplayable('source_unavailable')
            result.append({**citation, 'source_available': True})
        except (PermissionError, Unreplayable, KeyError, TypeError, ValueError):
            result.append(unavailable)
    return result


def _task_history(run, citations):
    """Use the same current browse verdicts, preserving each task's binding."""
    projection = {}
    for original, current in zip(run.citations, citations):
        if isinstance(original, dict) and type(original.get('task_id')) is int:
            source = {key: value for key, value in original.items() if key != 'task_id'}
            projection[(original['task_id'], _digest(source))] = {
                key: value for key, value in current.items() if key != 'task_id'}
    tasks = []
    for task in task_snapshot(run, through=run.last_event_sequence):
        item = dict(task)
        if 'citations' in item:
            item['citations'] = [projection.get((task['task_id'], _digest(citation)),
                {'source_available': False}) for citation in item['citations']]
        tasks.append(item)
    return tasks


def _turn(user, run, *, visible_runs=None):
    parent = Conversation.objects.filter(pk=run.conversation_id, owner=user, deleted_at__isnull=True)
    if not parent.exists():
        raise PermissionError('Conversation not found')
    pending, reply_content = None, None
    if run.status == 'awaiting_input':
        from .clarification import pending_clarification
        pending = pending_clarification(user, run.pk)
    available = False
    if run.status == ConversationRun.Status.COMPLETED and run.content_retired_at is None:
        try:
            _authorized_snapshot(user, run.pk)
            available = True
        except (PermissionError, Unreplayable):
            pass
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        current = ConversationRun.objects.select_related('conversation').filter(
            pk=run.pk, conversation__owner=user, conversation__deleted_at__isnull=True).first()
        answer_visible = (current is not None and current.content_retired_at is None
                          and workspace_history_session(user))
        answer = ''
        citations = []
        if answer_visible:
            if current.status in {'completed', 'queued', 'running', 'awaiting_input'}:
                answer = current.answer
            elif current.status in {ConversationRun.Status.CANCELLED, ConversationRun.Status.FAILED}:
                from .services import _partial_run_answer
                answer = _partial_run_answer(current)
            citations = (_check_citations(user, current) if task_run_enabled(current)
                         else _browse_citations(user, current))
            if (not workspace_history_session(user) or not ConversationRun.objects.filter(
                    pk=current.pk, conversation__owner=user, conversation__deleted_at__isnull=True,
                    content_retired_at__isnull=True).exists()):
                answer_visible = False
                answer, citations = '', []
        if not parent.exists():
            raise PermissionError('Conversation not found')
        tasks = _task_history(current, citations) if answer_visible and current else []
        denied = business_hidden_tasks(user, current) if answer_visible and current else set()
        if answer_visible:
            from .clarification import clarification_reply
            reply_content = clarification_reply(current, hidden_tasks=denied)
        if denied:
            # Keep the task identity on a redacted source placeholder, so
            # permission to view a different task can still preserve its row.
            citations = [{**item, 'task_id': source.get('task_id')}
                         for source, item in zip(current.citations, citations)]
            answer, citations, tasks = business_content_projection(answer, citations, tasks, denied)
            pending = business_clarification_projection(pending, denied)
        if visible_runs is not None and answer_visible:
            visible_runs.append(current)
        return {'id': run.pk, 'status': current.status if current else run.status, 'scope_mode': run.scope_mode,
                'available': available, 'answer_visible': bool(answer_visible),
                'error_code': current.error_code if answer_visible else '',
                'created_at': run.created_at.isoformat(),
                'question': current.question if answer_visible else '',
                'answer': answer, 'citations': answer_citations(citations, tasks),
                'last_event_sequence': (current or run).last_event_sequence,
                'pending_clarification': pending if current and current.status == 'awaiting_input' else None,
                'clarification_reply': reply_content if answer_visible else None,
                'tasks': tasks}
    if not parent.exists():
        raise PermissionError('Conversation not found')
    if visible_runs is not None and available:
        visible_runs.append(run)
    answer, citations, tasks = business_content_projection(
        run.answer if available else '', run.citations if available else [],
        task_snapshot(run, through=run.last_event_sequence) if available else [],
        business_hidden_tasks(user, run) if available else set())
    return {'id': run.pk, 'status': run.status, 'available': available, 'scope_mode': run.scope_mode,
            'created_at': run.created_at.isoformat(),
            'question': run.question if available else '',
            'answer': answer, 'last_event_sequence': run.last_event_sequence,
            'citations': answer_citations(citations, tasks), 'tasks': tasks}


def conversation_history(user, conversation_id, *, knowledge_base_id=None, before=None, include_activities=False):
    _scope(user, knowledge_base_id)
    query = Conversation.objects.filter(pk=conversation_id, owner=user, deleted_at__isnull=True)
    if knowledge_base_id is not None:
        query = query.filter(knowledge_base_id=knowledge_base_id)
    conversation = query.first()
    if conversation is None:
        raise PermissionError('Conversation not found')
    rows, cursor = _page(conversation.runs.select_related('conversation'), before)
    visible_runs = []
    result = [_turn(user, row, visible_runs=visible_runs) for row in rows]
    artifacts = build_run_artifacts_map(user, visible_runs,
        available_ids={turn['id'] for turn in result if turn['available']},
        include_activities=include_activities)
    visible = {run.pk: run for run in visible_runs}
    links = continuation_links(visible_runs)
    for turn in result:
        run = visible.get(turn['id'])
        turn.update(links.get(turn['id'], {}))
        turn['artifacts'] = artifacts.get(turn['id'], empty_artifacts(include_activities=include_activities))
        turn['stream_prefix'] = active_stream_prefix(user, run, turn['tasks']) if run else None
    _scope(user, knowledge_base_id)
    if (getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False)
            and not query.exists()):
        raise PermissionError('Conversation not found')
    return {'id': conversation.pk, 'knowledge_base_id': conversation.knowledge_base_id,
            'results': result, 'next_before': cursor}


@bind_read_service('read')
def recall_previous_question(user, run):
    """Render a recap selected by the semantic router from the owner's stored text."""
    if not getattr(user, 'is_authenticated', False) or not getattr(user, 'is_active', False):
        raise PermissionError('Conversation not found')
    owned = ConversationRun.objects.filter(conversation_id=run.conversation_id, conversation__owner=user,
        conversation__deleted_at__isnull=True)
    current = owned.filter(pk=run.pk, content_retired_at__isnull=True)
    if not current.exists():
        raise PermissionError('Conversation not found')
    knowledge_base_id = run.conversation.knowledge_base_id
    _scope(user, knowledge_base_id)
    previous = owned.filter(pk__lt=run.pk).order_by('-pk').values('pk', 'content_retired_at', 'question').first()
    if not previous or previous['content_retired_at'] is not None or not previous['question'].strip():
        return _NO_PREVIOUS_QUESTION
    if not getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        try:
            _authorized_snapshot(user, previous['pk'])
        except (PermissionError, Unreplayable):
            return _NO_PREVIOUS_QUESTION
    _scope(user, knowledge_base_id)
    if not current.exists():
        raise PermissionError('Conversation not found')
    if not owned.filter(pk=previous['pk'], content_retired_at__isnull=True, question=previous['question']).exists():
        return _NO_PREVIOUS_QUESTION
    return f"你上一条提问是：\n\n「{previous['question']}」"


def _retry_interrupted(run):
    if run.status == ConversationRun.Status.FAILED:
        from .models import ConversationExecution

        return run.error_code in RETRYABLE_GENERATION_ERRORS and ConversationExecution.objects.filter(
            run=run, generation=run.concurrency_generation, checkpoint__has_key='stopped_turn').exists()
    if run.status != ConversationRun.Status.CANCELLED:
        return False
    reason = _RETRY_INTERRUPTION_REASONS.get(run.error_code)
    return reason is not None and run.events.filter(sequence__lte=run.last_event_sequence,
        event_type='cancelled', payload__reason=reason).exists()


def _replacement_goal(previous):
    """Only a completed single task whose changed goal is exactly the user's reply."""
    if previous.status != ConversationRun.Status.COMPLETED:
        return None
    answered = previous.clarification_request.filter(
        task_id=1, state='answered', answer_message__run=previous,
        answer_message__role=ConversationMessage.Role.USER,
        checkpoint__tasks__1__isnull=True,
    ).values_list('answer_message__content', 'checkpoint__tasks__0__question').first()
    if not answered:
        return None
    text, original = answered
    if (isinstance(text, str) and text.strip() and original and original != text
            and previous.events.filter(sequence__lte=previous.last_event_sequence, event_type='task',
                                       payload__task_id=1, payload__status='completed', payload__question=text).exists()):
        return text
    return None


@bind_read_service('read')
def continuation_target(user, run):
    """Read the effective user request for semantic continuation within this scope."""
    from . import evidence_reuse, history_lookup
    if (run.task_kind != ConversationRun.TaskKind.QA or not getattr(user, 'is_authenticated', False)
            or not getattr(user, 'is_active', False)):
        return None
    scope = _retry_scope(run)
    owned = ConversationRun.objects.filter(
        conversation_id=run.conversation_id, conversation__owner=user,
        conversation__deleted_at__isnull=True, pk__lt=run.pk,
    )

    def same_scope(previous):
        return (previous.content_retired_at is None and previous.task_kind == run.task_kind
                and (not previous.looked_up or evidence_reuse.local_endpoint(run.model_configuration.get('endpoint', '')))
                and previous.scope_mode == run.scope_mode and previous.temporal_mode == run.temporal_mode
                and previous.query_as_of == run.query_as_of
                and previous.applicability_context == run.applicability_context
                and _retry_scope(previous) == scope)

    for previous in history_lookup.with_lookups(owned.order_by('-pk'))[:4]:
        if not same_scope(previous):
            return None
        if previous.status == ConversationRun.Status.CANCELLED and not _retry_interrupted(previous):
            return None
        if previous.status not in (ConversationRun.Status.COMPLETED, ConversationRun.Status.CANCELLED,
                                    ConversationRun.Status.FAILED):
            return None
        context = previous.events.filter(sequence__lte=previous.last_event_sequence,
            event_type='conversation_context').order_by('-sequence').values_list('payload', flat=True).first()
        if context == {'action': 'recall_previous_question'}:
            continue
        replacement = _replacement_goal(previous)
        if previous.looked_up and not replacement and context is None:
            try:
                selected = history_lookup.restore(user, previous, required=True)
            except PermissionError:
                return None
            if selected.action not in ('redo', 'adapt'):
                continue
            replacement = selected.goal(previous.question)
        if context is not None and not replacement:
            if (not isinstance(context, dict) or set(context) != {'action', 'anchor_run_id'}
                    or context['action'] != 'continue_previous' or type(context['anchor_run_id']) is not int
                    or not 0 < context['anchor_run_id'] < previous.pk):
                return None
            previous = history_lookup.with_lookups(owned.filter(pk=context['anchor_run_id'])).first()
            if previous is None or not same_scope(previous):
                return None
            replacement = _replacement_goal(previous)
            if previous.looked_up and not replacement:
                try:
                    selected = history_lookup.restore(user, previous, required=True)
                except PermissionError:
                    return None
                if selected.action not in ('redo', 'adapt'):
                    return None
                replacement = selected.goal(previous.question)
        elif (previous.status == ConversationRun.Status.COMPLETED and previous.answer == REFUSAL
              and not previous.citations
              and (previous.scope_snapshot.get('routing') or {}).get('prompt_version') == 'workspace-route/v1'
              and _LEGACY_RETRY_TEXT.fullmatch(previous.question.strip())):
            continue
        if previous.status == ConversationRun.Status.COMPLETED:
            try:
                _authorized_snapshot(user, previous.pk)
            except (PermissionError, Unreplayable):
                return None
        elif not _retry_interrupted(previous):
            return None
        _scope(user, run.conversation.knowledge_base_id)
        if previous.question.strip() and owned.filter(pk=previous.pk, content_retired_at__isnull=True,
                                                       question=previous.question).exists():
            return previous.pk, replacement or previous.question
        return None
    return None


class _HistoryTurn(dict):
    """Only the visible question, answer and user supplements serialize into a prompt."""
    def __init__(self, content, run_id, snapshot, *, requires_live_check=False):
        super().__init__(content)
        self.history_identity = (run_id, snapshot.sha256)
        self.requires_live_check = requires_live_check
        # A replay also guards inherited sources and parent context. Neither
        # counts as a document returned by this particular turn.
        matches = {f"evidence:{row['chunk_id']}": row['chunk_id']
                   for row in snapshot.sources if 'retrieval' in row}
        citations = snapshot.manifest.get('citations', ())
        # A follow-up about a numbered source must target the actual citation,
        # not a different hit from the same search. Uncited turns can still
        # reuse their own original retrieval order.
        order = citations or snapshot.manifest.get('candidates', ())
        self.primary_ids = tuple(dict.fromkeys(matches[item['candidate_id']] for item in order
                                               if item['candidate_id'] in matches))


def reuse_sources(task, active_memory, sources):
    """Resolve a bound turn only within the already authorized, restored source set."""
    if 'context_digest' not in task:
        return sources
    if len(active_memory) != 1:
        return []
    eligible = getattr(active_memory[0], 'primary_ids', ())
    by_id = {chunk.pk: chunk for chunk in sources}
    if any(pk not in by_id for pk in eligible):
        return []
    return [by_id[pk] for pk in eligible]


def _memory_turn(content, remaining, *, latest):
    """Keep the last request intact when its answer no longer fits the input window."""
    def size(turn):
        return len(json.dumps(turn, ensure_ascii=False))

    used = size(content)
    if used <= remaining:
        return content, used
    if not latest:
        return None
    room = remaining - size({**content, 'answer': ''})
    if room < 0:
        return None
    answer = content['answer']
    while room > 0:
        excerpt = answer_excerpt(answer, room)
        if not excerpt:
            return None
        shortened = {**content, 'answer': excerpt}
        used = size(shortened)
        if used <= remaining:
            return shortened, used
        room -= max(used - remaining, room // 16)
    return None


@bind_read_service('read')
def continuation_memory(user, run, *, before_routing=False):
    """模型输入保留最近四轮，长答保留原问、要点节选及首尾。来源失效时整轮丢弃。"""
    from .continuation import resumed_supplements
    from . import evidence_reuse, history_lookup

    parent = Conversation.objects.filter(pk=run.conversation_id, owner=user, deleted_at__isnull=True)
    if not parent.exists():
        raise PermissionError('Conversation not found')
    turns = []
    sources = {}
    remaining = 6000
    library_ids = run_library_ids(run, require_selected=not before_routing)
    version_ids = run_version_ids(run)
    recent = list(history_lookup.with_lookups(run.conversation.runs.filter(
        pk__lt=run.pk, status=ConversationRun.Status.COMPLETED)).order_by('-pk')[:4])
    links = continuation_links(recent)
    for previous in recent:
        if previous.status != ConversationRun.Status.COMPLETED:
            continue
        if previous.looked_up and not evidence_reuse.local_endpoint(run.model_configuration.get('endpoint', '')):
            continue
        # Different temporal scopes must not silently donate old conclusions.
        if previous.temporal_mode != run.temporal_mode or previous.query_as_of != run.query_as_of:
            continue
        if previous.applicability_context != run.applicability_context:
            break
        if previous.scope_mode != run.scope_mode or _retry_scope(previous) != _retry_scope(run):
            break
        try:
            snapshot = _authorized_snapshot(user, previous.pk)
        except (PermissionError, Unreplayable):
            break
        if version_ids is not None and any(source['version_id'] not in version_ids for source in snapshot.sources):
            continue
        source_rows = list(ContentChunk.objects.select_related('version__document').filter(
            pk__in=[source['chunk_id'] for source in snapshot.sources]))
        if any(chunk.version.document.knowledge_base_id not in library_ids for chunk in source_rows):
            continue
        if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
            try:
                _authorized_snapshot(user, previous.pk)
            except (PermissionError, Unreplayable):
                continue
        # A resumed turn records the old selector and any live refresh rather
        # than issuing another tool event for already completed work. Never
        # allow that data to re-enter a later prompt as ordinary prose.
        hidden = business_hidden_tasks(user, previous) if dialogue_enabled(previous) else set()
        business_answer = bool(hidden) or dialogue_enabled(previous) and previous.events.filter(
            Q(event_type=BUSINESS_RECEIPT_EVENT)
            | Q(event_type__in=BUSINESS_ACTIVITY_EVENTS, payload__status='ok')).exists()
        goal = previous.question
        supplements = []
        if previous.looked_up:
            try:
                selected = history_lookup.restore(user, previous, required=True)
            except PermissionError:
                continue
            goal = selected.goal(previous.question)
        if anchor := links.get(previous.pk):
            original = continuation_target(user, previous)
            if not original or original[0] != anchor['anchor_run_id']:
                continue
            # Only the internal history uses the effective goal. History UI
            # and verbatim recall still show exactly what the user sent.
            goal = original[1]
            if None not in hidden:
                try:
                    supplements = resumed_supplements(user, previous, original, hidden)
                except PermissionError:
                    continue
        content = {'question': goal,
                   'answer': ('上轮使用过实时业务工具，当前问题需要时重新按权限查询。'
                              if business_answer else previous.answer)}
        if None not in hidden:
            replies = previous.messages.filter(role=ConversationMessage.Role.USER,
                clarification_answer__run=previous, clarification_answer__state='answered')
            if hidden:
                replies = replies.exclude(clarification_answer__task_id__in=hidden)
            supplements.extend(replies.order_by('sequence').values_list('content', flat=True))
        replacement = _replacement_goal(previous) if supplements else None
        if replacement and supplements == [replacement]:
            content['question'] = replacement
        elif supplements:
            content['user_supplements'] = [item[:1000] for item in supplements]
        projected = _memory_turn(content, remaining, latest=not turns)
        if projected is None:
            break
        content, size = projected
        remaining -= size
        turns.append(_HistoryTurn(content, previous.pk, snapshot, requires_live_check=business_answer))
        for chunk in source_rows:
            if context := previous.standard_source_contexts.get(str(chunk.version_id)):
                chunk.standard_context = context
            sources[chunk.pk] = chunk
    if run.scope_mode == 'auto':
        from .asset_access import run_content_available
        if not run_content_available(user, run, allow_pending=True):
            raise PermissionError('Conversation not found')
    else:
        _scope(user, run.conversation.knowledge_base_id)
    if not parent.exists():
        raise PermissionError('Conversation not found')
    return list(reversed(turns)), list(sources.values())


def delete_conversation(user, conversation_id):
    from django.contrib.auth import get_user_model
    from django.db import transaction
    from django.utils.timezone import now
    from documents.models import WorkspaceEvent
    from identity.models import IdentityState, ManagedLocalIdentity
    from .asset_access import current_session_matches
    from .services import RunConflict

    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) is not True:
        raise ValueError('Deletion requires workspace mode')
    if type(conversation_id) is not int or not 0 < conversation_id < 2**63:
        raise PermissionError('Conversation not found')
    _scope(user, None)
    if not current_session_matches(user):
        raise PermissionError('Conversation not found')
    with transaction.atomic():
        subject = get_user_model().objects.select_for_update(no_key=True).filter(pk=user.pk).first()
        state = IdentityState.objects.select_for_update().filter(user_id=user.pk).first()
        lifecycle = ManagedLocalIdentity.objects.select_for_update().filter(user_id=user.pk).first()
        if (subject is None or not subject.is_active or state is None or lifecycle is None
                or state.revision != user._identity_revision or lifecycle.revision != user._mfa_revision
                or not current_session_matches(user)):
            raise PermissionError('Conversation not found')
        _scope(user, None)
        conversation = Conversation.objects.select_for_update().filter(
            pk=conversation_id, owner=subject).first()
        if conversation is None:
            raise PermissionError('Conversation not found')
        deleted_at = conversation.deleted_at
        if deleted_at is None:
            if conversation.runs.filter(status__in=('queued', 'running', 'awaiting_input')).exists():
                raise RunConflict('请先停止生成，再删除')
            deleted_at = now()
            if Conversation.objects.filter(pk=conversation.pk, owner=subject,
                    deleted_at__isnull=True).update(deleted_at=deleted_at) != 1:
                raise PermissionError('Conversation not found')
            WorkspaceEvent.objects.create(actor=user, action='conversation_delete',
                target_type='conversation', target_id=conversation.pk, revision=1,
                result='allowed', group=None, version=None, details={})
        _scope(user, None)
        if (not current_session_matches(user) or not Conversation.objects.filter(
                pk=conversation.pk, owner=subject, deleted_at=deleted_at).exists()):
            raise PermissionError('Conversation not found')
