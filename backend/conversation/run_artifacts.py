"""Owner-scoped projections of persisted conversation events."""

from collections import defaultdict, deque
from time import monotonic

from django.db.models import Q

from agents.conversation_compare import CLASSIFICATIONS, render_comparison
from agents.conversation_trace import STEP_RESULTS
from documents.read_binding import bind_read_service

from .business_receipts import (
    BUSINESS_ACTIVITY_EVENTS, business_activity_visible, business_hidden_tasks, business_task_hidden, report_activity,
)
from .models import StreamEvent
from .replay import Unreplayable, _authorized_snapshot
from .turn_tasks import MAX_TASKS


REASONING_EVENT_BYTES = 16_384
# Older turns may load details on expansion. Current turns and individual
# /artifacts/ requests must always return all authorized reasoning.
REASONING_PAGE_BYTES = 262_144
REASONING_BATCH_SECONDS = .12
ACTIVITIES_PER_GROUP = 40
REVOKED_CODES = {'access_revoked', 'cancelled_or_access_revoked', 'identity_disabled', 'source_deleted'}
STEP_IDS = {'intent', 'scope_resolution', 'web_search', 'retrieval', 'evidence_validation', 'answer_generation'}


def empty_artifacts(*, include_activities=False):
    result: dict[str, object] = {'steps': [], 'comparison': None, 'reasoning_deferred': False}
    if include_activities:
        result['activities'] = []
    return result


def _bounded_int(value, minimum=0, maximum=2**53 - 1):
    return type(value) is int and minimum <= value <= maximum


def _step_key(payload):
    if (not isinstance(payload, dict) or not isinstance(payload.get('step_id'), str)
            or payload['step_id'] not in STEP_IDS
            or 'task_id' in payload and not _bounded_int(payload['task_id'], 1, MAX_TASKS)):
        return None
    return payload.get('task_id', 0), payload['step_id']


def _valid_step(payload):
    status = payload.get('status')
    keys = {'step_id', 'status', 'elapsed_ms'}
    if 'task_id' in payload:
        keys.add('task_id')
    if 'result' in payload:
        keys.add('result')
        result = payload['result']
        if (status != 'completed' or not isinstance(result, str)
                or result not in STEP_RESULTS.get(payload['step_id'], ())):
            return False
    duration = payload.get('elapsed_ms')
    return (set(payload) == keys and (status == 'started' and type(duration) is int and duration == 0
            or status == 'completed' and _bounded_int(duration)))


def _comparison_bound(payload, run):
    """Match quotes and locators to the original, reauthorized comparison citations."""
    if (not isinstance(payload, dict)
            or set(payload) != {'schema_version', 'coverage', 'status', 'rows', 'message'}
            or type(payload['schema_version']) is not int or payload['schema_version'] != 1
            or payload['coverage'] != 'retrieved_excerpt_only' or not isinstance(payload['message'], str)
            or len(payload['message']) > 1000 or not isinstance(payload['rows'], list)):
        return False
    rows = payload['rows']
    if payload['status'] != 'completed':
        return (payload['status'] in ('insufficient_evidence', 'needs_clarification') and not rows
                and render_comparison(payload) == run.answer)
    if not rows:
        return False
    citations = {item['chunk_id']: item for item in run.citations if isinstance(item, dict)
                 and isinstance(item.get('chunk_id'), str)}
    # Index once per bound source so checking every row stays linear in long comparisons.
    claims = {key: set(values) for key, item in citations.items()
              if isinstance(values := item.get('supported_claims'), list)
              and all(isinstance(value, str) for value in values)}
    versions: dict[str, set[int]] = {'left': set(), 'right': set()}
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {'item', 'classification', 'left', 'right', 'note'}
                or not isinstance(row['item'], str) or not row['item'].strip()
                or not isinstance(row['classification'], str) or row['classification'] not in CLASSIFICATIONS
                or not isinstance(row['note'], str)):
            return False
        count = 0
        for side, found in versions.items():
            source = row[side]
            if source is None:
                continue
            if (not isinstance(source, dict) or set(source) != {'evidence_id', 'version_id', 'quote', 'locator'}
                    or not isinstance(source['evidence_id'], str) or not _bounded_int(source['version_id'], 1)
                    or not isinstance(source['quote'], str) or not source['quote'].strip()
                    or not isinstance(source['locator'], dict)):
                return False
            citation = citations.get(source['evidence_id'])
            if (citation is None or source['version_id'] != citation.get('version_id')
                    or source['locator'] != citation.get('locator')
                    or source['quote'] not in claims.get(source['evidence_id'], ())):
                return False
            found.add(source['version_id'])
            count += 1
        if ((row['classification'] in {'same', 'different'} and count != 2)
                or (row['classification'] == 'one_sided' and count != 1)):
            return False
    left, right = versions.values()
    return len(left) <= 1 and len(right) <= 1 and not left & right and render_comparison(payload) == run.answer


