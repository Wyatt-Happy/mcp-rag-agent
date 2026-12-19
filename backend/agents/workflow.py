"""Bounded source collection: search -> read evidence -> group original excerpts.

LangGraph persists only a run identifier. Sensitive input/output and provenance
remain governed by the existing application database and deletion services.
"""
from contextlib import nullcontext
from datetime import timedelta
from typing import TypedDict

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from knowledge_bases.services import visible_to
from ingestion.models import ContentChunk
from documents.models import DocumentVersion
from .checkpoints import workflow_checkpointer
from .models import AgentRun
from .orchestrator import AgentOrchestrator
from .services import (AgentConflict, _ensure_active, _lock_actor, _lock_run, _release_agent_quota,
                       advance_run, complete_run, dispatch_run)
from .tools import (_validated_standard_scope, ToolCall, validate_current_output,
                    validate_tool_call)


WORKFLOW = 'evidence-review/v1'
MAX_EVIDENCE = 4


class WorkflowCursor(TypedDict):
    run_id: int


@transaction.atomic
def create_workflow(user, library_id, *, query, idempotency_key, standard_scope=None):
    if standard_scope is not None:
        validated_scope = _validated_standard_scope(standard_scope)
        if validated_scope is None:
            raise ValueError('Invalid standard scope')
        # Keep the canonical JSON representation in AgentRun.  The tool
        # adapter parses the date at execution time; storing a Python date
        # would fail the checkpoint JSON contract.
        standard_scope = dict(standard_scope)
    filters = standard_scope or {}
    call = ToolCall('search', {'q': query, 'knowledge_base_id': library_id,
                               'top_k': MAX_EVIDENCE, 'filters': filters})
    if not validate_tool_call(call, audience='mcp-rag', scope=frozenset({f'kb:{library_id}'})):
        raise ValueError('Invalid evidence query')
    _lock_actor(user)
    library = visible_to(user, 'read').filter(pk=library_id).first()
    if library is None:
        raise PermissionError('Workflow not found')
    context = {'workflow': WORKFLOW, 'query': query.strip()}
    if standard_scope is not None:
        context['standard_scope'] = standard_scope
    existing = AgentRun.objects.filter(user=user, idempotency_key=idempotency_key).first()
    if existing is None and AgentRun.objects.filter(user=user,
            created_at__gte=timezone.now() - timedelta(minutes=1)).count() >= 20:
        raise AgentConflict('Workflow rate limit exceeded')
    deadline = existing.deadline_at if existing else timezone.now() + timedelta(minutes=2)
    run = dispatch_run(user, library.pk, policy_version=library.policy_version,
        idempotency_key=idempotency_key, max_steps=MAX_EVIDENCE + 2,
        max_calls=MAX_EVIDENCE + 1, max_tokens=1, deadline_at=deadline,
        request_context=context)
    if not run.workflow:
        run.workflow = WORKFLOW
        run.workflow_input = context
        run.checkpoint_sources_known = False
        run.save(update_fields=['workflow', 'workflow_input', 'checkpoint_sources_known', 'updated_at'])
    return run


def _authorized_workflow(user, run_id):
    candidate = AgentRun.objects.filter(pk=run_id, user_id=getattr(user, 'pk', None), workflow=WORKFLOW).first()
    if candidate is None:
        raise PermissionError('Workflow not found')
    run = _lock_run(run_id, user, candidate.policy_version)
    for invocation in run.tool_calls.filter(status='completed'):
        _validate_evidence(user, run.knowledge_base_id, invocation.result)
    return run


def _validate_evidence(user, library_id, result):
    validate_current_output(result, user=user, library_id=library_id)
    rows = result.get('evidence', result.get('results', [result] if 'chunk_id' in result else []))
    if not isinstance(rows, list):
        raise PermissionError('Workflow evidence is unavailable')
    ids = [int(row['chunk_id'].split(':')[1]) for row in rows]
    current = {chunk.evidence_reference: chunk for chunk in ContentChunk.objects.filter(pk__in=ids, is_current=True)}
    for row in rows:
        chunk = current.get(row['chunk_id'])
        if (chunk is None or chunk.version_id != row.get('version_id')
                or chunk.text != row.get('text') or chunk.locator != row.get('locator')):
            raise PermissionError('Workflow evidence changed')


@transaction.atomic
def workflow_status(user, run_id):
    from documents.evidence_preview import preview_locator
    run = _authorized_workflow(user, run_id)
    result = dict(run.workflow_result) if run.status == 'completed' else {}
    if result:
        _validate_evidence(user, run.knowledge_base_id, result)
        sources = {chunk.evidence_reference: chunk for chunk in ContentChunk.objects.select_related(
            'version__document').filter(pk__in=[int(row['chunk_id'].split(':')[1]) for row in result.get('evidence', [])])}
        result['evidence'] = [{**row, 'locator': preview_locator(sources[row['chunk_id']])}
                              for row in result.get('evidence', [])]
        _authorized_workflow(user, run_id)
    return {'id': run.pk, 'knowledge_base_id': run.knowledge_base_id, 'status': run.status,
            'query': run.workflow_input.get('query', ''),
            'step_count': run.step_count, 'max_steps': run.max_steps,
            'call_count': run.call_count, 'max_calls': run.max_calls,
            'deadline_at': run.deadline_at.isoformat(), **result}


