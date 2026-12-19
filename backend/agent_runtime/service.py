"""Single-worker ASGI adapter for a trusted SDK host, with optional terminal replay.

The host must verify opaque bearer credentials against its current identity service.
It checks rights before each progress update, then returns text plus a fresh check
of all sources, tools and grants needed for every later disclosure of that text.
Only fixed progress labels stream during execution. Answer frames are emitted after
approval, allowing replay to repeat the same check without re-running the agent.
"""
import asyncio
import json
import logging
import math
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, nullcontext, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import monotonic
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .auth import Subject
from .diagnostics import Fault, RequestTrace, report_failure
from .durable import DurableSQLiteJournal
from .journal import Journal, Receipt, Stage, Terminal, project_stage
from .turn import Binding, Guard, History, Prior, active_turn, render

Emit = Callable[[str, dict[str, Any]], Awaitable[None]]
Recheck = Callable[[], Awaitable[None]]
Execute = Callable[[Subject, str, Emit, Callable[[], bool]], Awaitable[tuple[str, Recheck]]]
Restore = Callable[[Subject, str], Awaitable[tuple[str, Recheck]]]
RestoreHistory = Callable[[Subject, str], tuple[History, Guard]]
Status = Literal["running", "completed", "cancelled", "failed"]
_CACHE_HEADERS = {"Cache-Control": "no-store"}
_RUN_ID: ContextVar[str] = ContextVar("mra_service_run_id")


def current_run_id() -> str:
    """Inside execute, link the host's durable answer and resource bindings to this run."""
    return _RUN_ID.get()


def current_history() -> History:
    """Prior committed turns. Never consume caller-supplied history or an in-flight turn."""
    binding = active_turn.get()
    if binding.resolve is None:
        raise PermissionError("Run unavailable")
    binding.resolve()
    binding.prior.check()
    return binding.prior.turns


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    question: str = Field(min_length=1, max_length=32_768)
    previous_run_id: str | None = Field(default=None, pattern="^[a-f0-9]{32}$",
                                        description="Requires enabled follow-ups and an accessible completed turn.")

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Missing question")
        value.encode("utf-8")
        return value


class RunStatus(BaseModel):
    id: str
    status: Status
    sequence: int
    answer: str | None


async def _verify(check: Callable[[], Awaitable[object]] | None) -> None:
    # Fail closed for an absent check, a provider exception or an unexpected
    # return value (e.g. a provider returning False instead of raising).
    with suppress(Exception):
        if check is not None and await check() is None:
            return
    raise PermissionError("Scope unavailable")


