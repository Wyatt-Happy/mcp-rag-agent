"""Bounded orchestration over durable AgentRun and read-only tool calls."""

from django.db import transaction
from django.utils import timezone

from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import visible_to

from .models import AgentRun, AgentToolCall
from .mcp import MCPClient
from .services import AgentConflict, _lock_actor, _release_agent_quota, authorize_tool_call
from .tools import ToolCall, execute_tool_call, validate_current_output


class AgentOrchestrationError(Exception):
    pass


class AgentOrchestrator:
    def __init__(self, *, run_id, user, expected_policy_version):
        if type(run_id) is not int or run_id < 1:
            raise ValueError('Invalid agent run')
        self.run_id = run_id
        self.user = user
        self.expected_policy_version = expected_policy_version

    def _authorize(self, call, idempotency_key):
        return authorize_tool_call(
            self.run_id, self.user, call,
            expected_policy_version=self.expected_policy_version,
            idempotency_key=idempotency_key)

    def _stored_result(self, invocation):
        if invocation.status == AgentToolCall.Status.COMPLETED:
            if invocation.source_version_ids is None:
                raise PermissionError('Stored tool lineage is not verified')
            return self._record(invocation, result=invocation.result,
                                source_bound=invocation.source_version_ids is not None)
        if invocation.status == AgentToolCall.Status.FAILED:
            raise AgentOrchestrationError(invocation.error_code or 'tool_failed')
        return None

    def _record(self, invocation, result=None, error_code='', source_bound=False):
        failure = None
        with transaction.atomic():
            identity_revision = _lock_actor(self.user)
            candidate = AgentToolCall.objects.select_related('run').get(pk=invocation.pk)
            library = KnowledgeBase.objects.select_for_update().filter(
                pk=candidate.run.knowledge_base_id).first()
            run = AgentRun.objects.select_for_update().get(pk=candidate.run_id)
            row = AgentToolCall.objects.select_for_update().get(pk=invocation.pk)
            if (run.user_id != self.user.pk or run.identity_revision != identity_revision
                    or run.content_retired_at is not None or not library or run.policy_version != self.expected_policy_version
                    or library.policy_version != self.expected_policy_version
                    or not visible_to(self.user, 'read').filter(pk=library.pk).exists()):
                row.status = AgentToolCall.Status.FAILED
                row.error_code = 'authorization_revoked'
                row.completed_at = timezone.now()
                row.save(update_fields=['status', 'error_code', 'completed_at'])
                failure = PermissionError('Current authorization is required')
            # A tool may finish after a concurrent cancel/deadline transition.
            # Never persist its result into a terminal run; doing so would make
            # a cancelled checkpoint replayable and could expose work after the
            # caller's cancellation was committed.
            elif run.status not in {
                    AgentRun.Status.PENDING, AgentRun.Status.RUNNING,
                    AgentRun.Status.PAUSED}:
                row.status = AgentToolCall.Status.FAILED
                row.error_code = 'run_not_active'
                row.completed_at = timezone.now()
                row.save(update_fields=['status', 'error_code', 'completed_at'])
                _release_agent_quota(run)
                failure = AgentOrchestrationError('run_not_active')
            elif row.status == AgentToolCall.Status.FAILED:
                failure = AgentOrchestrationError(row.error_code or 'tool_failed')
            elif run.deadline_at <= timezone.now():
                run.status = AgentRun.Status.FAILED
                _release_agent_quota(run)
                run.save(update_fields=['status', 'updated_at'])
                row.error_code = 'run_deadline_exceeded'
                row.completed_at = timezone.now()
                failure = AgentOrchestrationError(row.error_code)
            elif error_code:
                row.status = AgentToolCall.Status.FAILED
                row.error_code = error_code
                row.completed_at = timezone.now()
                row.save(update_fields=['status', 'error_code', 'completed_at'])
                failure = AgentOrchestrationError(error_code)
            elif not isinstance(result, dict):
                row.status = AgentToolCall.Status.FAILED
                row.error_code = 'tool_result_invalid'
                row.completed_at = timezone.now()
                row.save(update_fields=['status', 'error_code', 'completed_at'])
                failure = AgentOrchestrationError('tool_result_invalid')
            else:
                result = row.result if row.status == 'completed' else result
                try:
                    ids = validate_current_output(result, user=self.user, library_id=library.pk)
                    if row.status == 'completed' and source_bound and row.source_version_ids != ids:
                        raise PermissionError('Tool output is no longer permitted')
                except PermissionError:
                    row.status = 'failed'
                    row.error_code = 'source_unavailable'
                    row.completed_at = timezone.now()
                    failure = PermissionError('Tool output is no longer permitted')
                else:
                    if run.deadline_at <= timezone.now() or (
                            row.status != 'completed' and run.step_count >= run.max_steps):
                        run.status = AgentRun.Status.FAILED
                        _release_agent_quota(run)
                        run.save(update_fields=['status', 'updated_at'])
                        row.error_code = ('run_deadline_exceeded' if run.deadline_at <= timezone.now()
                                          else 'step_budget_exceeded')
                        row.completed_at = timezone.now()
                        failure = AgentOrchestrationError(row.error_code)
                    elif row.status != AgentToolCall.Status.COMPLETED:
                        row.result = result
                        row.source_version_ids = ids if source_bound and row.name != 'entity_lookup' else None
                        row.status = AgentToolCall.Status.COMPLETED
                        row.completed_at = timezone.now()
                        row.save(update_fields=['result', 'source_version_ids', 'status', 'completed_at'])
                        run.step_count += 1
                        run.checkpoint = {'last_tool_call_id': row.pk, 'status': 'completed'}
                        run.checkpoint_sources_known = row.source_version_ids is not None
                        run.status = AgentRun.Status.RUNNING
                        run.save(update_fields=['step_count', 'checkpoint', 'checkpoint_sources_known',
                                                'status', 'updated_at'])
            if failure is not None:
                row.status = AgentToolCall.Status.FAILED
                row.result = {}
                row.save(update_fields=['result', 'status', 'error_code', 'completed_at'])
        if failure is not None:
            raise failure
        return result

    def call_local(self, call, *, idempotency_key):
        invocation = self._authorize(call, idempotency_key)
        stored = self._stored_result(invocation)
        if stored is not None:
            return stored
        try:
            result = execute_tool_call(call, user=self.user)
        except PermissionError:
            self._record(invocation, error_code='authorization_revoked')
        except Exception:
            self._record(invocation, error_code='tool_failed')
        result = self._record(invocation, result=result, source_bound=True)
        return result

    def call_mcp(self, client: MCPClient, call, *, idempotency_key):
        if not isinstance(client, MCPClient):
            raise ValueError('MCP client is required')
        invocation = self._authorize(call, idempotency_key)
        stored = self._stored_result(invocation)
        if stored is not None:
            return stored
        try:
            result = client.call_tool(call)
        except PermissionError:
            self._record(invocation, error_code='authorization_denied')
        except Exception:
            self._record(invocation, error_code='mcp_failed')
        result = self._record(invocation, result=result)
        return result
