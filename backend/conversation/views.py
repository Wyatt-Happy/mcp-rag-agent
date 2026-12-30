"""对话运行和 SSE 传输接口。"""
from __future__ import annotations

import json
import logging
import re
from contextlib import closing
from threading import Event, Lock

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.handlers.asgi import ASGIRequest
from django.db import OperationalError, close_old_connections, connection

from django.http import HttpResponse, JsonResponse, StreamingHttpResponse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from agent_runtime.diagnostics import Fault, report_failure
from knowledge_bases.services import visible_to

from .models import ConversationRun
from .execution import stream_active
from .business_receipts import (
    business_artifacts_projection, business_clarification_projection, business_content_projection,
    business_event_payload, business_hidden_tasks,
)
from .run_artifacts import REVOKED_CODES, active_stream_prefix, build_run_artifacts_map, empty_artifacts
from .turn_tasks import answer_citations, continuation_link, task_snapshot
from .services import (
    RunConflict,
    cancel_revoked_stream,
    cancel_run,
    create_run,
    execute_run_stream,
    pending_stop_event,
    pending_stop_run,
    require_recovery_sources,
    run_events,
    run_status,
    run_control_status,
)
from .asset_access import conversation_asset_guards_enabled
from .clarification import ClarificationConflict, answer_clarification, clarification_reply, pending_clarification

logger = logging.getLogger(__name__)


def _include_activities(request):
    return request.headers.get('X-MCP-Conversation-Activities') == '1'


def _authenticated(request):
    user = getattr(request, 'user', None)
    return (getattr(user, 'is_authenticated', False)
            and getattr(user, 'is_active', False)
            and getattr(user, 'pk', None) is not None)


def _stream_authenticated(request):
    user = getattr(request, 'user', None)
    return (getattr(user, 'is_authenticated', False)
            and getattr(user, 'is_active', False))


