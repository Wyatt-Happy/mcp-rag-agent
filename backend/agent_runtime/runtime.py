"""One execution per call. The host supplies trusted capabilities and current identity."""
import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass, field, replace
from inspect import iscoroutinefunction
from threading import Lock
from types import MappingProxyType
from typing import Any, Never, Protocol
from uuid import uuid4

from .auth import Policy, Resource, Subject
from .catalog import BusinessCatalog, BusinessResult, BusinessTool, ToolLink
from .context_io import (
    Auth,
    ContextIO,
    Files,
    Memory,
    Output,
    Progress,
    PublishCounts,
    RunIO,
    State,
    Trace,
)
from .evidence import Evidence
from .turn import active_turn

Agent = Callable[["Context"], Awaitable[str]]
Scope = Callable[[dict[str, Any], dict[str, Any] | None], Resource]
Runner = Callable[[Callable[..., Any]], Callable[..., Awaitable[Any]]]


class Rank(Protocol):
    def __call__(self, query: str, texts: tuple[str, ...], *,
                 cancelled: Callable[[], bool]) -> tuple[int, ...]: ...


@dataclass(frozen=True, slots=True)
class AuditEvent:
    run_id: str
    application: str
    user_id: str
    domain: str
    name: str
    action: str
    allowed: bool


def _audit(event: AuditEvent) -> None:
    logging.getLogger("agent_runtime.authorization").info("%s", event)


@dataclass(frozen=True, slots=True)
class SearchReceipt:
    query: str
    rows: tuple[Evidence, ...]
    ranked: tuple[Evidence, ...] = ()


@dataclass(frozen=True, slots=True)
class Generation:
    question: str
    instruction: str
    data: object
    evidence: tuple[Evidence, ...]
    json_mode: bool = False
    output_schema: dict[str, Any] | None = None


def _runner(fn: Callable[..., Any]) -> Callable[..., Awaitable[Any]]:
    return lambda *args: asyncio.to_thread(fn, *args)


class AIApplication:
    """Create one registry per application. Register trusted code before serving calls."""

    def __init__(self, policy: Policy, *, identity: Callable[[], Subject],
                 knowledge: Callable[[str], tuple[Evidence, ...]] | None = None,
                 knowledge_scope: Callable[[Evidence], Resource] | None = None,
                 knowledge_scopes: Callable[[tuple[Evidence, ...]], tuple[Resource, ...]] | None = None,
                 instructions: str = "",
                 context_io: ContextIO | None = None,
                 rerank: Rank | None = None,
                 generate: Callable[[Generation], str] | None = None,
                 history: Callable[[], str] | None = None, memory_enabled: bool = True,
                 knowledge_description: str = "当前授权范围内的文件、原文和业务规范",
                 running: Callable[[], bool] = lambda: True,
                 tool_timeout: float = 8,
                 audit: Callable[[AuditEvent], None] = _audit,
                 runner: Runner = _runner,
                 resources: Mapping[tuple[str, str], Resource] | None = None):
        self._policy, self._identity = policy, identity
        self._search, self._generate = knowledge, generate
        self._tool_timeout = tool_timeout
        self._knowledge_scope = knowledge_scope
        self._knowledge_scopes = knowledge_scopes
        self._instructions = instructions + "\n" if instructions else ""
        self._rerank = rerank
        self._context_io = context_io if context_io is not None else ContextIO()
        if type(memory_enabled) is not bool or (not memory_enabled and history is not None):
            raise ValueError("Cannot bind history with memory disabled")
        self._memory_enabled, self._history = memory_enabled, history
        self._user_turns: tuple[str, ...] | None = None
        self._knowledge_description = knowledge_description
        self._running, self._audit, self._runner = running, audit, runner
        self._agents: dict[str, tuple[str, Agent]] = {}
        self._automatic_search: Agent | None = None
        self._tools: dict[str, tuple[BusinessTool, Scope]] = {}
        self._links: dict[tuple[str, str], ToolLink] = {}
        self._resources = dict(resources or {})
        for key, resource in self._resources.items():
            if key != (resource.domain, resource.name) or resource.application != policy.application:
                raise ValueError("Resource binding mismatch")

    def agent(self, *, name: str, description: str) -> Callable[[Agent], Agent]:
        def register(fn: Agent) -> Agent:
            if (not name.strip() or name.strip() != name or not description.strip()
                    or name in self._agents or not iscoroutinefunction(fn)):
                raise ValueError("Expected a unique named async agent and description")
            self._agents[name] = (description, fn)
            return fn
        return register

    def tool(self, definition: BusinessTool, *, scope: Scope) -> None:
        """Resolve resource attributes from trusted data before and after execution."""
        if definition.name in self._tools or not callable(scope):
            raise ValueError("Expected unique tool and scope resolver")
        self._tools[definition.name] = (replace(definition), scope)

    def link_tools(self, source: str, target: str, *, source_key: str, field: str,
                   parameter: str, records: str | None = None, record_key: str | None = None) -> None:
        """Allow a model-planned dependency to select one exact server-returned identifier."""
        if (type(source) is not str or type(target) is not str or source not in self._tools
                or target not in self._tools or (source, target) in self._links):
            raise ValueError("Unknown or duplicate tool link")
        link = ToolLink(source, target, source_key, field, parameter, records, record_key)
        link.validate(self._tools[source][0], self._tools[target][0])
        self._links[source, target] = link

    async def run(self, name: str, *, question: str, params: Mapping[str, Any] | None = None) -> str:
        if type(question) is not str or not question.strip():
            raise ValueError("Empty question")
        execution = _Execution(self, name, question)
        try:
            await self._runner(execution.start)()
            ctx = Context(question, MappingProxyType(deepcopy(dict(params or {}))),
                          _Tools(execution), _Knowledge(execution), execution)
            result = await self._agents[name][1](replace(ctx, _ancestors=(name,)))
            if type(result) is not str:
                raise TypeError("Agent must return text")
            await self._runner(execution.check)()
            return result
        finally:
            execution.closed = True


