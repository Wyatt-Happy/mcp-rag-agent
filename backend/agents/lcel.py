"""Thin LCEL boundary over the durable AgentOrchestrator.

The runnable only adapts the input/output shape. Authorization, idempotency,
budgets, persistence and local/MCP execution remain in the existing
orchestrator so LCEL cannot create a second agent runtime.
"""

from collections.abc import Mapping

from langchain_core.runnables import RunnableLambda

from .mcp import MCPClient
from .orchestrator import AgentOrchestrator
from .tools import ToolCall


_INPUT_KEYS = frozenset({'name', 'arguments', 'idempotency_key'})


def _coerce_input(payload):
    if not isinstance(payload, Mapping) or set(payload) != _INPUT_KEYS:
        raise ValueError('LCEL input must contain name, arguments and idempotency_key')
    name = payload['name']
    arguments = payload['arguments']
    idempotency_key = payload['idempotency_key']
    if (not isinstance(name, str) or not name.strip() or len(name) > 32
            or not isinstance(arguments, dict)
            or not isinstance(idempotency_key, str)
            or not idempotency_key.strip() or len(idempotency_key) > 128):
        raise ValueError('Invalid LCEL tool input')
    return ToolCall(name=name, arguments=arguments), idempotency_key


def build_agent_runnable(orchestrator, *, mcp_client=None, name='mcp-rag-agent'):
    """Return a real LCEL Runnable backed by the durable agent runtime.

    ``mcp_client`` is selected by trusted application wiring, never by the
    model payload. Omitting it uses the local read-only tool path.
    """
    if not isinstance(orchestrator, AgentOrchestrator):
        raise ValueError('Agent orchestrator is required')
    if mcp_client is not None and not isinstance(mcp_client, MCPClient):
        raise ValueError('MCP client is invalid')

    def invoke(payload):
        call, idempotency_key = _coerce_input(payload)
        if mcp_client is None:
            return orchestrator.call_local(call, idempotency_key=idempotency_key)
        return orchestrator.call_mcp(
            mcp_client, call, idempotency_key=idempotency_key)

    return RunnableLambda(invoke, name=name)