def _json_body(request):
    if request.content_type != 'application/json':
        return None
    try:
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('Duplicate request field')
                result[key] = value
            return result
        def invalid_constant(_value):
            raise ValueError('Invalid request value')
        value = json.loads(request.body, object_pairs_hook=unique_object,
                           parse_constant=invalid_constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _event_block(event, payload=None):
    name = {'completed': 'complete', 'milestone': 'activity'}.get(event.event_type, event.event_type) if isinstance(
        event.event_type, str) else 'error'
    if (not isinstance(name, str)
            or re.fullmatch(r'[A-Za-z0-9_.:-]+', name) is None):
        # Persisted rows should already be validated by _emit.  Treat a
        # legacy/corrupt row as a generic error event during replay instead of
        # allowing its value to alter the SSE framing.
        name = 'error'
    return (f'id: {event.sequence}\nevent: {name}\ndata: '
            + json.dumps(event.payload if payload is None else payload, ensure_ascii=False,
                         sort_keys=True, separators=(',', ':'))
            + '\n\n')


def _allow_concurrent_stream_threads():
    """Avoid thread_sensitive=True head-of-line blocking outside in-memory SQLite."""
    db = getattr(settings, 'DATABASES', {}).get('default', {})
    engine = str(db.get('ENGINE', ''))
    name = str(db.get('NAME', ''))
    if 'sqlite' in engine and (name == ':memory:' or 'mode=memory' in name):
        return False
    return not getattr(connection, 'in_atomic_block', False)


class _AsyncEventStream:
    """逐事件跨同步ORM边界，关闭与读取串行，避免完整响应缓存。"""
    def __init__(self, stream, disconnected=None, *, actor=None):
        from documents.workspace import QAQueryTemplate
        self.qa_template = QAQueryTemplate(actor) if actor is not None else None
        self.stream = stream
        self.lock = Lock()
        self.disconnected = disconnected if disconnected is not None else Event()
        self._thread_sensitive = not _allow_concurrent_stream_threads()

    def _next(self):
        with self.lock:
            if self.disconnected.is_set():
                return None
            try:
                if self.qa_template is not None:
                    from documents.workspace import reuse_qa_query
                    with reuse_qa_query(self.qa_template.actor, template=self.qa_template):
                        return next(self.stream, None)
                return next(self.stream, None)
            finally:
                if not self._thread_sensitive:
                    close_old_connections()

    async def __aiter__(self):
        try:
            while True:
                event = await sync_to_async(self._next, thread_sensitive=self._thread_sensitive)()
                if event is None:
                    return
                yield event
        finally:
            self.disconnected.set()
            await sync_to_async(self.close, thread_sensitive=self._thread_sensitive)()

    def close(self):
        # Signal the HTTP poll before waiting for the synchronous iterator's
        # lock, otherwise disconnect would wait for the next upstream token.
        self.disconnected.set()
        with self.lock:
            try:
                self.stream.close()
            finally:
                if not self._thread_sensitive:
                    close_old_connections()


class _SyncEventStream(_AsyncEventStream):
    def __iter__(self):
        return self

    def __next__(self):
        event = self._next()
        if event is None:
            raise StopIteration
        return event


@require_GET
def stream_answer(request):
    if not _stream_authenticated(request):
        return JsonResponse({'detail': 'Authentication required'}, status=401)
    try:
        after = int(request.GET.get('after', 0))
        if getattr(settings, 'MCP_RAG_QA_RECONNECT_GRACE_SECONDS', 0) and request.headers.get('Last-Event-ID'):
            last = int(request.headers['Last-Event-ID'])
            if min(last, after) < 0:
                raise ValueError
            after = max(after, last)
    except (TypeError, ValueError):
        return JsonResponse({'detail': 'Invalid event cursor'}, status=400)
    if after < 0 or after > 2**63 - 1:
        return JsonResponse({'detail': 'Invalid event cursor'}, status=400)
    run_id = request.GET.get('run_id')
    client = getattr(request, 'model_client', None)
    stop_only = False
    if run_id is None:
        return JsonResponse({'detail': 'run_id is required; create runs with POST'}, status=400)
    try:
        run_id = int(run_id)
    except (TypeError, ValueError):
        return JsonResponse({'detail': 'Invalid run id'}, status=400)
    try:
        pending_clarification(request.user, run_id)
        initial_run = run_status(request.user, run_id)
        grace = settings.MCP_RAG_QA_RECONNECT_GRACE_SECONDS if initial_run.task_kind == 'qa' else 0
        if initial_run.status == 'running' and (grace or not stream_active(initial_run)):
            require_recovery_sources(request.user, initial_run)
    except PermissionError:
        # A stop before retrieval completed has no replayable content. Keep
        # stream authorization strict and deliver only the checked receipt.
        if pending_stop_run(request.user, run_id) is None:
            return JsonResponse({'detail': 'Run not found'}, status=404)
        stop_only = True
    except ValueError:
        return JsonResponse({'detail': 'Run not found'}, status=404)

    disconnected = Event()

    def events():
        cursor = after
        outage = False
        if stop_only:
            stopped = pending_stop_event(request.user, run_id)
            if stopped is not None and stopped.sequence > cursor:
                yield _event_block(stopped)
            return

        def render(event):
            nonlocal cursor
            try:
                current = run_status(request.user, run_id)
            except PermissionError:
                # A file can be withdrawn between two already committed events.
                # A rejected frame must never leave an abandoned, resumable run.
                cancel_revoked_stream(request.user, run_id)
                raise
            payload = (None if event.event_type == 'reasoning' and current.error_code in REVOKED_CODES
                       else business_event_payload(request.user, current, event))
            if event.event_type == 'cancelled' and current.error_code in REVOKED_CODES:
                payload = {'reason': 'access_revoked'}
            elif (event.event_type in {'cancelled', 'error'} and isinstance(payload, dict)
                  and current.error_code not in REVOKED_CODES):
                # A retry may itself be interrupted before reaching 'complete'.
                payload = {**payload, **continuation_link(current)}
            block = _event_block(event, payload) if payload is not None else None
            cursor = event.sequence
            return block

        execute = execute_run_stream
        if grace:
            from .retained_stream import retained_execution, subscriber_seen
            execute = retained_execution(initial_run, grace, execute_run_stream)
        while not disconnected.is_set():
            try:
                current = run_status(request.user, run_id)
                stale = current.status == ConversationRun.Status.RUNNING and not stream_active(current)
                if stale:
                    require_recovery_sources(request.user, current)
                elif grace and current.status == ConversationRun.Status.RUNNING:
                    subscriber_seen(current, grace)
                for event in run_events(request.user, run_id, after=cursor):
                    if (block := render(event)) is not None:
                        yield block
                if current.status not in {ConversationRun.Status.QUEUED, ConversationRun.Status.RUNNING}:
                    return
                if current.status == ConversationRun.Status.QUEUED or stale:
                    with closing(execute(
                            run_id, request.user, client=client,
                            disconnected=disconnected)) as execution:
                        for event in execution:
                            if event is None:
                                yield ': heartbeat\n\n'
                            elif event.sequence > cursor:
                                try:
                                    block = render(event)
                                except PermissionError:
                                    if event.event_type in {'cancelled', 'error'}:
                                        yield _event_block(pending_stop_event(request.user, run_id) or type(event)(
                                            sequence=event.sequence, event_type='cancelled',
                                            payload={'reason': 'access_revoked'}))
                                    return
                                if block is not None:
                                    yield block
                    if run_status(request.user, run_id).status not in {
                            ConversationRun.Status.QUEUED, ConversationRun.Status.RUNNING}:
                        return
            except RunConflict:
                # A second request may have claimed the lease. Follow its events.
                pass
            except PermissionError:
                stopped = pending_stop_event(request.user, run_id)
                if stopped is not None and stopped.sequence > cursor:
                    yield _event_block(stopped)
                return
            except OperationalError as error:
                # Keep the same cursor until storage is available again.
                if not outage:
                    report_failure(Fault.DATABASE, error, run=run_id, logger=logger)
                outage = True
            else:
                outage = False
            yield ': heartbeat\n\n'
            disconnected.wait(min(.5, grace / 3) if grace else 1)

    stream_type = _AsyncEventStream if isinstance(request, ASGIRequest) else _SyncEventStream
    stream = stream_type(events(), disconnected, actor=request.user)
    response = StreamingHttpResponse(stream, content_type='text/event-stream')
    response['Cache-Control'] = 'private, no-store, no-cache'
    response['X-Accel-Buffering'] = 'no'
    response['X-Run-ID'] = str(run_id)
    return response


@require_POST
@csrf_protect
def create_run_endpoint(request):
    from model_gateway.configuration import ModelConfigurationChanged
    from .project_workspaces import ConversationProjectConflict
    from .text_configuration import TextConfigurationConflict
    if not _authenticated(request):
        return JsonResponse({'detail': 'Authentication required'}, status=401)
    body = _json_body(request) or {}
    if (getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) is True
            and set(body) - {'question', 'conversation_id', 'scope_selection', 'task_kind', 'skill_selection', 'model_choice'}):
        return JsonResponse({'detail': 'Automatic scope does not accept client overrides'}, status=400)
    try:
        run = create_run(
            request.user, body.get('question', ''),
            task_kind=body.get('task_kind', 'qa'),
            skill_selection=body.get('skill_selection'),
            model_choice=body.get('model_choice'),
            knowledge_base_id=body.get('knowledge_base_id'),
            token_budget=body.get('token_budget', 512),
            conversation_id=body.get('conversation_id'),
            temporal_mode=body.get('temporal_mode', 'current'),
            as_of=body.get('as_of'),
            applicability_context={key: body[key] for key in (
                'applicable_project_id', 'region_code', 'purpose_code') if key in body},
            **({'scope_selection': body['scope_selection']} if 'scope_selection' in body else {}),
        )
    except PermissionError:
        return JsonResponse({'detail': 'Knowledge base is not available'}, status=404)
    except (ConversationProjectConflict, TextConfigurationConflict, ModelConfigurationChanged) as error:
        return JsonResponse({'detail': str(error)}, status=409)
    except RunConflict as error:
        detail = ('Model budget unavailable'
                  if str(error) == 'Model budget unavailable'
                  else 'Too many active requests')
        return JsonResponse({'detail': detail}, status=429)
    except ValueError as error:
        return JsonResponse({'detail': str(error)}, status=400)
    return JsonResponse({'id': run.pk, 'status': run.status,
                         'conversation_id': run.conversation_id,
                          'knowledge_base_id': None if run.scope_mode == 'auto' else run.conversation.knowledge_base_id,
                          'scope_mode': run.scope_mode})