def _business_activity(kind, payload, sequence):
    # Match the live TypeScript converters so restoring a cursor yields the
    # same row IDs and display without exposing a second event protocol.
    task_id, tool, status = payload['task_id'], payload['tool'], payload['status']
    activity = {'kind': 'mcp', 'role': 'mcp', 'task_id': task_id, 'tool_name': tool}
    if kind == 'business_refresh':
        activity.update(
            action_id=f'br:{task_id}:{sequence}', parent_action_id=f"task:{payload['source_task_id']}",
            label=f'续查关联业务 {tool}', detail='已复核关联状态' if status == 'ok' else '关联状态已变更或受限',
            status='completed' if status == 'ok' else 'degraded')
        return activity

    details = {
        'ok': ('completed', '已获取授权回执'),
        'no_record': ('degraded', '未查询到对应记录'),
        'unavailable': ('degraded', '当前服务不可用或未接入'),
        'denied': ('failed', '当前权限不允许访问'),
        'error': ('failed', '业务查询未完成'),
    }
    display_status, detail = details[status]
    activity.update(action_id=f'bt:{task_id}:{sequence}', label=f'调用业务工具 {tool}',
                    detail=detail, status=display_status)
    if 'parent_sequence' in payload:
        activity['parent_action_id'] = f"bt:{task_id}:{payload['parent_sequence']}"
    return activity