@dataclass(frozen=True)
class _ModelCall:
    """Cheap cancellation between reads. Recheck the full scope once at send time."""
    run: "_Execution"
    check_catalog: Callable[[], None] | None = None

    def __call__(self) -> bool:
        return not self.run._active()

    def before_send(self) -> None:
        self.run.check()
        if self.check_catalog is not None:
            self.check_catalog()


class _Execution:
    def __init__(self, app: AIApplication, name: str, question: str,
                 cancelled: Callable[[], bool] = lambda: False):
        self.app, self.name, self.question = app, name, question
        self.id = uuid4().hex
        self.closed = False
        self.cancelled = cancelled
        self.delegated: set[str] = set()
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self.history: str | None = None
        self.context_turn: int | tuple[int, ...] | None = None
        self.report_requested: bool | None = None
        self.planning = False
        self.subject: Subject | None = None
        self.sources: list[SearchReceipt] = []
        self._source_lock = Lock()
        self.attempts: tuple[tuple[str, str], ...] = ()
        self.io = RunIO()
        self.generations: list[Generation] = []
        self.catalog = BusinessCatalog((t for t, _ in app._tools.values()),
                                       authorize=self._allow_tool, running=self._active,
                                       links=app._links.values(), timeout=app._tool_timeout)

    def context_history(self) -> str | None:
        """Project the model-selected turn without replacing the full authorization snapshot."""
        if self.context_turn is None:
            return self.history
        if not self.context_turn:
            return None
        if self.app._user_turns is None or not self.history:
            raise PermissionError("No managed history")
        selected = self.context_turn if isinstance(self.context_turn, tuple) else (self.context_turn,)
        history = json.loads(self.history)
        if any(not 1 <= i <= len(history) for i in selected):
            raise PermissionError("Conversation context unavailable")
        return json.dumps([history[-i] for i in selected], ensure_ascii=False)

    def context_questions(self) -> tuple[str, ...]:
        if isinstance(self.context_turn, tuple):
            # Multi-turn discussion selects prose, not arguments for tools.
            return ()
        questions = self.app._user_turns or ()
        if self.context_turn is None:
            # Never bind a tool parameter from a turn omitted by Prior.read.
            visible = len(json.loads(self.history)) if questions and self.history else 0
            return questions[-visible:] if visible else ()
        return (questions[-self.context_turn],) if self.context_turn else ()

    def _active(self) -> bool:
        return not self.closed and not self.cancelled() and self.app._running() is True

    def _current(self) -> Subject:
        if self.closed:
            raise PermissionError("Execution closed")
        if not self._active():
            raise asyncio.CancelledError()
        actor = None
        with suppress(Exception):
            actor = self.app._identity()
        if type(actor) is not Subject or (self.subject is not None and actor != self.subject):
            raise PermissionError("Identity changed")
        binding = active_turn.get(None)
        if binding is not None:
            binding.require(actor)
        return actor

    def _require(self, domain: str, name: str, action: str, arguments: object = None,
                 data: object = None, *, resource: Resource | None = None, snapshot: Subject | None = None) -> None:
        application = self.app._policy.application
        allowed = False
        try:
            actor = self._current() if snapshot is None else snapshot
            if snapshot is not None:
                if not self._active():
                    raise asyncio.CancelledError()
                if actor != self.subject:
                    raise PermissionError("Identity changed")
            if (domain == "knowledge" and self.app._policy.requires_evidence_scope
                    and not callable(self.app._knowledge_scope) and not callable(self.app._knowledge_scopes)):
                raise PermissionError("Missing evidence scope")
            if resource is None:
                resource = self.app._resources.get((domain, name), Resource(application, domain, name))
            if type(resource) is not Resource or resource.domain != domain:
                raise PermissionError("Invalid resource")
            self.app._policy.require(actor, resource, action, deepcopy(arguments), deepcopy(data))
            allowed = True
        finally:
            self.app._audit(AuditEvent(self.id, application, self.subject.user_id if self.subject else "",
                                       domain, name, action, allowed))

    def start(self, *, dispatch: bool = False) -> None:
        self.subject = self._current()
        if not dispatch and self.name not in self.app._agents:
            raise PermissionError("Agent unavailable")
        self._require("agents", self.name, "invoke")

    def _allow_tool(self, name: str, arguments: dict[str, Any] | None, data: dict[str, Any] | None,
                    *, snapshot: Subject | None = None) -> bool:
        self._require("tools", name, "invoke", arguments, data, snapshot=snapshot)
        if arguments is not None:
            scope = self.app._tools[name][1](deepcopy(arguments), deepcopy(data))
            if type(scope) is not Resource:
                return False
            self._require("business_data", name, "read", arguments, data, resource=scope, snapshot=snapshot)
        return True

    def _scopes(self, rows: tuple[Evidence, ...]) -> tuple[Resource, ...]:
        with suppress(Exception):
            if self.app._knowledge_scopes is not None:
                grants = self.app._knowledge_scopes(deepcopy(rows))
            elif self.app._knowledge_scope is not None:
                grants = tuple(self.app._knowledge_scope(deepcopy(row)) for row in rows)
            else:
                raise PermissionError("Missing evidence scope")
            if (type(grants) is tuple and len(grants) == len(rows)
                    and all(type(scope) is Resource for scope in grants)):
                return grants
        raise PermissionError("Missing evidence scope")

    def _source_snapshot(self) -> tuple[SearchReceipt, ...]:
        with self._source_lock:
            return tuple(self.sources)

    def check(self) -> None:
        # One synchronous verification pass, bracketed by live identity reads.
        # Nothing is cached across calls, model requests or tool boundaries.
        actor = self._current()
        self._require("agents", self.name, "invoke", snapshot=actor)
        for agent in tuple(self.delegated):
            self._require("agents", agent, "invoke", snapshot=actor)
        self.io.recheck(self)
        if self.planning:
            self._require("models", "plan", "generate", snapshot=actor)
        if self.history is not None:
            self._require("memory", "history", "read", snapshot=actor)
            if self.app._history is None or self.app._history() != self.history:
                raise PermissionError("History changed")

        def require_tool(name: str, args: dict[str, Any] | None, data: dict[str, Any] | None) -> None:
            if not self._allow_tool(name, args, data, snapshot=actor):
                raise PermissionError("Tool access changed")
        for name, arguments, data in self.catalog._snapshot():
            require_tool(name, None, None)
            require_tool(name, arguments, None)
            require_tool(name, arguments, data)
        for name, args in self.queries:
            require_tool(name, args, None)
        for source in self._source_snapshot():
            query, rows = source.query, source.rows
            self._require("knowledge", "search", "search", {"query": query}, rows, snapshot=actor)
            if (self.app._policy.requires_evidence_scope or self.app._knowledge_scope is not None
                    or self.app._knowledge_scopes is not None):
                for row, scope in zip(rows, self._scopes(rows), strict=True):
                    self._require("knowledge", "search", "read", {"query": query}, row, resource=scope, snapshot=actor)
            if self.app._rerank is not None and rows:
                self._require("models", "rerank", "generate", {"query": query}, rows, snapshot=actor)
        for request in self.generations:
            self._require("models", "generate", "generate", request, snapshot=actor)
        if self._current() != actor:
            raise PermissionError("Identity changed")

    def verifier(self) -> "_Execution":
        # A new verifier retains immutable inputs. Never reopen a Context saved by an agent.
        verifier = _Execution(self.app, self.name, self.question)
        verifier.io = self.io.snapshot()
        verifier.id, verifier.subject = self.id, self.subject
        verifier.sources = list(deepcopy(self._source_snapshot()))
        verifier.attempts = self.attempts
        verifier.generations = deepcopy(self.generations)
        verifier.delegated = self.delegated.copy()
        verifier.queries = deepcopy(self.queries)
        verifier.history, verifier.planning = self.history, self.planning
        self.catalog._copy_observations_to(verifier.catalog)
        return verifier

    def replay_check(self) -> Callable[[], Awaitable[None]]:
        verifier = self.verifier()

        async def recheck() -> None:
            try:
                await verifier.app._runner(verifier.check)()
            except asyncio.CancelledError:
                task = asyncio.current_task()
                if task is not None and task.cancelling():
                    raise
                raise PermissionError("Execution inactive") from None

        return recheck

    def call(self, name: str, params: dict[str, Any], *, parent: BusinessResult | None = None) -> BusinessResult:
        self.check()
        if name not in self.app._tools:
            raise PermissionError("Tool unavailable")
        result = self.catalog.call(name, params, parent=parent)
        if result.status == "denied":
            raise PermissionError("Tool access denied")
        if result.status == "cancelled":
            raise asyncio.CancelledError()
        if result.status != "ok" and self.catalog._validated_args(name, params) is not None:
            self.queries.append((name, deepcopy(params)))
        self.check()
        return result

    def search(self, query: str) -> tuple[Evidence, ...]:
        self.check()
        if type(query) is not str or not query.strip():
            raise ValueError("Empty query")
        self._require("knowledge", "search", "search", {"query": query})
        if self.app._search is None:
            raise RuntimeError("Knowledge capability unavailable")
        rows = self.app._search(query)
        if type(rows) is not tuple or any(type(row) is not Evidence for row in rows):
            raise TypeError("Invalid knowledge result")
        receipt = SearchReceipt(query, deepcopy(rows))
        # Separate searches issued concurrently by one agent share this execution.
        # Only protect the ledger. Host policies and rerankers may block or re-enter.
        with self._source_lock:
            index = len(self.sources)
            self.sources.append(receipt)
        self.check()
        if rows and self.app._rerank is not None:
            order = self.app._rerank(query, tuple(row.text for row in rows), cancelled=_ModelCall(self))
            if (type(order) is not tuple or any(type(i) is not int for i in order)
                    or sorted(order) != list(range(len(rows)))):
                raise ValueError("Invalid ranking")
            self.check()
            rows = tuple(rows[i] for i in order)
        # Keep the original order for the workspace's immutable receipt check.
        ranked = replace(receipt, ranked=deepcopy(rows))
        with self._source_lock:
            self.sources[index] = ranked
        return deepcopy(rows)

    def generate(self, request: Generation) -> str:
        self.check()
        sources = self._source_snapshot()
        if any(not any(hit in receipt.ranked for receipt in sources) for hit in request.evidence):
            raise PermissionError("Evidence outside this execution")
        self._require("models", "generate", "generate", request)
        if self.app._generate is None:
            raise RuntimeError("Model capability unavailable")
        self.generations.append(deepcopy(request))
        from .gateway import ModelGateway
        provider = self.app._generate
        text = (provider(request, cancelled=_ModelCall(self))
                if isinstance(provider, ModelGateway) else provider(request))
        self.check()
        if type(text) is not str:
            raise TypeError("Expected model text")
        return text


