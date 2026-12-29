"""Django run state and host document resolvers for the workspace planner."""
from agent_runtime import workspace_plan
from retrieval.query_focus import query_document_focus, query_standard_identities

from .automatic_scope import (
    AUTO_BOUNDS_V5,
    AUTO_BOUNDS_V6,
    AUTO_BOUNDS_V7,
    AUTO_BOUNDS_V8,
    AUTO_BOUNDS_V10,
    STAGED_BOUNDS,
    document_title_key,
)

# Stable module attributes for existing callers and test overrides.
QUERY_LIMIT = workspace_plan.QUERY_LIMIT
public_query_parts = workspace_plan.public_query_parts
INTENT_RETRIEVE = workspace_plan.INTENT_RETRIEVE
INTENT_REUSE = workspace_plan.INTENT_REUSE
INTENT_DIRECT = workspace_plan.INTENT_DIRECT
INTENT_WEB = workspace_plan.INTENT_WEB
PLAN_MAX_TOKENS = workspace_plan.PLAN_MAX_TOKENS
NEXT_INTENT_MAX_TOKENS = workspace_plan.NEXT_INTENT_MAX_TOKENS
PUBLIC_SPAN_TOKENS = workspace_plan.PUBLIC_SPAN_TOKENS
MAX_TASKS = workspace_plan.MAX_TASKS
INTENT_TOTAL_MAX_TOKENS = workspace_plan.INTENT_TOTAL_MAX_TOKENS
plan_prompt = workspace_plan.plan_prompt
fallback_plan = workspace_plan.fallback_plan
public_task = workspace_plan.public_task
document_calculation = workspace_plan.document_calculation
clear_calculation = workspace_plan.clear_calculation
_turn_digest = workspace_plan._turn_digest
_bound_suggestions = workspace_plan._bound_suggestions
bind_context = workspace_plan.bind_context
task_memory = workspace_plan.task_memory
_plan_json = workspace_plan._plan_json
_validated_plan = workspace_plan._validated_plan
parse_plan = workspace_plan.parse_plan
_ordered_ids = workspace_plan._ordered_ids
choose_structured_plan = workspace_plan.choose_structured_plan
supplemented_goal = workspace_plan.supplemented_goal
resume_prompt = workspace_plan.resume_prompt
resumed_task = workspace_plan.resumed_task
apply_resume = workspace_plan.apply_resume
resumed_focus = workspace_plan.resumed_focus
task_goal = workspace_plan.task_goal
BOUNDS_VERSION = 'workspace-auto-bounds/v3'


def enabled(run):
    return (run.scope_mode == 'auto' and run.scope_snapshot.get('bounds', {}).get('version')
            in (BOUNDS_VERSION, 'workspace-auto-bounds/v4', AUTO_BOUNDS_V5['version'],
                AUTO_BOUNDS_V6['version'], AUTO_BOUNDS_V7['version'], AUTO_BOUNDS_V8['version'], *STAGED_BOUNDS))


def structured_planning_enabled(run):
    return (run.scope_mode == 'auto' and run.task_kind != 'compare'
            and run.scope_snapshot.get('bounds', {}).get('version') in (
                AUTO_BOUNDS_V6['version'], AUTO_BOUNDS_V7['version'], AUTO_BOUNDS_V8['version'], *STAGED_BOUNDS))


def dialogue_enabled(run):
    return (run.scope_mode == 'auto' and run.scope_snapshot.get('bounds', {}).get('version')
            in (AUTO_BOUNDS_V8['version'], AUTO_BOUNDS_V10['version']))


def staged_turn(run):
    return run.scope_mode == 'auto' and run.scope_snapshot.get('bounds', {}).get('version') in STAGED_BOUNDS


def next_prompt(original, task, completed, *, web=False):
    return workspace_plan.next_prompt(original, task, completed, web=web, prompt=plan_prompt)


def source_focus(original, question, registry):
    return workspace_plan.source_focus(original, question, registry, query_document_focus=query_document_focus)


def semantic_source_focus(original, question, registry, version_ids):
    return workspace_plan.semantic_source_focus(
        original, question, registry, version_ids, source_focus=source_focus, query_document_focus=query_document_focus,
        document_title_key=document_title_key, query_standard_identities=query_standard_identities)


