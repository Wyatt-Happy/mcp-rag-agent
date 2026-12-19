"""Small, fail-closed MCP JSON-RPC client for the read-only agent boundary.

The MCP endpoint is only a transport boundary.  It never becomes the caller
and it never becomes the owner of a knowledge base.  A request therefore
carries two scopes: the caller's currently-authorized scope and the endpoint
allowlist.  Calls run in their intersection and an empty intersection is a
hard denial.
"""

from dataclasses import dataclass
import json
import re
import urllib.parse
import urllib.request
from typing import Protocol

from .tools import (
    ToolCall,
    ToolPolicy,
    validate_tool_call,
    validate_tool_result,
)


class MCPError(Exception):
    pass


_SCOPE = re.compile(r"^kb:([1-9][0-9]*)$")


def _scope(value, *, required=True):
    """Normalize a typed knowledge-base scope without accepting wildcards."""
    if type(value) is not frozenset or (required and not value):
        raise ValueError('MCP scope is required')
    for item in value:
        if not isinstance(item, str) or _SCOPE.fullmatch(item) is None:
            raise ValueError('MCP scope is invalid')
    return value


def intersect_scopes(caller_scope, endpoint_scope):
    """Return the only scope an endpoint may use for a caller.

    The endpoint allowlist can narrow a caller's authorization, never expand
    it.  Empty scope is intentionally returned so callers can fail closed at
    the boundary where a request is dispatched.
    """
    caller = _scope(caller_scope)
    endpoint = _scope(endpoint_scope, required=False)
    return frozenset(caller.intersection(endpoint))


@dataclass(frozen=True)
class AuthorizationContext:
    """Caller/resource binding carried through a read-only MCP operation.

    ``resource_owner_id`` is metadata for the downstream resource lookup; it
    does not grant the caller that user's permissions.  Only the intersection
    of ``caller_scope`` and ``endpoint_scope`` is effective.
    """

    caller_id: int
    resource_owner_id: int
    caller_scope: frozenset
    endpoint_scope: frozenset
    policy_version: int

    def __post_init__(self):
        if (type(self.caller_id) is not int or self.caller_id < 1
                or type(self.resource_owner_id) is not int
                or self.resource_owner_id < 1
                or type(self.policy_version) is not int
                or self.policy_version < 1):
            raise ValueError('Invalid authorization context')
        _scope(self.caller_scope)
        _scope(self.endpoint_scope, required=False)

    @property
    def effective_scope(self):
        return intersect_scopes(self.caller_scope, self.endpoint_scope)

    def permits(self, knowledge_base_id):
        return (type(knowledge_base_id) is int and knowledge_base_id > 0
                and f'kb:{knowledge_base_id}' in self.effective_scope)


@dataclass(frozen=True)
class ServiceAccountBinding:
    """Short-lived machine identity checked at every MCP call boundary."""

    account_id: int
    credential_revision: int
    scope: str

    def __post_init__(self):
        if (type(self.account_id) is not int or self.account_id < 1
                or type(self.credential_revision) is not int
                or self.credential_revision < 1
                or not isinstance(self.scope, str) or not self.scope.strip()):
            raise ValueError('Invalid MCP service account binding')


class MCPTransport(Protocol):
    def request(self, message, *, timeout): ...


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        raise MCPError('MCP redirects are disabled')


