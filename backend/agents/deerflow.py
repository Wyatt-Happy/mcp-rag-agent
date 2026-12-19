"""Optional, execution-local bridge to the pinned DeerFlow knowledge tool.

No existing application entry imports this module. The host must explicitly
install the optional extension and preregister a normal authorized search call.
"""
import asyncio
from contextvars import ContextVar
from copy import deepcopy
import re

from asgiref.sync import sync_to_async
from django.db import transaction
from django.utils import timezone

from ingestion.models import ContentChunk
from ingestion.publication import publishable_artifacts

from .models import AgentRun, AgentToolCall
from .orchestrator import AgentOrchestrator
from .services import (_active_user, _ensure_active, _fingerprint, _lock_run,
                       _require_agent_quota)
from .tools import (ToolCall, _read_standard_context, _scope_from_filters,
                    _validated_standard_scope, validate_current_output, validate_tool_call)


_ERROR = 'DeerFlow knowledge evidence is unavailable'
_binding = ContextVar('mcp_rag_deerflow_binding', default=None)


class DeerFlowCompatibilityError(Exception):
    """A fixed host failure, without internal provider or resource details."""


def _scope(scope, library_id):
    from deerflow.knowledge_scope import execution_scope

    if scope is None:
        return None
    if (type(scope) is not dict or type(scope.get('version')) is not int
            or scope['version'] != 1
            or set(scope) - {'version', 'mode', 'dataset_ids', 'document_filters'}
            or scope.get('document_filters') not in (None, [])):
        raise PermissionError(_ERROR)
    if scope.get('mode') == 'selected':
        if scope.get('dataset_ids') != [f'kb:{library_id}']:
            raise PermissionError(_ERROR)
    elif scope.get('mode') not in {'all', 'disabled'}:
        raise PermissionError(_ERROR)
    elif scope.get('dataset_ids') not in (None, []):
        raise PermissionError(_ERROR)
    return execution_scope(deepcopy(scope))


def _call(run, query):
    if not isinstance(run.workflow_input, dict):
        raise PermissionError(_ERROR)
    filters = run.workflow_input.get('standard_scope')
    if filters is not None and _validated_standard_scope(filters) is None:
        raise PermissionError(_ERROR)
    call = ToolCall('search', {'q': query, 'knowledge_base_id': run.knowledge_base_id,
                               'top_k': 20, 'filters': deepcopy(filters) if filters is not None else {}})
    if not validate_tool_call(call, audience='mcp-rag',
                              scope=frozenset({f'kb:{run.knowledge_base_id}'})):
        raise PermissionError(_ERROR)
    return call


def _locked(binding):
    """Use the existing actor/library/run/call order, inside a short transaction."""
    if not binding['active']:
        raise PermissionError(_ERROR)
    run = _lock_run(binding['run_id'], binding['user'], binding['policy_version'])
    _ensure_active(run)
    _require_agent_quota(run)
    if (run.deadline_at <= timezone.now() or run.call_count > run.max_calls
            or run.step_count > run.max_steps or run.token_count > run.max_tokens):
        raise PermissionError(_ERROR)
    invocation = AgentToolCall.objects.select_for_update().filter(
        pk=binding['invocation_id'], run=run).first()
    call = _call(run, binding['query'])
    if (invocation is None or invocation.name != 'search'
            or invocation.arguments_digest != _fingerprint({'name': call.name, 'arguments': call.arguments})
            or invocation.status not in {'authorized', 'completed'}
            or binding.get('key', invocation.idempotency_key) != invocation.idempotency_key):
        raise PermissionError(_ERROR)
    return run, invocation, call


@transaction.atomic
def _prepare(user, run_id, invocation_id, query, scope):
    if (not _active_user(user) or type(run_id) is not int or not 0 < run_id < 2**63
            or type(invocation_id) is not int or not 0 < invocation_id < 2**63
            or not isinstance(query, str) or not query.strip() or len(query) > 2000):
        raise PermissionError(_ERROR)
    policy_version = AgentRun.objects.filter(pk=run_id, user=user).values_list(
        'policy_version', flat=True).first()
    binding = {'active': True, 'user': user, 'run_id': run_id,
               'invocation_id': invocation_id, 'query': query.strip(),
               'policy_version': policy_version, 'result': None, 'snapshot': None}
    run, invocation, call = _locked(binding)
    # Current search results do not carry their original artifact binding.
    # A new execution must never manufacture it for an old completed call.
    if invocation.status != AgentToolCall.Status.AUTHORIZED:
        raise PermissionError(_ERROR)
    binding.update(key=invocation.idempotency_key, library_id=run.knowledge_base_id,
                   scope=_scope(scope, run.knowledge_base_id), call=call)
    return binding


