"""Fail-closed model planning for the read-only Agent boundary.

The model is allowed to propose a sequence of existing read-only tool calls,
but it never gets to choose an endpoint, identity, scope, or an idempotency
key.  Every proposal is parsed as untrusted JSON and is sent through the same
durable authorisation/orchestration path as a caller-supplied tool call.

This module is intentionally disabled unless the operator explicitly enables
``MCP_RAG_AGENT_MODEL_PLANNER_ENABLED``.  A model endpoint is therefore never
contacted by the default local or production configuration.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone
from langsmith import tracing_context

from knowledge_bases.services import visible_to
from ingestion.models import ContentChunk
from documents.models import DocumentVersion
from model_gateway.gateway import GenerationRequest, HTTPModelClient, default_client, generate, stream_generate
from retrieval.services import _source_fingerprint

from .models import AgentRun
from .lcel import build_agent_runnable
from .orchestrator import AgentOrchestrator
from .services import (
    _ensure_active,
    _fingerprint,
    _lock_actor,
    _lock_run,
    _key,
    _settle_agent_quota,
    advance_run,
    complete_run,
)
from .tools import ToolCall, _output_values, validate_current_output, validate_tool_call


PLANNER_VERSION = "agent-planner/v1"
PLANNER_WORKFLOW = "model-plan/v1"
MAX_PLAN_STEPS = 32


class PlannerError(ValueError):
    """A model proposal cannot be safely planned or executed."""


@dataclass(frozen=True)
class PlannedCall:
    """A validated call with a server-owned sequence number."""

    sequence: int
    call: ToolCall


def _planner_prompt(run):
    """Build a bounded prompt from the durable run request only.

    The query is data between explicit delimiters.  The response format is
    deliberately small so that arbitrary model prose cannot become an action.
    """

    query = run.workflow_input.get("query", "") if isinstance(run.workflow_input, dict) else ""
    if not isinstance(query, str) or not query.strip() or len(query) > 2000:
        raise PlannerError("planner_input_invalid")
    return (
        f"You are a read-only planning component for {PLANNER_VERSION}.\n"
        "Return JSON only, with exactly this shape: "
        '{"version":1,"steps":[{"name":"search|pdf_search|read_evidence|'
        'read_table|preview_region|table_calculate","arguments":{}}]}.\n'
        "Use at most the requested number of steps. Every argument must be a "
        "JSON scalar/list/object and include the supplied knowledge base id. "
        "Do not include credentials, URLs, paths, shell, SQL, or prose.\n"
        f"knowledge_base_id={run.knowledge_base_id}\n"
        f"maximum_steps={min(run.max_steps - run.step_count - 1, run.max_calls - run.call_count)}\n"
        "<query>\n" + query + "\n</query>"
    )


def parse_plan(text, *, knowledge_base_id, max_steps, max_calls):
    """Parse and validate a model proposal without performing any tool call."""

    if (type(knowledge_base_id) is not int or knowledge_base_id < 1
            or type(max_steps) is not int or not 1 <= max_steps <= MAX_PLAN_STEPS
            or type(max_calls) is not int or not 1 <= max_calls <= MAX_PLAN_STEPS):
        raise PlannerError("planner_budget_invalid")
    if not isinstance(text, str):
        raise PlannerError("planner_schema_invalid")
    def unique_fields(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise PlannerError("planner_schema_invalid")
            result[key] = value
        return result

    try:
        payload = json.loads(text, object_pairs_hook=unique_fields)
    except (TypeError, ValueError, RecursionError):
        raise PlannerError("planner_response_invalid") from None
    if not isinstance(payload, dict) or set(payload) != {"version", "steps"}:
        raise PlannerError("planner_schema_invalid")
    if type(payload["version"]) is not int or payload["version"] != 1 or not isinstance(payload["steps"], list):
        raise PlannerError("planner_schema_invalid")
    steps = payload["steps"]
    if not steps or len(steps) > min(max_steps, max_calls, MAX_PLAN_STEPS):
        raise PlannerError("planner_budget_exceeded")
    planned = []
    seen = set()
    scope = frozenset({f"kb:{knowledge_base_id}"})
    for sequence, item in enumerate(steps, 1):
        if not isinstance(item, dict) or set(item) != {"name", "arguments"}:
            raise PlannerError("planner_schema_invalid")
        call = ToolCall(item["name"], item["arguments"])
        if not validate_tool_call(call, audience="mcp-rag", scope=scope):
            raise PlannerError("planner_tool_not_allowed")
        if call.name == 'entity_lookup':
            # Existing graph calls deliberately report unknown durable
            # lineage. Do not make their output replayable through this path.
            raise PlannerError('planner_tool_lineage_unsupported')
        digest = _fingerprint({"name": call.name, "arguments": call.arguments})
        if digest in seen:
            raise PlannerError("planner_duplicate_tool")
        seen.add(digest)
        planned.append(PlannedCall(sequence, call))
    return tuple(planned)


@transaction.atomic
def create_model_plan_run(user, knowledge_base_id, *, query, idempotency_key,
                          max_steps=8, max_calls=8, max_tokens=512):
    """Create a durable opt-in model-plan run with a frozen query snapshot."""

    if not getattr(settings, "MCP_RAG_AGENT_MODEL_PLANNER_ENABLED", False):
        raise PlannerError("planner_disabled")
    if not isinstance(query, str) or not query.strip() or len(query) > 2000:
        raise PlannerError("planner_input_invalid")
    if type(max_steps) is not int or not 2 <= max_steps <= MAX_PLAN_STEPS:
        raise PlannerError("planner_budget_invalid")
    if type(max_calls) is not int or not 1 <= max_calls <= MAX_PLAN_STEPS:
        raise PlannerError("planner_budget_invalid")
    if type(max_tokens) is not int or not 8 <= max_tokens <= 1_000_000:
        raise PlannerError("planner_budget_invalid")
    _lock_actor(user)
    library = visible_to(user, "read").filter(pk=knowledge_base_id).first()
    if library is None:
        raise PermissionError("Current authorization is required")
    from .services import dispatch_run
    idempotency_key = _key(idempotency_key)
    existing = AgentRun.objects.filter(
        user_id=getattr(user, "pk", None), idempotency_key=idempotency_key).first()
    if existing is not None:
        existing = _lock_run(existing.pk, user, library.policy_version)
        if (existing.knowledge_base_id != library.pk or existing.workflow != PLANNER_WORKFLOW
                or existing.workflow_input != {"query": query.strip(), "planner": PLANNER_VERSION}
                or (existing.max_steps, existing.max_calls, existing.max_tokens)
                != (max_steps, max_calls, max_tokens)):
            raise PlannerError("planner_idempotency_conflict")
        return existing
    run = dispatch_run(
        user, library.pk, policy_version=library.policy_version,
        idempotency_key=idempotency_key, max_steps=max_steps,
        max_calls=max_calls, max_tokens=max_tokens,
        deadline_at=timezone.now() + timedelta(minutes=2),
        request_context={"query": query.strip(), "planner": PLANNER_VERSION})
    if run.workflow and run.workflow != PLANNER_WORKFLOW:
        raise PlannerError("planner_idempotency_conflict")
    if run.workflow_input and run.workflow_input.get("query") != query.strip():
        raise PlannerError("planner_idempotency_conflict")
    if not run.workflow:
        run.workflow = PLANNER_WORKFLOW
        run.workflow_input = {"query": query.strip(), "planner": PLANNER_VERSION}
        run.save(update_fields=["workflow", "workflow_input", "updated_at"])
    return run


def _result_sources(result):
    references = _output_values(result, 'chunk_id')
    versions = _output_values(result, 'version_id')
    chunks = {chunk.evidence_reference: chunk
              for chunk in ContentChunk.objects.select_related('version__document').filter(
                pk__in=[int(reference.split(':')[1]) for reference in references])}
    def validate_rows(value):
        if isinstance(value, dict):
            if reference := value.get('chunk_id'):
                chunk = chunks.get(reference)
                if chunk is None or any(field in value and value[field] != getattr(chunk, field)
                                        for field in ('text', 'locator', 'source_spans', 'table_data')):
                    raise PermissionError('Planner evidence changed')
            for child in value.values():
                validate_rows(child)
        elif isinstance(value, list):
            for child in value:
                validate_rows(child)
    validate_rows(result)
    return {'chunks': {reference: _source_fingerprint(chunk)
                       for reference, chunk in chunks.items()},
            'versions': {str(version.pk): _fingerprint({
                'sha256': version.sha256, 'governance_revision': version.governance_revision,
                'metadata': version.metadata})
                for version in DocumentVersion.objects.filter(pk__in=versions)}}


def _argument_fingerprint(call):
    reference = call.arguments.get('chunk_id')
    if reference is not None:
        lookup = ({'pk': int(reference.split(':')[1])} if reference.startswith('evidence:')
                  and reference.split(':')[1].isdigit() else {'chunk_id': reference})
        rows = ContentChunk.objects.select_related('version__document').filter(
            **lookup, version__document__knowledge_base_id=call.arguments['knowledge_base_id'])
        return _fingerprint([_source_fingerprint(chunk) for chunk in rows.order_by('pk')])
    if version_id := call.arguments.get('version_id'):
        return _fingerprint(list(DocumentVersion.objects.filter(pk=version_id).values(
            'sha256', 'metadata', 'governance_revision')))
    return None


def _validate_result(user, run):
    validate_current_output(run.workflow_result, user=user,
                            library_id=run.knowledge_base_id)
    if run.workflow_result.get('source_fingerprints') != _result_sources(run.workflow_result):
        raise PermissionError('Planner source changed')


def _check_planning_run(user, run):
    with transaction.atomic():
        if connection.vendor == 'postgresql':
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '1000ms'")
                cursor.execute("SET LOCAL lock_timeout = '1000ms'")
        current = _lock_run(run.pk, user, run.policy_version)
        _ensure_active(current)
        now = timezone.now()
        if current.status != AgentRun.Status.RUNNING or current.deadline_at <= now:
            raise PlannerError('planner_deadline_or_cancelled')
        # Renew the worker lease while the cancellable stream is alive. A lost
        # worker still expires and a revoked or expired claim cannot be revived.
        if current.deadline_at - now < timedelta(minutes=1):
            current.deadline_at = now + timedelta(minutes=2)
            current.save(update_fields=['deadline_at'])


@transaction.atomic
def model_plan_status(user, run_id):
    """Read a private planning run, revalidating completed source evidence."""
    candidate = AgentRun.objects.filter(
        pk=run_id, user_id=getattr(user, 'pk', None), workflow=PLANNER_WORKFLOW).first()
    if candidate is None:
        raise PermissionError('Planner run not found')
    run = _lock_run(run_id, user, candidate.policy_version)
    result = {}
    if run.status == AgentRun.Status.COMPLETED:
        _validate_result(user, run)
        result = run.workflow_result
    response = {'id': run.pk, 'knowledge_base_id': run.knowledge_base_id,
                'status': run.status, 'step_count': run.step_count, 'max_steps': run.max_steps,
                'call_count': run.call_count, 'max_calls': run.max_calls,
                'deadline_at': run.deadline_at.isoformat(), 'result': result}
    _lock_run(run_id, user, candidate.policy_version)
    return response


def _execution_manifest(run, client, prompt):
    """Capture only allowlisted configuration; never copy client credentials."""
    model = {'kind': 'local-test-double', 'artifact_verified': False}
    if isinstance(client, HTTPModelClient):
        model = {'kind': 'private-http', 'provider': client.provider,
                 'model': client.model, 'timeout_seconds': client.timeout,
                 'endpoint_sha256': hashlib.sha256(client.endpoint.encode('utf-8')).hexdigest(),
                 'artifact_verified': False}
        configuration = getattr(client, 'configuration', {})
        for key in ('profile_id', 'binding_revision'):
            value = configuration.get(key) if isinstance(configuration, dict) else None
            if type(value) is int and value > 0:
                model[key] = value
        for key in ('model_revision', 'quantization', 'tokenizer_version'):
            value = configuration.get(key) if isinstance(configuration, dict) else None
            model[key] = (value if isinstance(value, str) and value.strip()
                          and len(value) <= 128 and all(ord(character) >= 32 and ord(character) != 127
                                                       for character in value)
                          else 'unregistered')
    return {'version': 1, 'planner': PLANNER_VERSION,
            'prompt_sha256': hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
            'model': model, 'max_output_tokens': None,
            'reserved_tokens': run.max_tokens, 'token_accounting': 'reserved-estimate',
            'replay_status': 'unreplayable',
            'limitations': ['model_artifacts_unverified', 'sampling_defaults_unregistered',
                            'execution_dependencies_unregistered']}


def _planner_response(user, run, client, prompt):
    request = GenerationRequest(prompt)
    if not hasattr(client, 'stream'):
        # Injected non-streaming fixtures are local-only. Production uses the
        # cancellable private HTTP stream so a silent upstream is still checked.
        return generate(client, request)
    parts = stream_generate(client, request)
    text = []
    try:
        while True:
            _check_planning_run(user, run)
            try:
                part = parts.poll(timeout=1) if hasattr(parts, 'poll') else next(parts)
            except StopIteration:
                break
            _check_planning_run(user, run)
            if part is None:
                continue
            text.append(part)
        return ''.join(text)
    finally:
        if hasattr(parts, 'close'):
            parts.close()


def _execute_model_plan(user, run_id, *, expected_policy_version, client=None, claim=None):
    """Generate, validate, and execute a bounded model plan.

    All execution uses :class:`AgentOrchestrator`; consequently latest
    identity, policy, source, idempotency, step and model-token checks apply to
    every call.  The raw model response is never stored in a checkpoint.
    """

    if not getattr(settings, "MCP_RAG_AGENT_MODEL_PLANNER_ENABLED", False):
        raise PlannerError("planner_disabled")
    if client is not None and not settings.LOCAL_MODE and not isinstance(client, HTTPModelClient):
        raise PlannerError("planner_model_unavailable")
    with transaction.atomic():
        run = _lock_run(run_id, user, expected_policy_version)
        if run.status == AgentRun.Status.COMPLETED:
            _validate_result(user, run)
            return run.workflow_result
        _ensure_active(run)
        if run.status != AgentRun.Status.PENDING:
            raise PlannerError("planner_already_claimed")
        if run.deadline_at <= timezone.now():
            raise PlannerError("planner_deadline_exceeded")
        if run.max_tokens < 8:
            raise PlannerError("planner_budget_exceeded")
        prompt = _planner_prompt(run)
        if client is None:
            client = default_client()
        if client is None or not hasattr(client, 'generate'):
            raise PlannerError('planner_model_unavailable')
        run.execution_manifest = _execution_manifest(run, client, prompt)
        run.save(update_fields=['execution_manifest', 'updated_at'])
        # Claim once before releasing the transaction. A concurrent request
        # cannot invoke the model twice for this run.
        run = advance_run(run.pk, user, expected_policy_version=expected_policy_version,
                          checkpoint={}, steps=1, tokens=run.max_tokens)
        claim["acquired"] = True
    try:
        raw = _planner_response(user, run, client, prompt)
    except (PermissionError, PlannerError):
        raise
    except Exception:
        raise PlannerError("planner_model_unavailable") from None
    planned = parse_plan(raw, knowledge_base_id=run.knowledge_base_id,
                         max_steps=run.max_steps - run.step_count,
                         max_calls=run.max_calls - run.call_count)
    canonical_plan = [{"name": item.call.name, "arguments": item.call.arguments}
                      for item in planned]
    digest = hashlib.sha256(json.dumps(
        canonical_plan, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
    # Account for planning before any model-proposed tool is executed.  The
    # checkpoint stores only a digest and counts, never the raw response.
    advance_run(run.pk, user, expected_policy_version=expected_policy_version,
                checkpoint={"planner": PLANNER_VERSION, "plan_digest": digest,
                            "planned_steps": len(planned)})
    orchestrator = AgentOrchestrator(run_id=run.pk, user=user,
                                     expected_policy_version=expected_policy_version)
    runnable = build_agent_runnable(orchestrator)
    results, argument_sources = [], []
    for item in planned:
        key = f"planner:{digest}:{item.sequence}"
        source_before = _argument_fingerprint(item.call)
        with tracing_context(enabled=False):
            output = runnable.invoke({"name": item.call.name,
                "arguments": item.call.arguments, "idempotency_key": key},
                config={"callbacks": []})
        if source_before != _argument_fingerprint(item.call):
            raise PermissionError('Planner source changed during tool execution')
        argument_sources.append(source_before)
        results.append(output)
    result = {"run_id": run.pk, "planner": PLANNER_VERSION,
              "steps": len(planned), "results": results,
              "token_accounting": "reserved-estimate"}
    validate_current_output(result, user=user, library_id=run.knowledge_base_id)
    result['source_fingerprints'] = _result_sources(result)
    with transaction.atomic():
        run = _lock_run(run.pk, user, expected_policy_version)
        _ensure_active(run)
        validate_current_output(result, user=user, library_id=run.knowledge_base_id)
        if argument_sources != [_argument_fingerprint(item.call) for item in planned]:
            raise PermissionError('Planner source changed before completion')
        if result['source_fingerprints'] != _result_sources(result):
            raise PermissionError('Planner source changed before completion')
        run.workflow_result = result
        run.save(update_fields=["workflow_result", "updated_at"])
        complete_run(run.pk, user, expected_policy_version=expected_policy_version)
    return result


def execute_model_plan(user, run_id, *, expected_policy_version, client=None):
    """Mark a claimed planning failure terminal without discarding usage."""

    claim = {}
    try:
        return _execute_model_plan(user, run_id,
                                   expected_policy_version=expected_policy_version,
                                   client=client, claim=claim)
    except Exception:
        if not claim.get("acquired"):
            raise
        with transaction.atomic():
            failed = AgentRun.objects.select_for_update().filter(
                pk=run_id, user_id=getattr(user, "pk", None),
                status=AgentRun.Status.RUNNING, token_count__gt=0).first()
            if failed is not None:
                # Once claimed, the upstream may have consumed its full
                # ceiling even when JSON parsing or transport fails. Never
                # refund those tokens merely because no tool result exists.
                _settle_agent_quota(failed)
                failed.status = AgentRun.Status.FAILED
                failed.workflow_result = {}
                failed.save(update_fields=["status", "workflow_result", "updated_at"])
        raise