def _orchestrator(user, run_id):
    with transaction.atomic():
        run = _authorized_workflow(user, run_id)
        _ensure_active(run)
        if run.deadline_at <= timezone.now():
            raise ValueError('Workflow deadline exceeded')
    return run, AgentOrchestrator(run_id=run_id, user=user, expected_policy_version=run.policy_version)


def _search(user, run_id):
    run, orchestrator = _orchestrator(user, run_id)
    filters = run.workflow_input.get('standard_scope') or {}
    return orchestrator.call_local(ToolCall('search', {
        'q': run.workflow_input['query'], 'knowledge_base_id': run.knowledge_base_id,
        'top_k': MAX_EVIDENCE, 'filters': filters}), idempotency_key='workflow-search')


def _read(user, run_id):
    candidates = _search(user, run_id)
    run, orchestrator = _orchestrator(user, run_id)
    evidence = []
    for candidate in candidates['results'][:MAX_EVIDENCE]:
        binding = (candidate.get('standard_context') or {}).get('binding') or {}
        scope = ({key: binding[key] for key in (
            'project_id', 'region_code', 'purpose_code', 'as_of')}
                 if all(key in binding for key in ('project_id', 'region_code', 'purpose_code', 'as_of'))
                 else None)
        if scope is not None:
            scope = {
                'applicable_project_id': scope.pop('project_id'),
                **scope,
            }
        arguments = {'knowledge_base_id': run.knowledge_base_id,
                     'chunk_id': candidate['chunk_id']}
        if scope is not None:
            arguments['scope'] = scope
        result = orchestrator.call_local(ToolCall('read_evidence', {
            **arguments}),
            idempotency_key=f"workflow-read-{candidate['chunk_id']}")
        evidence.append({key: result[key] for key in (
            'chunk_id', 'version_id', 'text', 'locator', 'standard_context')
                         if key in result})
    return evidence, bool(candidates.get('truncated'))


def _finish(user, run_id):
    evidence, truncated = _read(user, run_id)
    groups = {}
    for row in evidence:
        groups.setdefault(row['version_id'], []).append(row['chunk_id'])
    result = {'evidence': evidence, 'groups': [
        {'version_id': version_id, 'chunk_ids': references} for version_id, references in sorted(groups.items())],
        'truncated': truncated, 'result_kind': 'source_excerpts',
        'message': '以下为授权原文摘录，请按来源核对。' if evidence else '未找到足够的授权证据。'}
    with transaction.atomic():
        run = _authorized_workflow(user, run_id)
        _ensure_active(run)
        _validate_evidence(user, run.knowledge_base_id, result)
        versions = {version.pk: version for version in DocumentVersion.objects.filter(
            pk__in=groups).select_related('document')}
        for group in result['groups']:
            version = versions[group['version_id']]
            group.update(document_name=version.document.name, version_number=version.version)
        advance_run(run_id, user, expected_policy_version=run.policy_version,
                    checkpoint=run.checkpoint, steps=1)
        run.workflow_result = result
        run.save(update_fields=['workflow_result', 'updated_at'])
        complete_run(run_id, user, expected_policy_version=run.policy_version)


def build_workflow(user, saver, *, pause_after=None):
    graph = StateGraph(WorkflowCursor)

    def search_node(state):
        _search(user, state['run_id'])
        return {'run_id': state['run_id']}

    def read_node(state):
        _read(user, state['run_id'])
        return {'run_id': state['run_id']}

    def finish_node(state):
        _finish(user, state['run_id'])
        return {'run_id': state['run_id']}

    graph.add_node('search', search_node)
    graph.add_node('read', read_node)
    graph.add_node('finish', finish_node)
    graph.add_edge(START, 'search')
    graph.add_edge('search', 'read')
    graph.add_edge('read', 'finish')
    graph.add_edge('finish', END)
    return graph.compile(checkpointer=saver, interrupt_after=pause_after or [])


def execute_workflow(user, run_id, *, saver=None, pause_after=None):
    if (saver is not None or pause_after) and not settings.LOCAL_MODE:
        raise ValueError('Test checkpoint options are unavailable')
    with transaction.atomic():
        run = _authorized_workflow(user, run_id)
        if run.status == 'completed':
            return workflow_status(user, run_id)
        _ensure_active(run)
    config = {'configurable': {'thread_id': f'{WORKFLOW}:{run_id}'}, 'recursion_limit': 8, 'callbacks': []}
    with (nullcontext(saver) if saver is not None else workflow_checkpointer(run_id)) as checkpoint:
        try:
            with tracing_context(enabled=False):
                graph = build_workflow(user, checkpoint, pause_after=pause_after)
                state = graph.get_state(config)
                graph.invoke(None if state.values else {'run_id': run_id}, config=config)
                state = graph.get_state(config)
        except Exception:
            with transaction.atomic():
                failed = AgentRun.objects.select_for_update().filter(
                    pk=run_id, user_id=user.pk,
                    status__in=['pending', 'running', 'paused']).first()
                if failed is not None:
                    _release_agent_quota(failed)
                    failed.status = AgentRun.Status.FAILED
                    failed.workflow_result = {}
                    failed.save(update_fields=['status', 'workflow_result', 'updated_at'])
            raise
        if state.next:
            with transaction.atomic():
                run = _authorized_workflow(user, run_id)
                _ensure_active(run)
                run.status = 'paused'
                run.save(update_fields=['status', 'updated_at'])
    return workflow_status(user, run_id)