def _page(chunk):
    """A native PDF's recorded physical page; absent for unknown/Office pages."""
    artifact = chunk.parse_artifact
    record = artifact.processing_record
    page = chunk.locator.get('page')
    if (not chunk.version.document.name.lower().endswith('.pdf')
            or artifact.task.parser != 'pdf' or not isinstance(record, dict)
            or record.get('schema_version') != 'pdf_evidence/v1'
            or record.get('parser') != 'pdfplumber'
            or record.get('parser_version') != artifact.parser_version
            or not artifact.parser_version.startswith('pdfplumber-')
            or type(page) is not int or page < 1
            or type(record.get('page_count')) is not int
            or not isinstance(record.get('pages'), list)
            or record['page_count'] != len(record['pages']) or page > record['page_count']
            or not chunk.source_spans):
        return None
    if any(not isinstance(item, dict) or type(item.get('page')) is not int
           or item['page'] != number for number, item in enumerate(record['pages'], 1)):
        return None
    if any(not isinstance(span, dict) or type(span.get('page')) is not int
           or not 0 < span['page'] <= record['page_count'] for span in chunk.source_spans):
        return None
    # A cross-page block retains its full spans, without claiming a single page.
    if {span['page'] for span in chunk.source_spans} != {page}:
        return None
    return page


@transaction.atomic
def _snapshot(binding, result):
    run, invocation, call = _locked(binding)
    if (invocation.status != AgentToolCall.Status.COMPLETED
            or invocation.source_version_ids is None
            or _fingerprint(invocation.result) != _fingerprint(result)
            or not isinstance(result, dict) or set(result) != {'results', 'truncated'}
            or type(result['truncated']) is not bool
            or not isinstance(result['results'], list) or len(result['results']) > 20):
        raise PermissionError(_ERROR)
    ids = validate_current_output(result, user=binding['user'], library_id=run.knowledge_base_id)
    if _fingerprint(ids) != _fingerprint(invocation.source_version_ids):
        raise PermissionError(_ERROR)
    snapshot = []
    for row in result['results']:
        reference = row.get('chunk_id') if isinstance(row, dict) else None
        match = re.fullmatch(r'evidence:([1-9][0-9]{0,18})', reference) if isinstance(reference, str) else None
        if match is None or int(match[1]) >= 2**63:
            raise PermissionError(_ERROR)
        chunk = ContentChunk.objects.select_related(
            'version__document__knowledge_base__project__organization', 'parse_artifact__task').filter(
                pk=int(match[1]), is_current=True,
                version__status='searchable', version__deletion_request__isnull=True,
                version__document__knowledge_base_id=run.knowledge_base_id).first()
        if chunk is None or chunk.parse_artifact_id is None:
            raise PermissionError(_ERROR)
        artifact = chunk.parse_artifact
        version = chunk.version
        document = version.document
        library = document.knowledge_base
        if (type(row.get('version_id')) is not int or row['version_id'] != version.pk
                or row.get('text') != chunk.text or row.get('content_kind') != chunk.content_kind
                or _fingerprint(row.get('locator')) != _fingerprint(chunk.locator)
                or not isinstance(chunk.locator, dict) or not isinstance(chunk.source_spans, list)
                or not isinstance(chunk.text, str) or not chunk.text.strip()
                or not isinstance(document.name, str) or not document.name.strip()
                or not isinstance(library.name, str) or not library.name.strip()
                or artifact.task.version_id != version.pk
                or type(artifact.task.generation) is not int or artifact.task.generation < 1
                or artifact.parser_version != chunk.parser_version
                or chunk.parser_version in {'', 'unknown'}
                or not isinstance(version.sha256, str) or re.fullmatch(r'[a-f0-9]{64}', version.sha256) is None
                or artifact.source_sha256 != version.sha256
                or not publishable_artifacts().filter(pk=artifact.pk).exists()):
            raise PermissionError(_ERROR)
        if _fingerprint(row.get('standard_context')) != _fingerprint(_read_standard_context(
                binding['user'], version.pk, library.pk, _scope_from_filters(call.arguments['filters']))):
            raise PermissionError(_ERROR)
        snapshot.append(deepcopy({
            'user_id': run.user_id, 'identity_revision': run.identity_revision,
            'policy_version': run.policy_version, 'run_id': run.pk, 'invocation_id': invocation.pk,
            'organization_id': library.project.organization_id, 'project_id': library.project_id,
            'organization_policy_version': library.project.organization.policy_version,
            'project_policy_version': library.project.policy_version,
            'knowledge_base_id': library.pk, 'knowledge_base_name': library.name,
            'document_id': document.pk, 'document_name': document.name,
            'version_id': version.pk, 'version': version.version,
            'evidence_id': chunk.evidence_reference, 'chunk_id': chunk.chunk_id,
            'parse_artifact_id': artifact.pk, 'parse_task_id': artifact.task_id,
            'generation': artifact.task.generation, 'source_sha256': artifact.source_sha256,
            'parser_version': chunk.parser_version, 'render_version': artifact.render_version,
            'artifact_fingerprint': _fingerprint({
                'processing_record': artifact.processing_record, 'quality_status': artifact.quality_status,
                'quality_flags': artifact.quality_flags, 'render_version': artifact.render_version}),
            'text': chunk.text, 'locator': chunk.locator, 'source_spans': chunk.source_spans,
            'content_kind': chunk.content_kind, 'section_path': chunk.section_path,
            'table_data': chunk.table_data, 'standard_context': row.get('standard_context'),
            'page': _page(chunk),
        }))
    if (not binding['active'] or run.deadline_at <= timezone.now()
            or validate_current_output(result, user=binding['user'],
                                       library_id=run.knowledge_base_id) != ids):
        raise PermissionError(_ERROR)
    return snapshot