class _Tools:
    def __init__(self, execution: _Execution):
        self._execution = execution

    async def call(self, name: str, **params: Any) -> BusinessResult:
        run = self._execution
        result: BusinessResult = await run.app._runner(run.call)(name, params)
        return result


class _Knowledge:
    def __init__(self, execution: _Execution):
        self._execution = execution

    async def search(self, query: str) -> tuple[Evidence, ...]:
        run = self._execution
        result: tuple[Evidence, ...] = await run.app._runner(run.search)(query)
        return result


class NeedsInput(Exception):
    """Suspend one task until the caller supplies the necessary condition."""

    def __init__(self, question: str, partial: str = ""):
        if type(question) is not str or not question.strip() or type(partial) is not str:
            raise ValueError("Invalid clarification")
        super().__init__("Missing input")
        self.question, self.partial = question, partial


@dataclass(frozen=True, slots=True)
class Context:
    question: str
    params: Mapping[str, Any]
    tools: _Tools
    knowledge: _Knowledge
    _execution: _Execution
    inputs: tuple[dict[str, Any], ...] = ()
    _ancestors: tuple[str, ...] = ()
    _publish: PublishCounts | None = None
    _receipts: tuple[BusinessResult, ...] = field(default=(), repr=False)

    async def business_receipts(self) -> tuple[dict[str, Any], ...]:
        """Fresh authorized copies scoped to this task's dependency chain."""
        run = self._execution
        await run.app._runner(run.check)()
        rows: tuple[dict[str, Any], ...] = await run.app._runner(run.catalog.checked_receipts)(self._receipts)
        return rows

    @property
    def model(self) -> "_Model":
        return _Model(self)

    @property
    def agents(self) -> "_Agents":
        return _Agents(self)

    async def ask(self, question: str, *, partial: str = "") -> Never:
        await self._execution.app._runner(self._execution.check)()
        raise NeedsInput(question, partial)

    @property
    def files(self) -> Files:
        return Files(self._execution)

    @property
    def memory(self) -> Memory:
        return Memory(self._execution)

    @property
    def state(self) -> State:
        return State(self._execution, self._ancestors)

    @property
    def auth(self) -> Auth:
        return Auth(self._execution)

    @property
    def trace(self) -> Trace:
        return Trace(self._execution)

    @property
    def progress(self) -> Progress:
        return Progress(self._execution, self._publish)

    @property
    def output(self) -> Output:
        return Output(self._execution)

    async def delegate(self, name: str, *, question: str | None = None,
                       params: Mapping[str, Any] | None = None,
                       inputs: tuple[dict[str, Any], ...] = ()) -> str:
        run = self._execution
        if name in self._ancestors or len(self._ancestors) >= 8 or name not in run.app._agents:
            raise PermissionError("Agent unavailable")
        if question is not None and (type(question) is not str or not question.strip()):
            raise ValueError("Empty task")
        run.delegated.add(name)
        await run.app._runner(run.check)()
        child = replace(self, question=question or self.question, inputs=deepcopy(inputs),
                        params=MappingProxyType(deepcopy(dict(params or {}))),
                        _ancestors=(*self._ancestors, name))
        result = await run.app._agents[name][1](child)
        if type(result) is not str:
            raise TypeError("Agent must return text")
        await run.app._runner(run.check)()
        return result

    async def generate(self, *, instruction: str, data: object = None,
                       evidence: tuple[Evidence, ...] = (), json_mode: bool = False,
                       output_schema: dict[str, Any] | None = None) -> str:
        run = self._execution
        request = Generation(self.question, run.app._instructions + instruction, deepcopy(data),
                             deepcopy(evidence), json_mode, deepcopy(output_schema))
        text: str = await run.app._runner(run.generate)(request)
        return text


@dataclass(frozen=True, slots=True)
class _Model:
    _ctx: Context

    async def generate(self, *, instruction: str, data: object = None,
                       evidence: tuple[Evidence, ...] = (), json_mode: bool = False) -> str:
        return await self._ctx.generate(instruction=instruction, data=data, evidence=evidence, json_mode=json_mode)


@dataclass(frozen=True, slots=True)
class _Agents:
    _ctx: Context

    async def call(self, name: str, *, question: str | None = None, params: Mapping[str, Any] | None = None,
                   inputs: tuple[dict[str, Any], ...] = ()) -> str:
        return await self._ctx.delegate(name, question=question, params=params, inputs=inputs)