@require_GET
def run_status_endpoint(request, pk):
    if not _authenticated(request):
        return JsonResponse({'detail': 'Authentication required'}, status=401)
    try:
        pending = pending_clarification(request.user, int(pk))
        run = run_status(request.user, int(pk))
        if run.status != 'awaiting_input':
            pending = None
        elif pending is None:
            pending = pending_clarification(request.user, int(pk))
            run = run_status(request.user, int(pk))
            if run.status != 'awaiting_input':
                pending = None
        active = stream_active(run)
        if run.status == 'running' and not active:
            require_recovery_sources(request.user, run)
    except PermissionError:
        stopped = pending_stop_run(request.user, int(pk))
        if stopped is not None:
            # A status poll can race the stop notification. Only show the
            # public step markers, never replay task input or generated text.
            artifacts = empty_artifacts(include_activities=_include_activities(request))
            markers = build_run_artifacts_map(request.user, [stopped]).get(stopped.pk, {})
            artifacts['steps'] = [{k: v for k, v in step.items()
                                   if k in {'step_id', 'task_id', 'elapsed_ms', 'status', 'result'}}
                                  for step in markers.get('steps', [])]
            response = JsonResponse({
                'id': stopped.pk, 'status': 'cancelled', 'error_code': 'cancelled',
                'last_event_sequence': stopped.last_event_sequence, **continuation_link(stopped),
                'answer': '', 'citations': [], 'tasks': [], 'artifacts': artifacts,
                'pending_clarification': None, 'clarification_reply': None,
                'stream_prefix': None, 'stream_active': False,
            })
            response['Cache-Control'] = 'private, no-store'
            return response
        if conversation_asset_guards_enabled():
            try:
                response = JsonResponse(run_control_status(request.user, int(pk)))
                response['Cache-Control'] = 'private, no-store'
                return response
            except (PermissionError, ValueError):
                pass
        return JsonResponse({'detail': 'Run not found'}, status=404)
    except ValueError:
        return JsonResponse({'detail': 'Run not found'}, status=404)
    tasks = task_snapshot(run, through=run.last_event_sequence)
    include_activities = _include_activities(request)
    artifacts = build_run_artifacts_map(request.user, [run], include_activities=include_activities).get(
        run.pk, empty_artifacts(include_activities=include_activities))
    denied = business_hidden_tasks(request.user, run)
    answer, citations, tasks = business_content_projection(run.answer, run.citations, tasks, denied)
    artifacts = business_artifacts_projection(artifacts, denied)
    response = JsonResponse({
        'id': run.pk, 'status': run.status, 'answer': answer,
        'citations': answer_citations(citations, tasks), 'error_code': run.error_code,
        **continuation_link(run),
        'last_event_sequence': run.last_event_sequence,
        'pending_clarification': business_clarification_projection(pending, denied),
        'clarification_reply': clarification_reply(run, hidden_tasks=denied),
        'tasks': tasks, 'artifacts': artifacts,
        'stream_prefix': active_stream_prefix(request.user, run, tasks),
        'stream_active': active,
    })
    response['Cache-Control'] = 'private, no-store'
    return response