def _execute_local(binding):
    with transaction.atomic():
        run, invocation, call = _locked(binding)
        if invocation.status == 'completed' and binding['snapshot'] is None:
            raise PermissionError(_ERROR)
    if binding['snapshot'] is None:
        result = AgentOrchestrator(run_id=run.pk, user=binding['user'],
            expected_policy_version=run.policy_version).call_local(call, idempotency_key=binding['key'])
        snapshot = _snapshot(binding, result)
        if not binding['active']:
            raise PermissionError(_ERROR)
        binding['result'], binding['snapshot'] = deepcopy(result), snapshot
    else:
        _revalidate(binding)
    return binding['snapshot']


def _revalidate(binding):
    if (binding['snapshot'] is None or not binding['active']
            or _fingerprint(_snapshot(binding, binding['result'])) != _fingerprint(binding['snapshot'])):
        raise PermissionError(_ERROR)


def _retrieval(snapshot):
    from deerflow.knowledge import KnowledgeSource, RetrievalHit, RetrievalResult

    return RetrievalResult(hits=[RetrievalHit(content=row['text'], source=KnowledgeSource(
        provider='mcp-rag', title=row['document_name'], excerpt=row['text'].strip(),
        dataset_name=row['knowledge_base_name'], page=row['page'])) for row in snapshot])


async def _search_scoped(query, *, context):
    from deerflow.knowledge import KnowledgeRequestContext

    binding = _binding.get()
    if (binding is None or not binding['active'] or not isinstance(context, KnowledgeRequestContext)
            or not isinstance(context.user_id, str) or context.user_id in {'', 'default'}
            or context.user_id != str(binding['user'].pk) or query != binding['query']
            or _scope(context.scope, binding['library_id']) != binding['scope']
            or context.scope is not None and context.scope.get('mode') == 'disabled'):
        raise PermissionError(_ERROR)
    async with binding['lock']:
        try:
            snapshot = await sync_to_async(_execute_local, thread_sensitive=True)(binding)
            if not binding['active']:
                raise PermissionError(_ERROR)
            return _retrieval(snapshot)
        except Exception:
            binding['active'] = False
            binding['snapshot'], binding['result'] = None, None
            raise PermissionError(_ERROR) from None


