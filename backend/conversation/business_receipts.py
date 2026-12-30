"""Private business source bindings and permission-filtered conversation projections."""

from collections import Counter, defaultdict
import re

from django.core.signing import BadSignature, Signer
from documents.read_binding import bind_read_service

from .turn_tasks import MAX_TASKS, dialogue_enabled, final_delivery


BUSINESS_RECEIPT_EVENT = 'business_receipt'
SUPPLEMENT_RECEIPT_EVENT = 'supplement_receipt'
HISTORY_RECEIPT_EVENT = 'history_receipt'
PRIVATE_RECEIPT_EVENTS = ('control_receipt', BUSINESS_RECEIPT_EVENT, SUPPLEMENT_RECEIPT_EVENT, HISTORY_RECEIPT_EVENT)
BUSINESS_ACTIVITY_EVENTS = ('business_tool', 'business_refresh')
_SIGNING_SALT = 'conversation.business.receipt/v1'
_ALL_TASKS = range(1, MAX_TASKS + 1)
_BUSINESS_ACTIVITY_STATUSES = {'ok', 'no_record', 'unavailable', 'denied', 'error'}
_BUSINESS_TOOL_NAME = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,31}\.[A-Za-z][A-Za-z0-9_-]{0,31}')
_SENSITIVE_EVENTS = {'answer', 'citation', 'clarification', 'comparison', 'completed', 'reasoning', 'task'}


def _task_id(value):
    return type(value) is int and value in _ALL_TASKS


def _record(run, task_id, kind, value, *, user, execution_generation):
    from .services import _emit

    if not _task_id(task_id) or user.pk != run.conversation.owner_id:
        raise PermissionError('Invalid business receipt binding')
    token = Signer(salt=_SIGNING_SALT).sign_object({
        'run': run.pk, 'owner': user.pk, 'task': task_id, 'generation': execution_generation,
        'kind': kind, 'value': value,
    })
    _emit(run.pk, BUSINESS_RECEIPT_EVENT, {'token': token}, user=user,
          execution_generation=execution_generation)


def record_business_receipt(run, task_id, reference, *, user, execution_generation):
    """Record every successful read before emitting a public tool result."""
    _record(run, task_id, 'read', reference, user=user, execution_generation=execution_generation)


def record_business_dependencies(run, task_id, dependencies, *, user, execution_generation):
    """Bind a report to the earlier tasks whose business results it consumed."""
    if not _task_id(task_id) or any(not _task_id(dep) or dep >= task_id for dep in dependencies):
        raise ValueError('Invalid business task dependency')
    if dependencies:
        _record(run, task_id, 'depends', sorted(set(dependencies)), user=user,
                execution_generation=execution_generation)


def _read_bindings(run, *, through=None):
    references, dependencies = defaultdict(list), defaultdict(set)
    if not dialogue_enabled(run):
        return references, dependencies, False
    receipts = Counter()
    signer = Signer(salt=_SIGNING_SALT)
    rows = run.events.filter(event_type__in=(BUSINESS_RECEIPT_EVENT, 'business_tool'),
                             sequence__lte=run.last_event_sequence if through is None else through)
    try:
        for kind, payload in rows.order_by('sequence').values_list('event_type', 'payload').iterator():
            if kind == 'business_tool':
                if payload.get('status') == 'ok':
                    task = payload.get('task_id')
                    if not _task_id(task) or not receipts[task]:
                        # The former event contained no recoverable business scope.
                        return references, dependencies, True
                    receipts[task] -= 1
                continue
            token = payload['token']
            if type(token) is not str or len(token) > 32_768:
                return references, dependencies, True
            value = signer.unsign_object(token)
            task, generation = value['task'], value['generation']
            if (value['run'] != run.pk or value['owner'] != run.conversation.owner_id
                    or not _task_id(task) or type(generation) is not int
                    or not 1 <= generation <= run.concurrency_generation):
                return references, dependencies, True
            item = value['value']
            if value['kind'] == 'read' and (item is None or type(item) is dict):
                if item not in references[task]:
                    references[task].append(item)
                receipts[task] += 1
            elif (value['kind'] == 'depends' and type(item) is list
                  and all(_task_id(dep) and dep < task for dep in item)):
                dependencies[task].update(item)
            else:
                return references, dependencies, True
    except (BadSignature, KeyError, TypeError, ValueError, AttributeError):
        return references, dependencies, True
    return references, dependencies, False


def read_business_receipts(run, *, through=None):
    """Return independently verified private selectors for the same run."""
    references, _, unprovable = _read_bindings(run, through=through)
    if unprovable:
        raise PermissionError('Business receipt cannot be verified')
    return dict(references)


def _business_visibility(user, run, *, through=None):
    from .asset_access import current_session_matches
    from .services import business_tools_for_run

    references, dependencies, unprovable = _read_bindings(run, through=through)
    if unprovable:
        return {None}
    if not references and not dependencies:
        return set()

    def active():
        return (getattr(user, 'pk', None) == run.conversation.owner_id
                and run.conversation.deleted_at is None and run.content_retired_at is None
                and current_session_matches(user))

    try:
        catalog = business_tools_for_run(user, run, running=active)
        denied = {task for task, items in references.items()
                  if not all(catalog.can_read_reference(item) for item in items)}
    except Exception:
        denied = set(references)
    known = set(references)
    for task in sorted(dependencies):
        required = dependencies[task]
        if required & denied or required - known:
            denied.add(task)
        if required:
            known.add(task)
    return denied


@bind_read_service('read')
def business_hidden_tasks(user, run):
    return _business_visibility(user, run)