@require_GET
def run_artifacts_endpoint(request, pk):
    if not _authenticated(request):
        response = JsonResponse({'detail': 'Authentication required'}, status=401)
    else:
        try:
            run = run_status(request.user, int(pk))
        except (PermissionError, ValueError):
            response = JsonResponse({'detail': 'Run not found'}, status=404)
        else:
            include_activities = _include_activities(request)
            artifacts = build_run_artifacts_map(request.user, [run], include_activities=include_activities).get(
                run.pk, empty_artifacts(include_activities=include_activities))
            response = JsonResponse(business_artifacts_projection(artifacts, business_hidden_tasks(request.user, run)))
    response['Cache-Control'] = 'private, no-store'
    return response


@require_POST
@csrf_protect
def run_clarification_answer_endpoint(request, pk, request_id):
    from django.db import DatabaseError
    from operations.quota import QuotaError
    from operations.resource_pressure import ResourcePressureError
    if not _authenticated(request):
        response = JsonResponse({'detail': 'Authentication required'}, status=401)
    else:
        body = _json_body(request) if len(request.body) <= 32768 else None
        if request.META.get('QUERY_STRING') or body is None or set(body) != {'expected_revision', 'option_ids', 'text'}:
            response = JsonResponse({'detail': 'Invalid clarification answer'}, status=400)
        else:
            try:
                receipt = answer_clarification(request.user, int(pk), request_id, **body)
            except PermissionError:
                response = JsonResponse({'detail': 'Run not found'}, status=404)
            except ClarificationConflict as error:
                response = JsonResponse({'detail': str(error)}, status=409)
            except (QuotaError, RunConflict):
                response = JsonResponse({'detail': 'Model budget unavailable'}, status=429)
            except ResourcePressureError as error:
                response = JsonResponse({'detail': error.code}, status=503)
            except (TypeError, ValueError):
                response = JsonResponse({'detail': 'Invalid clarification answer'}, status=400)
            except DatabaseError as error:
                report_failure(Fault.DATABASE, error, run=int(pk), logger=logger)
                response = JsonResponse({'detail': 'Clarification temporarily unavailable'}, status=503)
            else:
                response = JsonResponse(receipt, status=202)
    response['Cache-Control'] = 'private, no-store'
    return response