def _project(binding, message, tool_call_id):
    from deerflow.knowledge import RetrievalResult, sources_from_messages
    from deerflow.knowledge.sources import format_result, prune_sources
    from langchain_core.messages import ToolMessage

    if (not isinstance(message, ToolMessage) or message.name != 'knowledge_search'
            or message.tool_call_id != tool_call_id or message.status != 'success'
            or not isinstance(message.content, str) or message.content.startswith('Error:')
            or not isinstance(message.artifact, dict) or binding['snapshot'] is None):
        raise PermissionError(_ERROR)
    result = _retrieval(binding['snapshot'])
    content, artifact = format_result(result)
    if (message.content != content or _fingerprint(message.artifact) != _fingerprint(artifact)
            or type(message.artifact.get('knowledge_sources_version')) is not int):
        raise PermissionError(_ERROR)
    content, artifact = prune_sources(message.content, message.artifact)
    if message.content != content or _fingerprint(message.artifact) != _fingerprint(artifact):
        raise PermissionError(_ERROR)
    # Derive the actual formatter's truncated identity for each hit. Never use
    # ordinal alignment or approximate text to identify a final emitted source.
    candidates = {}
    for hit, row in zip(result.hits, binding['snapshot'], strict=True):
        content, artifact = format_result(RetrievalResult(hits=[hit]))
        sources = sources_from_messages([{'type': 'tool', 'content': content, 'artifact': artifact}])
        if len(sources) != 1:
            raise PermissionError(_ERROR)
        source = sources[0]
        candidates.setdefault(source.id, []).append((source.model_dump(mode='json'), row))
    projection = {}
    sources = sources_from_messages([message])
    if len(sources) != len(message.artifact.get('knowledge_sources', [])):
        raise PermissionError(_ERROR)
    for source in sources:
        matches = candidates.get(source.id, [])
        if (len(matches) != 1
                or _fingerprint(matches[0][0]) != _fingerprint(source.model_dump(mode='json'))):
            raise PermissionError(_ERROR)
        projection[source.id] = deepcopy(matches[0][1])
    if result.hits and not projection:
        raise PermissionError(_ERROR)
    return projection


async def execute_deerflow_search(*, user, run_id, invocation_id, query, scope=None):
    """Execute one host-preregistered search; return private message and lineage."""
    binding = token = None
    try:
        binding = await sync_to_async(_prepare, thread_sensitive=True)(
            user, run_id, invocation_id, query, deepcopy(scope))
        binding['lock'] = asyncio.Lock()
        token = _binding.set(binding)
        from deerflow.config.app_config import AppConfig
        from deerflow.extensions import EXTENSION_SNAPSHOT_CONTEXT_KEY, ExtensionSpec, load_extensions
        from deerflow.knowledge.tools import knowledge_search_tool
        from deerflow.knowledge_scope import KNOWLEDGE_SCOPE_RUNTIME_KEY
        from langchain_core.messages import AIMessage
        from langgraph.graph import END, START, MessagesState, StateGraph
        from langgraph.prebuilt import ToolNode
        from langsmith import tracing_context

        loaded, diagnostics = load_extensions([ExtensionSpec(use='mcp_rag_deerflow:install', required=True)])
        if diagnostics or len(loaded.knowledge_providers) != 1:
            raise PermissionError(_ERROR)
        app_config = AppConfig.model_validate({
            'sandbox': {'use': 'deerflow.sandbox.local:LocalSandboxProvider'},
            'knowledge_base': {'enabled': True, 'scope_selection_enabled': True},
            'tools': [{'name': 'knowledge_search', 'group': 'knowledge',
                       'use': 'deerflow.knowledge.tools:knowledge_search_tool', 'provider': 'mcp-rag'}],
            'memory': {'enabled': False},
        })
        builder = StateGraph(MessagesState, context_schema=dict)
        builder.add_node('tools', ToolNode([knowledge_search_tool]))
        builder.add_edge(START, 'tools')
        builder.add_edge('tools', END)
        tool_call_id = f'df01:{invocation_id}'
        with tracing_context(enabled=False):
            result = await builder.compile().ainvoke(
                {'messages': [AIMessage(content='', tool_calls=[{
                    'id': tool_call_id, 'name': 'knowledge_search', 'args': {'query': binding['query']}}])]},
                config={'callbacks': []}, context={
                    'user_id': str(user.pk), KNOWLEDGE_SCOPE_RUNTIME_KEY: deepcopy(binding['scope']),
                    'app_config': app_config, EXTENSION_SNAPSHOT_CONTEXT_KEY: loaded})
        message = result['messages'][-1]
        projection = _project(binding, message, tool_call_id)
        await sync_to_async(_revalidate, thread_sensitive=True)(binding)
        return {'message': message, 'sources': projection}
    except Exception:
        raise DeerFlowCompatibilityError(_ERROR) from None
    finally:
        if binding is not None:
            binding['active'] = False
            binding['snapshot'], binding['result'] = None, None
        if token is not None:
            _binding.reset(token)