@bind_read_service('read')
def build_run_artifacts_map(user, runs, *, available_ids=None, include_activities=False):
    """Read only timeline events in one batch, at each caller's committed cursor."""
    from .services import _still_allowed

    runs = [run for run in runs if run.conversation.owner_id == user.pk
            and run.conversation.deleted_at is None and run.content_retired_at is None
            and run.error_code not in REVOKED_CODES]
    if not runs:
        return {}
    through = Q(pk__in=[])
    for run in runs:
        through |= Q(run_id=run.pk, sequence__lte=run.last_event_sequence)
    events = defaultdict(list)
    event_kinds = ('step', 'reasoning', 'comparison')
    if include_activities:
        event_kinds += (*BUSINESS_ACTIVITY_EVENTS, 'milestone')
    for run_id, sequence, kind, payload in StreamEvent.objects.filter(
            through, Q(event_type__in=event_kinds) | Q(event_type='task', payload__restart=True),
            run__conversation__owner_id=user.pk, run__conversation__deleted_at__isnull=True,
            run__content_retired_at__isnull=True).exclude(run__error_code__in=REVOKED_CODES).order_by(
            'run_id', 'sequence').values_list('run_id', 'sequence', 'event_type', 'payload').iterator():
        events[run_id].append((sequence, kind, payload))

    result = {}
    remaining = REASONING_PAGE_BYTES
    for index, run in enumerate(runs):
        artifacts = result[run.pk] = empty_artifacts(include_activities=include_activities)
        steps: dict[tuple[int, str], dict] = {}
        reasoning: dict[tuple[int, str], list[str]] = defaultdict(list)
        reasoning_done: dict[tuple[int, str], int] = {}
        business_events = []
        comparison, size = None, 0
        for sequence, kind, payload in events[run.pk]:
            if kind in BUSINESS_ACTIVITY_EVENTS or kind == 'milestone':
                business_events.append((sequence, kind, payload))
                continue
            if kind == 'task':
                if not isinstance(payload, dict) or not _bounded_int(payload.get('task_id'), 1, MAX_TASKS):
                    continue
                task_id = payload['task_id']
                business_events = [(seq, name, data) for seq, name, data in business_events
                                   if isinstance(data, dict) and data.get('task_id') != task_id]
                for key in [key for key in steps if key[0] == task_id]:
                    steps.pop(key)
                    size -= sum(len(part.encode('utf-8')) for part in reasoning.pop(key, ()))
                    reasoning_done.pop(key, None)
                continue
            if kind == 'comparison':
                comparison = payload
                continue
            key = _step_key(payload)
            if key is None:
                continue
            if kind == 'step':
                if _valid_step(payload):
                    steps[key] = dict(payload)
                continue
            if (key[1] != 'answer_generation' or key not in steps or key in reasoning_done
                    or steps[key]['status'] != 'started'):
                continue
            keys = {'step_id', 'status'} | ({'task_id'} if key[0] else set())
            text = payload.get('text')
            if (set(payload) == keys | {'text'} and payload['status'] == 'delta'
                    and isinstance(text, str) and text and len(text) <= REASONING_EVENT_BYTES):
                try:
                    amount = len(text.encode('utf-8'))
                except UnicodeError:
                    continue
                if amount <= REASONING_EVENT_BYTES:
                    reasoning[key].append(text)
                    size += amount
            elif (set(payload) == keys | {'elapsed_ms'} and payload['status'] == 'done'
                    and key in reasoning and _bounded_int(payload['elapsed_ms'])):
                reasoning_done[key] = payload['elapsed_ms']

        if run.status in {'cancelled', 'failed'} and steps:
            last = steps[next(reversed(steps))]
            if last['status'] == 'started':
                last['status'] = run.status
        artifacts['steps'] = list(steps.values())
        if not (size or comparison is not None or business_events):
            continue
        complete = run.status == 'completed'
        available = complete and available_ids is not None and run.pk in available_ids
        if complete and (available_ids is None or available and comparison is not None):
            try:
                _authorized_snapshot(user, run.pk)
                available = True
            except (PermissionError, Unreplayable):
                available = False
        # Live permission is separate from workspace history visibility, which
        # deliberately keeps already delivered answers after a source is lost.
        if (complete and not available) or not _still_allowed(user, run):
            continue
        denied = business_hidden_tasks(user, run)
        if include_activities:
            groups = defaultdict(lambda: deque(maxlen=ACTIVITIES_PER_GROUP))
            for sequence, kind, payload in business_events:
                if not _bounded_int(sequence, 1):
                    continue
                if kind == 'milestone':
                    activity = report_activity(payload, sequence, denied)
                elif business_activity_visible(kind, payload, denied, sequence=sequence):
                    activity = _business_activity(kind, payload, sequence)
                else:
                    continue
                if activity:
                    groups[activity.get('task_id'), kind == 'milestone'].append((sequence, activity))
            artifacts['activities'] = [activity for _, activity in sorted(
                item for group in groups.values() for item in group)]
        if complete and comparison is not None and not denied and _comparison_bound(comparison, run):
            artifacts['comparison'] = comparison
        for key in list(reasoning):
            if business_task_hidden(denied, key[0]):
                size -= sum(len(part.encode('utf-8')) for part in reasoning.pop(key))
        if (available_ids is not None and index > 0 and run.status in {'completed', 'failed', 'cancelled'}
                and size > remaining):
            artifacts['reasoning_deferred'] = True
            remaining = 0
            continue
        remaining = max(0, remaining - size)
        for key, parts in reasoning.items():
            steps[key].update(reasoning=''.join(parts), reasoning_status=(
                'done' if key in reasoning_done or run.status in {'completed', 'failed', 'cancelled'} else 'streaming'))
            if key in reasoning_done:
                steps[key]['reasoning_elapsed_ms'] = reasoning_done[key]
    return result