class HttpMCPTransport:
    """Explicit HTTP JSON-RPC transport; credentials never enter tool input."""

    def __init__(self, endpoint, *, bearer_token=''):
        parsed = urllib.parse.urlparse(endpoint)
        if (parsed.scheme not in {'http', 'https'} or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError('Invalid MCP endpoint')
        if (not isinstance(bearer_token, str)
                or any(character in bearer_token for character in '\r\n')
                or len(bearer_token) > 4096):
            raise ValueError('Invalid MCP credential')
        self.endpoint = endpoint
        self.bearer_token = bearer_token
        self._opener = urllib.request.build_opener(_NoRedirect)

    def request(self, message, *, timeout):
        encoded = json.dumps(message, ensure_ascii=False, separators=(',', ':')).encode()
        request = urllib.request.Request(
            self.endpoint, data=encoded, method='POST',
            headers={'Content-Type': 'application/json', 'Accept': 'application/json'})
        if self.bearer_token:
            request.add_header('Authorization', f'Bearer {self.bearer_token}')
        try:
            with self._opener.open(request, timeout=timeout) as response:
                raw = response.read(1024 * 1024 + 1)
        except Exception as exc:
            raise MCPError('MCP transport failed') from exc
        if 'id' not in message:
            return {}
        if len(raw) > 1024 * 1024:
            raise MCPError('MCP response is too large')
        try:
            result = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MCPError('MCP response is not JSON') from exc
        if not isinstance(result, dict):
            raise MCPError('MCP response must be an object')
        return result


class MCPClient:
    protocol_version = '2025-06-18'

    def __init__(self, transport, *, allowed_tools=None, scope=frozenset(),
                 caller_scope=None, endpoint_scope=None,
                 authorization_context=None, scope_resolver=None,
                 service_account=None,
                 audience='mcp-rag', max_calls=8, timeout=10):
        if not hasattr(transport, 'request'):
            raise ValueError('MCP transport is required')
        if caller_scope is None:
            caller_scope = scope
        if endpoint_scope is None:
            endpoint_scope = scope
        _scope(caller_scope)
        _scope(endpoint_scope, required=False)
        if authorization_context is not None and not isinstance(
                authorization_context, AuthorizationContext):
            raise ValueError('MCP authorization context is invalid')
        if scope_resolver is not None and not callable(scope_resolver):
            raise ValueError('MCP scope resolver is invalid')
        if service_account is not None and not isinstance(
                service_account, ServiceAccountBinding):
            raise ValueError('MCP service account binding is invalid')
        if not isinstance(timeout, (int, float)) or timeout <= 0 or timeout > 60:
            raise ValueError('Invalid MCP timeout')
        if type(max_calls) is not int or not 1 <= max_calls <= 32:
            raise ValueError('Invalid MCP call budget')
        # ``None`` means the local read-only allowlist.  An explicitly empty
        # endpoint allowlist must stay empty and fail closed; using ``or``
        # here would accidentally enable every tool.
        allowed = frozenset(ToolPolicy.allowed if allowed_tools is None else allowed_tools)
        if not allowed or not allowed.issubset(ToolPolicy.allowed):
            raise ValueError('MCP tools are outside the local allowlist')
        self.transport = transport
        self.allowed_tools = allowed
        self.caller_scope = caller_scope
        self.endpoint_scope = endpoint_scope
        self.authorization_context = authorization_context
        self.scope_resolver = scope_resolver
        self.service_account = service_account
        # Keep ``scope`` as the effective scope for compatibility with the
        # existing client.  It is recomputed before each call when a resolver
        # is provided, so revocation cannot be hidden by a stale endpoint.
        self.scope = intersect_scopes(caller_scope, endpoint_scope)
        self.audience = audience
        self.timeout = timeout
        self.max_calls = max_calls
        self.calls = 0
        self._next_id = 1
        self._initialized = False
        self._server_tools = set()

    def _effective_scope(self):
        caller_scope = self.caller_scope
        if self.scope_resolver is not None:
            try:
                resolved_scope = self.scope_resolver()
                _scope(resolved_scope)
                # A resolver may revoke a scope, but it must never be able to
                # expand the caller scope captured when this client was wired.
                caller_scope = frozenset(caller_scope.intersection(resolved_scope))
            except Exception as exc:
                raise PermissionError('MCP authorization is unavailable') from exc
        effective = intersect_scopes(caller_scope, self.endpoint_scope)
        if self.authorization_context is not None:
            context_scope = self.authorization_context.effective_scope
            effective = frozenset(effective.intersection(context_scope))
        self.scope = effective
        return effective

    def _authorize_service_account(self):
        if self.service_account is None:
            return
        from identity.services import ServiceAccountDenied, authorize_service_account
        binding = self.service_account
        try:
            authorize_service_account(
                binding.account_id,
                credential_revision=binding.credential_revision,
                scope=binding.scope,
            )
        except (ServiceAccountDenied, ValueError, TypeError) as exc:
            raise PermissionError('MCP service account is not authorized') from exc

    def _call_metadata(self, scope):
        if self.authorization_context is None:
            return None
        context = self.authorization_context
        return {
            'caller_id': context.caller_id,
            # The owner is a resource routing hint only; the server must not
            # treat it as the authenticated caller.
            'resource_owner_id': context.resource_owner_id,
            'policy_version': context.policy_version,
            'scope': sorted(scope),
            'audience': self.audience,
        }

    def _request(self, method, params=None, *, notification=False):
        request_id = None if notification else self._next_id
        if request_id is not None:
            self._next_id += 1
        message = {'jsonrpc': '2.0', 'method': method}
        if request_id is not None:
            message['id'] = request_id
        if params is not None:
            message['params'] = params
        response = self.transport.request(message, timeout=self.timeout)
        if notification:
            return {}
        if (not isinstance(response, dict) or response.get('jsonrpc') != '2.0'
                or response.get('id') != request_id):
            raise MCPError('MCP response id mismatch')
        if response.get('error') is not None:
            raise MCPError('MCP method failed')
        result = response.get('result')
        if not isinstance(result, dict):
            raise MCPError('MCP result is invalid')
        return result

    def initialize(self):
        if self._initialized:
            return
        result = self._request('initialize', {
            'protocolVersion': self.protocol_version,
            'capabilities': {},
            'clientInfo': {'name': 'mcp-rag-agent', 'version': '0.1'},
        })
        # A server that explicitly negotiates another protocol cannot be
        # treated as a compatible read-only endpoint.  Keep compatibility with
        # minimal local fixtures that omit the optional response field, while
        # rejecting an explicit mismatch before any tool listing/call.
        server_version = result.get('protocolVersion')
        if server_version is not None and server_version != self.protocol_version:
            raise MCPError('MCP protocol version mismatch')
        self._request('notifications/initialized', notification=True)
        self._initialized = True

    def list_tools(self):
        self.initialize()
        result = self._request('tools/list')
        tools = result.get('tools')
        if not isinstance(tools, list) or len(tools) > len(self.allowed_tools):
            raise MCPError('MCP tool list is invalid')
        names = set()
        for tool in tools:
            if (not isinstance(tool, dict) or not isinstance(tool.get('name'), str)
                    or tool['name'] not in self.allowed_tools
                    or tool['name'] in names
                    or len(tool['name']) > 32
                    or 'inputSchema' in tool and not isinstance(tool['inputSchema'], dict)):
                raise MCPError('MCP tool is not allowlisted')
            names.add(tool['name'])
        self._server_tools = names
        return tools

    def call_tool(self, call):
        if self.calls >= self.max_calls:
            raise MCPError('MCP call budget exceeded')
        self._authorize_service_account()
        scope = self._effective_scope()
        if not scope:
            raise PermissionError('MCP authorization scope is empty')
        if not isinstance(call, ToolCall) or not validate_tool_call(
                call, audience=self.audience, scope=scope):
            raise PermissionError('MCP tool call is not permitted')
        if not self._initialized:
            self.list_tools()
        if call.name not in self._server_tools:
            raise PermissionError('MCP tool is not allowlisted by the server')
        # Count every authorized remote attempt, including failures.  A
        # transport/server error still consumed an external call and must not
        # allow an agent to retry forever around ``max_calls``.
        self.calls += 1
        params = {'name': call.name, 'arguments': call.arguments}
        metadata = self._call_metadata(scope)
        if metadata is not None:
            params['_meta'] = {'mcp-rag-authorization': metadata}
        result = self._request('tools/call', params)
        if 'isError' in result and type(result['isError']) is not bool:
            raise MCPError('MCP tool result is invalid')
        if result.get('isError') is True:
            raise MCPError('MCP tool returned an error')
        try:
            encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise MCPError('MCP tool result is invalid') from exc
        if len(encoded.encode('utf-8')) > 64 * 1024:
            raise MCPError('MCP tool result is too large')
        # A machine identity or caller scope may be disabled/revoked while the
        # remote server is working.  Recompute the scope before accepting the
        # result; use the intersection with the request scope so a resolver
        # expansion cannot grant the in-flight call new resources.
        self._authorize_service_account()
        current_scope = self._effective_scope()
        return_scope = frozenset(scope.intersection(current_scope))
        if (not return_scope
                or not validate_tool_call(call, audience=self.audience, scope=return_scope)
                or not validate_tool_result(result, scope=return_scope)):
            raise PermissionError('MCP tool result is outside authorization scope')
        return result
