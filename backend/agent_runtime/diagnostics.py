"""Correlate application failures without exporting request, model or tool payloads."""
from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Iterator, MutableMapping
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from enum import Enum
from time import monotonic
from typing import Any
from uuid import uuid4

_logger = logging.getLogger(__name__)
_current: ContextVar[str | None] = ContextVar("mra_request_id", default=None)
_ID = re.compile(r"[0-9a-f]{32}")
_NAME = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]{0,95}")
_Message = MutableMapping[str, Any]
_Receive = Callable[[], Awaitable[_Message]]
_Send = Callable[[_Message], Awaitable[None]]
_App = Callable[[_Message, _Receive, _Send], Awaitable[None]]


class Fault(Enum):
    """Only stable codes and actionable hints belong in operator logs."""

    IDENTITY = ("identity", "credential_provider_failed", "Check host identity provider connectivity")
    JOURNAL = ("storage", "run_persistence_failed", "Check journal availability and writer ownership")
    SESSION = ("storage", "session_storage_failed", "Check session database and connection limits")
    INDEX = ("retrieval", "index_failed", "Check index service and embedding profile")
    MODEL = ("model", "model_call_failed", "Check active model, endpoint and response contract")
    RERANK = ("rerank", "rerank_failed", "Check reranker response count and active profile")
    PLAN = ("agent", "plan_failed", "Check planner output against available capabilities")
    EXECUTE = ("agent", "execution_failed", "Inspect task execution and the last successful stage")
    GRAPH = ("knowledge_graph", "extraction_failed", "Check model availability and batch receipts")
    GRAPH_PUBLISH = ("knowledge_graph", "publication_failed", "Check source version and publication transaction")
    QUEUE = ("ingestion", "queue_failed", "Check broker availability and pending outbox")
    PUBLISH = ("ingestion", "publication_failed", "Check parse artifact and index publication")
    DATABASE = ("storage", "database_unavailable", "Check database availability and connection limits")
    HTTP = ("http", "request_failed", "Inspect application request handling")


def request_id() -> str | None:
    return _current.get()


@contextmanager
def trace_request(parent: str | None = None) -> Iterator[str]:
    """Only trusted internal handoffs may supply a parent. Ignore all inbound HTTP IDs."""
    key = parent if type(parent) is str and _ID.fullmatch(parent) else uuid4().hex
    token = _current.set(key)
    try:
        yield key
    finally:
        _current.reset(token)


def _frames(error: BaseException) -> str:
    # Never format an exception, a source line, local variables or a dynamic filename.
    lines = []
    frame = error.__traceback__
    while frame:
        code = frame.tb_frame.f_code
        filename = code.co_filename
        if (filename == frame.tb_frame.f_globals.get("__file__") and filename.endswith(".py")
                and filename.isprintable() and '"' not in filename and len(filename) <= 512):
            name = code.co_name if _NAME.fullmatch(code.co_name) else "call"
            lines.append(f'  File "{filename}", line {frame.tb_lineno}, in {name}')
        frame = frame.tb_next
    return "".join("\n" + line for line in lines[-8:])


def report_failure(fault: Fault, error: BaseException, *, run: str | int | None = None,
                   batch: int | None = None, elapsed: float | None = None,
                   logger: logging.Logger = _logger) -> None:
    """Report known fields only. Neither a sink error nor a broken exception affects the request."""
    with suppress(Exception):
        component, code, hint = fault.value
        name = type(error).__name__
        fields: dict[str, str | int] = {
            "request_id": request_id() or uuid4().hex, "component": component, "error_code": code,
            "exception_type": name if _NAME.fullmatch(name) else "Exception",
        }
        if type(run) is int and 0 < run < 2**63 or type(run) is str and _ID.fullmatch(run):
            fields["run_id"] = run
        if type(batch) is int and 0 < batch < 2**63:
            fields["batch"] = batch
        if elapsed is not None and 0 <= elapsed < 1e9:
            fields["duration_ms"] = round(1000 * elapsed)
        logger.error("%s hint=%s%s", " ".join(f"{k}={v}" for k, v in fields.items()), hint, _frames(error),
                     extra=fields)


class RequestTrace:
    """Pure ASGI. Keep one trace through streaming and child tasks without buffering frames."""

    def __init__(self, app: _App):
        self.app = app

    async def __call__(self, scope: _Message, receive: _Receive, send: _Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        with trace_request() as current:
            started = monotonic()
            response_started = False
            transport_failed = False

            async def forward(message: _Message) -> None:
                nonlocal response_started, transport_failed
                if message["type"] == "http.response.start":
                    response_started = True
                    headers = [(k, v) for k, v in message.get("headers", ()) if k.lower() != b"x-request-id"]
                    headers.append((b"x-request-id", current.encode("ascii")))
                    message = {**message, "headers": headers}
                try:
                    await send(message)
                except Exception:
                    transport_failed = True
                    raise

            try:
                await self.app(scope, receive, forward)
            except Exception as error:
                if transport_failed:
                    raise
                report_failure(Fault.HTTP, error, elapsed=monotonic() - started)
                if response_started:
                    raise RuntimeError(f"HTTP stream failed request_id={current}") from None
                await forward({"type": "http.response.start", "status": 500,
                               "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
                await forward({"type": "http.response.body", "body": b"Internal Server Error"})