@bind_read_service('read')
def active_stream_prefix(user, run, tasks):
    """Restore only the in-progress text/citations that precede the same cursor."""
    from .services import _check_status_citations, _still_allowed

    if run.status not in {'queued', 'running'} or run.error_code in REVOKED_CODES:
        return None
    task_id = next((task['task_id'] for task in tasks if task.get('status') == 'running'), None)
    if task_id is None and tasks:
        # Between tasks there is no live text to restore. Completed results have
        # their own projection. An unrelated revocation must not erase those.
        if not _still_allowed(user, run):
            return None
        denied = business_hidden_tasks(user, run)
        if not any(not business_task_hidden(denied, task.get('task_id')) for task in tasks):
            return None
        return {'answer': '', 'citations': []}
    if business_task_hidden(business_hidden_tasks(user, run), task_id):
        return None
    prefix = {'answer': '', 'citations': []}
    if task_id is not None:
        prefix['task_id'] = task_id
    if task_id is not None or not tasks:
        query = run.events.filter(event_type__in=('answer', 'citation'), sequence__lte=run.last_event_sequence)
        if task_id is not None:
            query = query.filter(payload__task_id=task_id)
            restart = run.events.filter(event_type='task', payload__task_id=task_id,
                payload__restart=True, sequence__lte=run.last_event_sequence
            ).order_by('-sequence').values_list('sequence', flat=True).first()
            if restart is not None:
                query = query.filter(sequence__gt=restart)
        parts = []
        for kind, payload in query.order_by('sequence').values_list('event_type', 'payload').iterator():
            if not isinstance(payload, dict) or payload.get('task_id') != task_id:
                continue
            if kind == 'answer' and isinstance(payload.get('text'), str):
                text = payload['text']
                try:
                    text.encode('utf-8')
                except UnicodeError:
                    return None
                # Restore every authorized answer delta at this cursor, including comparisons.
                parts.append(text)
            if kind == 'citation' and isinstance(payload.get('citations'), list):
                prefix['citations'] = payload['citations']
        prefix['answer'] = ''.join(parts)
    try:
        if any(not isinstance(citation, dict) or (citation.get('kind') != 'web'
                and citation.get('version_id') not in (run.source_version_ids or ()))
               for citation in prefix['citations']):
            return None
        _check_status_citations(run, prefix['citations'])
    except PermissionError:
        return None
    return (prefix if _still_allowed(user, run)
            and not business_task_hidden(business_hidden_tasks(user, run), task_id) else None)


class ReasoningEmitter:
    """Frame each task's reasoning for SSE without limiting the generated total."""

    def __init__(self):
        self.start_task()

    def start_task(self):
        self.buffer = []
        self.count = 0
        self.first_batch = True
        self.started_at = None
        self.flush_at = None
        self.closed = False

    def append(self, text, now):
        if self.closed or not text:
            return False
        if self.started_at is None:
            self.started_at = now
        if not self.buffer:
            self.flush_at = now + REASONING_BATCH_SECONDS
        self.buffer.append(text)
        self.count += len(text)
        # Keep the first update prompt. Later bursts share a guarded write
        # without extending the deadline set by the first buffered fragment.
        if self.first_batch:
            return self.count >= 80 or '\n' in text and self.count >= 24
        return self.count >= 300 or '\n' in text and self.count >= 160

    def flush(self):
        if not self.buffer:
            return
        self.first_batch = False
        pending = ''.join(self.buffer).encode('utf-8')
        self.buffer.clear()
        self.count, self.flush_at = 0, None
        offset = 0
        while offset < len(pending):
            end = min(offset + REASONING_EVENT_BYTES, len(pending))
            while end < len(pending) and pending[end] & 0xC0 == 0x80:
                end -= 1  # Move to the start of the next UTF-8 character.
            text = pending[offset:end].decode('utf-8')
            offset = end
            yield {'step_id': 'answer_generation', 'status': 'delta', 'text': text}

    def finish(self):
        if self.closed:
            return
        self.closed = True
        yield from self.flush()
        if self.started_at is not None:
            yield {'step_id': 'answer_generation', 'status': 'done',
                   'elapsed_ms': max(0, int((monotonic() - self.started_at) * 1000))}