def query_with_hint(question, hint, focus, registry):
    return workspace_plan.query_with_hint(question, hint, focus, registry, query_document_focus=query_document_focus)


def task_snapshot(run, *, through=None):
    tasks = {}
    events = run.events.filter(event_type='task')
    if through is not None:
        events = events.filter(sequence__lte=through)
    for event in events.order_by('sequence'):
        payload = event.payload
        if isinstance(payload, dict) and type(payload.get('task_id')) is int and 1 <= payload['task_id'] <= MAX_TASKS:
            tasks[payload['task_id']] = {key: value for key, value in payload.items() if key != 'restart'}
    return [tasks[key] for key in sorted(tasks)]


def final_delivery(tasks):
    """Only a visible, completed host summary can replace the step-by-step answer."""
    if (len(tasks) > 1 and tasks[-1].get('final_summary') is True and tasks[-1].get('status') == 'completed'
            and (tasks[-1].get('answer') or '').strip()):
        return tasks[-1]
    return None


def answer_citations(citations, tasks):
    """A folded answer has one numbering space. Keep the per-step ledger for replay."""
    final = final_delivery(tasks)
    if not final:
        return citations
    return [c if c.get('source_available') is False else {**c, 'task_id': final['task_id']}
            for c in final['citations']]


def continuation_links(runs):
    """Batch visible turns, including links to an earlier page of the same conversation."""
    from .models import ConversationRun, StreamEvent

    visible = {run.pk: run for run in runs if run.task_kind == 'qa'
               and run.scope_mode == 'auto' and not run.content_retired_at}
    contexts = {}
    events = StreamEvent.objects.filter(run_id__in=visible, event_type='conversation_context')
    for pk, sequence, payload in events.order_by('sequence').values_list('run_id', 'sequence', 'payload'):
        if sequence <= visible[pk].last_event_sequence:
            contexts[pk] = payload
    candidates = {}
    for pk, context in contexts.items():
        if (isinstance(context, dict) and context.get('action') == 'continue_previous'
                and type(anchor := context.get('anchor_run_id')) is int and 0 < anchor < pk):
            candidates[pk] = anchor
    anchors = dict(ConversationRun.objects.filter(pk__in=candidates.values(), content_retired_at__isnull=True,
                   conversation_id__in={run.conversation_id for run in visible.values()},
                   conversation__deleted_at__isnull=True).values_list('pk', 'conversation_id'))
    return {pk: {'anchor_run_id': anchor} for pk, anchor in candidates.items()
            if anchors.get(anchor) == visible[pk].conversation_id}


def continuation_link(run):
    return continuation_links([run]).get(run.pk, {})


def fail_running(run):
    """Caller holds the run lock; cancellation never checks unfinished work off."""
    from .models import StreamEvent
    for task in task_snapshot(run):
        if task.get('status') in {'running', 'awaiting_input'}:
            run.last_event_sequence += 1
            StreamEvent.objects.create(run=run, sequence=run.last_event_sequence,
                event_type='task', payload={**task, 'status': 'failed'})
    run.save(update_fields=['last_event_sequence'])


def answer_reservation_estimate(reserved, task_count):
    """Preserve prior settlement costs, independently of actual provider output."""
    return max(1, min(4096, reserved // task_count))


def dispatched_budget(run):
    if run.task_kind == 'compare':
        return run.token_budget
    bounds = run.scope_snapshot['bounds']
    amounts = [(event.payload.get('accounting_tokens', event.payload.get('max_tokens')),
                event.payload.get('recovery', False))
               for event in run.events.filter(event_type='model_budget')]
    if any(type(amount) is not int or amount <= 0 or type(recovery) is not bool
           for amount, recovery in amounts):
        raise ValueError('Invalid dispatched model budget')
    # New calls send only a reservation estimate. Older receipts used max_tokens.
    ordinary = bounds['route_token_budget'] + sum(amount for amount, recovery in amounts if not recovery)
    if ordinary > run.token_budget and not staged_turn(run):
        raise ValueError('Dispatched model budget exceeded reservation')
    # Retry dispatches are recorded separately. Their upper bounds are
    # estimates, so the settled estimate cannot exceed the existing reservation.
    return min(run.token_budget, ordinary + sum(amount for amount, recovery in amounts if recovery))