def business_task_hidden(denied, task_id):
    return bool(denied) and (None in denied or not _task_id(task_id) or task_id in denied)


def business_clarification_projection(pending, denied):
    if pending and business_task_hidden(denied, pending.get('task_id')):
        return {**pending, 'question': '当前任务的业务来源暂不可用于继续问答。'}
    return pending


def business_tasks_projection(tasks, denied):
    """Preserve status, independent results and their original evidence bindings."""
    if not denied:
        return tasks
    projection = []
    for task in tasks:
        if not isinstance(task, dict):
            continue
        if business_task_hidden(denied, task.get('task_id')):
            task = {key: value for key, value in task.items() if key not in {'answer', 'citations'}}
            if task.get('status') == 'completed':
                task.update(answer='', citations=[])
        projection.append(task)
    return projection


def business_content_projection(answer, citations, tasks, denied):
    if not denied:
        return answer, citations, tasks
    tasks = business_tasks_projection(tasks, denied)
    if final := final_delivery(tasks):
        return final['answer'], [{**c, 'task_id': final['task_id']} for c in final['citations']], tasks
    answer = '\n\n'.join(item['answer'] for item in tasks if item.get('answer'))
    citations = [item for item in citations if isinstance(item, dict)
                 and not business_task_hidden(denied, item.get('task_id'))]
    return answer, citations, tasks


def business_artifacts_projection(artifacts, denied):
    if not denied:
        return artifacts
    reasoning_fields = {'reasoning', 'reasoning_status', 'reasoning_elapsed_ms'}
    projection = {**artifacts, 'comparison': None,
                  'steps': [
                      {key: value for key, value in step.items() if key not in reasoning_fields}
                      if business_task_hidden(denied, step.get('task_id')) else step
                      for step in artifacts.get('steps', [])
                  ]}
    if 'activities' in artifacts:
        projection['activities'] = []
        for activity in artifacts['activities']:
            if business_task_hidden(denied, activity.get('task_id')):
                continue
            if 'parent_action_id' in activity:
                parent = activity['parent_action_id']
                match = (re.fullmatch(r'(?:task:([1-9][0-9]{0,4})|bt:([1-9][0-9]{0,4}):[1-9][0-9]{0,15})',
                                      parent) if isinstance(parent, str) else None)
                if (not match or business_task_hidden(denied, int(match[1] or match[2]))
                        or match[2] and int(match[2]) != activity['task_id']):
                    continue
            projection['activities'].append(activity)
    return projection


def business_activity_visible(kind, payload, denied, *, sequence=None):
    """Only admit status metadata with current access to both ends of a refresh."""
    fields = {'task_id', 'tool', 'status'}
    if kind == 'business_refresh':
        fields.add('source_task_id')
    elif isinstance(payload, dict) and 'parent_sequence' in payload:
        fields.add('parent_sequence')
        if (type(sequence) is not int or type(payload['parent_sequence']) is not int
                or not 0 < payload['parent_sequence'] < sequence < 2**53):
            return False
    if (kind not in BUSINESS_ACTIVITY_EVENTS or not isinstance(payload, dict) or set(payload) != fields
            or not _task_id(payload['task_id']) or business_task_hidden(denied, payload['task_id'])
            or not isinstance(payload['tool'], str) or not _BUSINESS_TOOL_NAME.fullmatch(payload['tool'])
            or not isinstance(payload['status'], str) or payload['status'] not in _BUSINESS_ACTIVITY_STATUSES):
        return False
    return (kind != 'business_refresh' or (
        _task_id(payload['source_task_id']) and payload['source_task_id'] < payload['task_id']
        and not business_task_hidden(denied, payload['source_task_id'])))


def report_activity(payload, sequence, denied):
    from agent_runtime.feedback import to_activity

    activity = to_activity(payload, sequence)
    if (not activity or 'task_id' in activity and not _task_id(activity['task_id'])
            or business_task_hidden(denied, activity.get('task_id'))):
        return None
    return activity


def business_event_payload(user, run, event):
    """Suppress private evidence and apply current rights to the wire payload."""
    kind, payload = event.event_type, event.payload
    if kind in PRIVATE_RECEIPT_EVENTS or kind == 'activity':
        return None
    if kind == 'milestone':
        from .run_artifacts import REVOKED_CODES

        if run.content_retired_at or run.error_code in REVOKED_CODES:
            return None
        return report_activity(payload, event.sequence, business_hidden_tasks(user, run))
    if kind in BUSINESS_ACTIVITY_EVENTS:
        return payload if business_activity_visible(
            kind, payload, business_hidden_tasks(user, run), sequence=event.sequence) else None
    if kind not in _SENSITIVE_EVENTS:
        return payload
    denied = business_hidden_tasks(user, run)
    if not denied:
        return payload
    if not isinstance(payload, dict):
        return None
    if kind == 'completed':
        # The wire payload of a closed turn has just the final references.
        # When permission is lost, reconstruct only the still visible steps.
        tasks = payload.get('tasks', [])
        sources = payload.get('citations', [])
        if tasks and tasks[-1].get('final_summary'):
            sources = [{**citation, 'task_id': task['task_id']} for task in tasks
                       for citation in task.get('citations', [])]
        answer, citations, tasks = business_content_projection(
            payload.get('answer', ''), sources, tasks, denied)
        return {**payload, 'answer': answer, 'citations': citations,
                **({'tasks': tasks} if 'tasks' in payload else {})}
    if kind == 'task':
        return business_tasks_projection([payload], denied)[0]
    if kind == 'clarification':
        return business_clarification_projection(payload, denied)
    if business_task_hidden(denied, payload.get('task_id')):
        return None
    return payload