@dataclass
class _Run:
    owner: Subject
    id: str = field(default_factory=lambda: uuid4().hex)
    status: Status = "running"
    events: list[bytes] = field(default_factory=list)
    stages: list[Stage] = field(default_factory=list)
    # Zero-based event offsets. A callable only lives as long as this in-memory run.
    guards: dict[int, Recheck] = field(default_factory=dict, repr=False)
    receipt: Receipt | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    finished: float | None = None
    answer: str | None = None
    check: Recheck | None = None
    prior: Prior | None = field(default=None, repr=False)
    parents: tuple[Recheck, ...] = field(default=(), repr=False)

    def stage(self, raw: Stage, *, activity: bool, guard: Recheck | None = None,
              durable: DurableSQLiteJournal | None = None) -> None:
        if len(self.stages) >= 256:
            raise ValueError("Progress capacity exceeded")
        kind, payload = project_stage(raw, len(self.events) + 1, activity=activity)
        if durable is not None:
            durable.checkpoint(self.owner, self.id, (*self.stages, raw))
        if guard is not None:
            self.guards[len(self.events)] = guard
        self.stages.append(raw.copy() if type(raw) is dict else raw)
        self.publish(kind, payload)

    def publish(self, kind: str, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self.events.append(f"id: {len(self.events) + 1}\nevent: {kind}\ndata: {body}\n\n".encode())
        self.changed.set()

    def finish(self, status: Terminal, answer: str | None = None, check: Recheck | None = None) -> None:
        if self.status == "running":
            if status == "completed" and answer is not None:
                self.answer, self.check = answer, check
                for start in range(0, len(answer), 2048):
                    self.publish("answer", {"text": answer[start:start+2048]})
            self.status = status
            self.finished = monotonic()
            self.publish(status, {"status": status})

    def view(self) -> RunStatus:
        return RunStatus(id=self.id, status=self.status, sequence=len(self.events), answer=self.answer)


def create_service(application: str, *, authenticate: Callable[[str], Subject], execute: Execute,
                   capacity: int = 128, retention_seconds: float = 900,
                   journal: Journal | None = None, restore: Restore | None = None,
                   activity: bool = False, followups: bool = False,
                   restore_history: RestoreHistory | None = None) -> FastAPI:
    """Disconnecting never cancels a run. Enable journal and restore together.

    The host retains its approved answer and resource bindings under current_run_id().
    On a cache miss restore(actor, run_id) loads that answer and a new, live scope
    check. It must not run tools, models or the original question. Running tasks
    interrupted by a crash are never resubmitted. No journal is enabled by default.
    DurableSQLiteJournal additionally records accepted tasks before dispatch;
    ASGI lifespan acquires the sole local writer and marks crash survivors failed.
    Set activity=True for validated milestones alongside ordinary progress.
    Valid milestones are omitted by default. Keep the flag enabled for replay
    of runs recorded with activities. Labels are derived, never stored.
    Use await emit.activity(payload, recheck) for any scoped milestone.
    Plain emit("activity", payload) is reserved for a trusted host's own notices.
    """
    if (type(application) is not str or not application.strip() or application.strip() != application
            or type(capacity) is not int or capacity < 1 or not callable(authenticate) or not callable(execute)
            or (journal is None) != (restore is None) or (restore is not None and not callable(restore))
            or type(activity) is not bool or type(followups) is not bool
            or restore_history is not None and (not followups or journal is None or not callable(restore_history))
            or type(retention_seconds) not in (int, float)
            or not math.isfinite(retention_seconds) or retention_seconds <= 0):
        raise ValueError("Invalid service configuration")
    runs: dict[str, _Run] = {}
    durable = journal if isinstance(journal, DurableSQLiteJournal) else None

    def finish(run: _Run, status: Terminal, answer: str | None = None, check: Recheck | None = None) -> None:
        if run.status != "running":
            return
        if journal is not None:
            try:
                journal.save(run.owner, run.id, status, tuple(run.stages), answer, capacity, retention_seconds)
            except Exception as error:  # noqa: BLE001 - keep arbitrary adapter errors private
                report_failure(Fault.JOURNAL, error, run=run.id, logger=logging.getLogger(__name__))
                run.finish("failed" if status == "completed" else status)
                return
        run.finish(status, answer, check)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        with (durable.writer(application, capacity, retention_seconds) if durable else nullcontext()):
            try:
                yield
            finally:
                pending = [r.task for r in runs.values() if r.task is not None and not r.task.done()]
                for run in runs.values():
                    finish(run, "cancelled")
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                runs.clear()

    app = FastAPI(title="MCP RAG Agent", version="1.0.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, responses={
                      401: {"description": "Invalid or expired bearer credential"},
                      403: {"description": "Scope unavailable"},
                      404: {"description": "Run unavailable"},
                      422: {"description": "Invalid request"},
                  })
    app.add_middleware(RequestTrace)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> JSONResponse:
        # Pydantic's default response can echo untrusted fields and input text.
        return JSONResponse({"detail": "Invalid request"}, status_code=422, headers=_CACHE_HEADERS)

    def identity(token: str) -> Subject:
        who = None
        with suppress(Exception):
            who = authenticate(token)
        if type(who) is not Subject or type(who.user_id) is not str or not who.user_id.strip():
            raise HTTPException(401, "Authentication required", headers={"WWW-Authenticate": "Bearer"})
        if who.application != application:
            raise HTTPException(403, "Scope unavailable")
        return who

    async def credential(request: Request, response: Response,
                         credentials: Annotated[HTTPAuthorizationCredentials | None,
                                                Depends(HTTPBearer(auto_error=False))]) -> str:
        response.headers.update(_CACHE_HEADERS)
        if credentials is None or len(request.headers.getlist("authorization")) != 1:
            raise HTTPException(401, "Authentication required", headers={"WWW-Authenticate": "Bearer"})
        return credentials.credentials

    def reap() -> None:
        expired = monotonic() - retention_seconds
        for key, item in tuple(runs.items()):
            if item.finished is not None and item.finished <= expired and item.task is not None and item.task.done():
                del runs[key]

    async def recover(actor: Subject, run_id: str) -> _Run:
        if journal is None or restore is None or len(run_id) != 32:
            raise HTTPException(404, "Run unavailable")
        receipt = None
        with suppress(Exception):
            receipt = journal.load(actor, run_id, retention_seconds)
        if receipt is None:
            raise HTTPException(404, "Run unavailable")
        try:
            if (receipt.status not in ("completed", "failed", "cancelled") or type(receipt.stages) is not tuple
                    or len(receipt.stages) > 256 or receipt.expired()):
                raise PermissionError()
            run = _Run(actor, id=run_id, receipt=receipt)
            for stage in receipt.stages:
                run.stage(stage, activity=activity)
            if receipt.status == "completed":
                answer, check = await restore(actor, run_id)
                if (type(answer) is not str or not answer.strip() or len(answer) > 262_144
                        or journal.matches(receipt, answer) is not True):
                    raise PermissionError()
                run.finish("completed", answer, check)
            else:
                run.finish(receipt.status)
            return run
        except Exception:  # noqa: BLE001 - host storage and authorization failures are private
            raise HTTPException(403, "Scope unavailable") from None

    async def authorized(id: str, token: str, *, reading: _Run | None = None,
                         frame: int | None = None) -> _Run:
        actor = identity(token)
        reap()
        run = reading if reading is not None and reading.receipt is not None else runs.get(id)
        if run is None and reading is None:
            run = await recover(actor, id)
        if run is None or run.owner != actor or (reading is not None and reading is not run):
            raise HTTPException(404, "Run unavailable")
        guard = run.guards.get(frame) if frame is not None else None
        try:
            for parent_check in run.parents:
                await _verify(parent_check)
            if guard is not None:
                await _verify(guard)
            # The run may have completed while the per-frame check was pending.
            if run.status == "completed":
                await _verify(run.check)
        except PermissionError:
            raise HTTPException(403, "Scope unavailable") from None
        if ((run.parents or guard is not None or run.status == "completed")
                and (identity(token) != actor or (run.receipt is None and runs.get(id) is not run))):
            raise HTTPException(404, "Run unavailable")
        # Verification may outlast the retention window. Cancellation can also
        # leave a task winding down, so visibility cannot depend on reaping.
        if ((run.receipt is not None and run.receipt.expired()) or
                (run.finished is not None and monotonic() >= run.finished + retention_seconds)):
            raise HTTPException(404, "Run unavailable")
        return run

    async def perform(run: _Run, token: str, question: str) -> None:
        chunks: list[str] = []
        size = 0

        def refresh() -> Subject:
            if identity(token) != run.owner:
                raise PermissionError()
            return run.owner

        def active() -> None:
            if run.status != "running":
                raise asyncio.CancelledError()
            refresh()

        async def emit(kind: str, payload: dict[str, Any]) -> None:
            nonlocal size
            active()
            if type(kind) is not str or type(payload) is not dict or any(type(k) is not str for k in payload):
                raise ValueError("Invalid event")
            if kind == "progress" and set(payload) == {"stage"} and type(payload["stage"]) is str:
                run.stage(payload["stage"], activity=False, durable=durable)
            elif kind == "activity":
                if activity:
                    run.stage(payload, activity=True, durable=durable)
                else:
                    # A feedback-enabled dispatcher can serve a legacy subscriber.
                    # Validate the receipt but omit it from both stream and journal.
                    project_stage(payload, len(run.events) + 1, activity=True)
            elif kind == "answer" and set(payload) == {"text"} and type(payload["text"]) is str:
                size += len(payload["text"])
                if size > 262_144 or not payload["text"]:
                    raise ValueError("Invalid answer chunk")
                chunks.append(payload["text"])
            else:
                raise ValueError("Unknown event")

        async def guarded_activity(payload: dict[str, Any], check: Recheck) -> None:
            active()
            if type(payload) is not dict or not callable(check):
                raise ValueError("Invalid activity")
            # Capture the exact primitive fields before awaiting any host callback.
            snapshot = payload.copy()
            project_stage(snapshot, len(run.events) + 1, activity=True)
            if activity:
                await _verify(check)
                active()
                run.stage(snapshot, activity=True, guard=check, durable=durable)

        # Keep the public two-argument Emit callable compatible with older hosts.
        emit.activity = guarded_activity  # type: ignore[attr-defined]

        try:
            active()
            context = _RUN_ID.set(run.id)
            binding = Binding(run.prior or Prior(), refresh)
            turn_context = active_turn.set(binding)
            try:
                for parent in run.parents:
                    await _verify(parent)
                answer, check = await execute(run.owner, question, emit,
                                              lambda: run.status in ("cancelled", "failed"))
            finally:
                binding.resolve = None
                active_turn.reset(turn_context)
                _RUN_ID.reset(context)
            active()
            if (type(answer) is not str or not answer.strip() or len(answer) > 262_144
                    or (chunks and "".join(chunks) != answer)):
                raise ValueError("Invalid final answer")
            answer.encode("utf-8")
            for parent in run.parents:
                await _verify(parent)
            await _verify(check)
            active()
            if followups:
                run.prior = Prior(binding.prior.turns + ((question, answer),),
                                  binding.prior.guards + tuple(binding.guards))
            finish(run, "completed", answer, check)
        except asyncio.CancelledError:
            finish(run, "cancelled")
            raise
        except PermissionError:
            finish(run, "failed")
        except Exception as error:  # noqa: BLE001 - never disclose host/provider exceptions to HTTP clients.
            report_failure(Fault.EXECUTE, error, run=run.id, logger=logging.getLogger(__name__))
            finish(run, "failed")

    @app.post("/v1/runs", status_code=202, responses={
        409: {"description": "Previous run not completed or history full"},
        429: {"description": "Execution capacity exhausted"},
        **({503: {"description": "Run storage unavailable"}} if durable else {})})
    async def start(body: RunRequest, token: str = Depends(credential)) -> RunStatus:
        actor = identity(token)
        reap()
        run = _Run(actor)
        if body.previous_run_id is not None:
            if not followups:
                raise HTTPException(422, "Follow-ups unavailable")
            previous = await authorized(body.previous_run_id, token)
            if previous.owner != actor:
                raise HTTPException(404, "Run unavailable")
            if previous.status != "completed" or previous.check is None:
                raise HTTPException(409, "Previous run not completed")
            prior = previous.prior
            try:
                if prior is None and previous.receipt is not None and restore_history is not None:
                    turns, recheck = restore_history(actor, previous.id)
                    prior = Prior(turns, (recheck,))
                    # A restored answer and its older turns can be governed by
                    # different resources. Keep checking both after eviction.
                    loaded = prior

                    async def history_guard() -> None:
                        await asyncio.to_thread(loaded.check)

                    run.parents = (history_guard,)
                if (prior is None or type(prior.turns) is not tuple or not prior.turns
                        or any(type(turn) is not tuple or len(turn) != 2
                               or any(type(item) is not str or not item.strip() for item in turn)
                               for turn in prior.turns)
                        or prior.turns[-1][1] != previous.answer):
                    raise PermissionError
                prior.check()
            except Exception:  # noqa: BLE001 - hide host records and policy failures.
                raise HTTPException(403, "Scope unavailable") from None
            if len(render(prior.turns)) > 32_768:
                raise HTTPException(409, "History full")
            if identity(token) != actor:
                raise HTTPException(404, "Run unavailable")
            run.prior = prior
            run.parents = (*run.parents, *previous.parents, previous.check)
        evict = None
        if len(runs) >= capacity:
            done = [r for r in runs.values() if r.task is not None and r.task.done()]
            if not done:
                raise HTTPException(429, "Execution capacity exhausted")
            evict = min(done, key=lambda r: r.finished or 0).id
        if durable is not None:
            try:
                durable.begin(actor, run.id)
            except Exception as error:  # noqa: BLE001 - storage failures must not start a task or leak details
                report_failure(Fault.JOURNAL, error, run=run.id, logger=logging.getLogger(__name__))
                raise HTTPException(503, "Run storage unavailable") from None
        if evict is not None:
            del runs[evict]
        runs[run.id] = run
        run.task = asyncio.create_task(perform(run, token, body.question))
        return run.view()

    @app.get("/v1/runs/{id}")
    async def status(id: str, token: str = Depends(credential)) -> RunStatus:
        return (await authorized(id, token)).view()

    @app.post("/v1/runs/{id}/cancel")
    async def cancel(id: str, token: str = Depends(credential)) -> RunStatus:
        run = await authorized(id, token)
        if run.status == "running":
            finish(run, "cancelled")
            if run.task is not None:
                run.task.cancel()
        return run.view()

    @app.get("/v1/runs/{id}/events", response_class=StreamingResponse, responses={
        200: {"description": "SSE progress {stage}, answer {text}, completed/failed/cancelled {status}. "
                             + ("Activity {action_id, kind, role, label, status, task_id?}. " if activity else "") +
                             "IDs start at 1. Resume after a seen ID with Last-Event-ID or after.",
              "content": {"text/event-stream": {"schema": {"type": "string"}}}},
        400: {"description": "Invalid or ambiguous sequence cursor"},
    })
    async def events(id: str, token: str = Depends(credential),
                     after: Annotated[int | None, Query(ge=0)] = None,
                     last: Annotated[int | None, Header(alias="Last-Event-ID", ge=0)] = None) -> StreamingResponse:
        cursor = last if last is not None else after or 0
        run = await authorized(id, token, frame=cursor)
        if cursor > len(run.events) or (last is not None and after is not None and last != after):
            raise HTTPException(400, "Invalid cursor")
        # Non-success receipts have no host restore check. Never replay their
        # activity labels from storage, even when they were originally unguarded.
        if (run.receipt is not None and run.status != "completed"
                and any(type(stage) is dict for stage in run.stages[cursor:])):
            raise HTTPException(403, "Scope unavailable")

        async def stream() -> AsyncIterator[bytes]:
            index = cursor
            while True:
                # No further frame can be sent. Avoid a last redundant host DB
                # authorization pass after the client consumed the terminal event.
                if index == len(run.events) and run.status != "running":
                    return
                try:
                    await authorized(id, token, reading=run, frame=index)
                except HTTPException:
                    # Headers are already sent. Close without delivering further data.
                    return
                if index < len(run.events):
                    index += 1
                    yield run.events[index - 1]
                elif run.status != "running":
                    return
                else:
                    run.changed.clear()
                    try:
                        await asyncio.wait_for(run.changed.wait(), timeout=10)
                    except TimeoutError:
                        yield b": heartbeat\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={**_CACHE_HEADERS, "X-Accel-Buffering": "no"})

    return app