@require_POST
@csrf_protect
def run_cancel_endpoint(request, pk):
    if not _authenticated(request):
        return JsonResponse({'detail': 'Authentication required'}, status=401)
    try:
        run = cancel_run(request.user, int(pk))
    except PermissionError:
        return JsonResponse({'detail': 'Run not found'}, status=404)
    except ValueError as error:
        return JsonResponse({'detail': str(error)}, status=409)
    link = continuation_link(run) if run.error_code not in REVOKED_CODES else {}
    return JsonResponse({'id': run.pk, 'status': run.status, **link})


@require_GET
def conversation_list_endpoint(request):
    from .services import conversation_list
    sidebar = 'view' in request.GET
    if not _authenticated(request):
        response = JsonResponse({'detail': 'Authentication required'}, status=401)
        if sidebar:
            response['Cache-Control'] = 'private, no-store'
        return response
    if sidebar:
        from .history import conversation_sidebar
        try:
            if (getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) is not True
                    or request.GET.getlist('view') != ['sidebar']
                    or set(request.GET) - {'view', 'cursor'}
                    or len(request.GET.getlist('cursor')) > 1):
                raise ValueError('Invalid sidebar parameters')
            result = conversation_sidebar(request.user, cursor=request.GET.get('cursor'))
            status = 200
        except PermissionError:
            result, status = {'detail': 'Conversation not found'}, 404
        except (TypeError, ValueError):
            result, status = {'detail': 'Invalid sidebar request'}, 400
        response = JsonResponse(result, status=status)
        response['Cache-Control'] = 'private, no-store'
        return response
    automatic = getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) is True
    if automatic and 'knowledge_base_id' in request.GET:
        return JsonResponse({'detail': 'Automatic history does not accept library overrides'}, status=400)
    try:
        result = conversation_list(request.user, None if automatic else int(request.GET.get('knowledge_base_id', '')),
                                   before=int(request.GET['before']) if 'before' in request.GET else None)
    except (PermissionError, TypeError, ValueError):
        return JsonResponse({'detail': 'Conversation not found'}, status=404)
    return JsonResponse(result)


@require_http_methods(['GET', 'DELETE'])
@csrf_protect
def conversation_history_endpoint(request, pk):
    from .services import conversation_history
    deleting = request.method == 'DELETE'
    if not _authenticated(request):
        response = JsonResponse({'detail': 'Authentication required'}, status=401)
        if deleting:
            response['Cache-Control'] = 'private, no-store'
        return response
    if deleting:
        from .history import delete_conversation
        try:
            if request.META.get('QUERY_STRING') or request.body:
                raise ValueError('Invalid deletion parameters')
            delete_conversation(request.user, pk)
        except PermissionError:
            response = JsonResponse({'detail': 'Conversation not found'}, status=404)
        except RunConflict:
            response = JsonResponse({'detail': '请先停止生成，再删除'}, status=409)
        except (TypeError, ValueError):
            response = JsonResponse({'detail': 'Invalid deletion request'}, status=400)
        else:
            response = HttpResponse(status=204)
        response['Cache-Control'] = 'private, no-store'
        return response
    automatic = getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) is True
    if automatic and 'knowledge_base_id' in request.GET:
        return JsonResponse({'detail': 'Automatic history does not accept library overrides'}, status=400)
    try:
        result = conversation_history(request.user, pk,
                                      knowledge_base_id=None if automatic else int(request.GET.get('knowledge_base_id', '')),
                                      before=int(request.GET['before']) if 'before' in request.GET else None,
                                      include_activities=_include_activities(request))
    except (PermissionError, TypeError, ValueError):
        return JsonResponse({'detail': 'Conversation not found'}, status=404)
    response = JsonResponse(result)
    response['Cache-Control'] = 'private, no-store'
    return response
