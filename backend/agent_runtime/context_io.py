"""Host file projections and execution-local context helpers. No storage or network clients."""
from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from math import isfinite
from time import monotonic
from typing import TYPE_CHECKING, Any, Literal

from .auth import Resource, _identifier
from .catalog import _json_object
from .feedback import PUBLIC_STAGES
from .integrations import _synchronous
from .turn import HISTORY_INPUT_CHARS

if TYPE_CHECKING:
    from .runtime import _Execution

FileKind = Literal["text", "table", "formula", "image"]
Cell = str | int | float | bool | None
_KINDS = ("text", "table", "formula", "image")
_MAX_JSON = 64 * 1024


def _token(value: str) -> bool:
    return type(value) is str and bool(re.fullmatch(r"\w[\w.-]{0,127}", value))


@dataclass(frozen=True, slots=True)
class FileLocator:
    """One-based page, paragraph or spreadsheet location in the original document."""

    page: int | None = None
    paragraph: int | None = None
    sheet: str | None = None
    cell: str | None = None
    bbox: tuple[float, float, float, float] | None = None

    def __post_init__(self) -> None:
        if (all(n is None for n in (self.page, self.paragraph, self.sheet))
                or any(n is not None and (type(n) is not int or n < 1) for n in (self.page, self.paragraph))
                or (self.sheet is None) != (self.cell is None)):
            raise ValueError("Expected an original document location")
        if self.sheet is not None and (
            not _identifier(self.sheet) or len(self.sheet) > 128 or any(c in self.sheet for c in "/\\:")
            or type(self.cell) is not str or not re.fullmatch(r"[A-Z]{1,3}[1-9]\d{0,6}(:[A-Z]{1,3}[1-9]\d{0,6})?", self.cell)
        ):
            raise ValueError("Expected a sheet and an A1 cell or range")
        if self.bbox is not None:
            box = self.bbox
            if (self.page is None or type(box) is not tuple or len(box) != 4
                    or any(type(x) not in (float, int) or not 0 <= x < float("inf") for x in box)
                    or box[0] >= box[2] or box[1] >= box[3]):
                raise ValueError("Expected a bounded rectangle on one page")


@dataclass(frozen=True, slots=True)
class FileDescriptor:
    """The version must change whenever the host's content or derived projection changes."""

    resource: Resource
    version: str

    def __post_init__(self) -> None:
        if (type(self.resource) is not Resource or self.resource.domain != "files"
                or not _token(self.resource.name) or not _token(self.version)):
            raise ValueError("Expected a versioned file resource")


@dataclass(frozen=True, slots=True)
class FilePart:
    """Detached projection. Images are represented by descriptions or OCR text."""

    file_id: str
    version: str
    kind: FileKind
    locator: FileLocator
    text: str = ""
    rows: tuple[tuple[Cell, ...], ...] = ()

    def __post_init__(self) -> None:
        if (not _token(self.file_id) or not _token(self.version) or type(self.locator) is not FileLocator
                or type(self.kind) is not str or self.kind not in _KINDS or type(self.text) is not str
                or type(self.rows) is not tuple):
            raise ValueError("Invalid file projection")
        if self.kind == "table":
            if self.text or not self.rows or len(self.rows) > 4096:
                raise ValueError("Expected projected table rows")
            for row in self.rows:
                if (type(row) is not tuple or not row or len(row) > 1024
                        or any(x is not None and (type(x) not in (str, int, float, bool)
                                                  or type(x) is float and not isfinite(x)) for x in row)):
                    raise ValueError("Invalid table row")
        elif self.rows or not self.text.strip():
            raise ValueError("Expected a text projection")
        if self.kind == "image" and re.match(
            r"(?i)^\s*(?:[a-z][a-z0-9+.-]*:[/\\]|data:|[/\\]|\.\.?[/\\])", self.text
        ):
            raise ValueError("Expected an image description")
        if len(json.dumps([self.text, self.rows], ensure_ascii=False).encode()) > 256 * 1024:
            raise ValueError("File projection too large")


@dataclass(frozen=True, slots=True)
class ContextEvent:
    run_id: str
    kind: Literal["trace", "progress"]
    stage: str
    elapsed_ms: int
    completed: int | None = None
    total: int | None = None


@dataclass(frozen=True, slots=True)
class ContextIO:
    """Optional trusted host adapters. Stages are registered by host code at startup."""

    describe_file: Callable[[str], FileDescriptor] | None = None
    read_file: Callable[[FileDescriptor, FileKind, FileLocator], FilePart] | None = None
    stages: frozenset[str] = frozenset()
    observe: Callable[[ContextEvent], None] | None = None
    public_progress: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if ((self.describe_file is None) != (self.read_file is None) or type(self.stages) is not frozenset
                or any(not _token(s) for s in self.stages)
                or type(self.public_progress) is not frozenset
                or not self.public_progress <= self.stages & PUBLIC_STAGES):
            raise ValueError("Expected paired file adapters and registered stage names")
        for adapter in (self.describe_file, self.read_file, self.observe):
            if adapter is not None:
                _synchronous(adapter)


def _describe(run: _Execution, key: str) -> FileDescriptor:
    describe = run.app._context_io.describe_file
    if describe is not None:
        with suppress(Exception):
            descriptor = describe(key)
            if type(descriptor) is FileDescriptor and descriptor.resource.name == key:
                return descriptor
    raise PermissionError("File unavailable")


@dataclass(slots=True)
class RunIO:
    """One ledger per execution branch. No user state is retained during replay."""

    started: float = field(default_factory=monotonic)
    files: dict[tuple[str, FileKind, FileLocator], tuple[FileDescriptor, FilePart]] = field(default_factory=dict)
    checks: set[tuple[str, str, str]] = field(default_factory=set)
    state: dict[tuple[tuple[str, ...], str], dict[str, Any]] = field(default_factory=dict)

    # Bound to source revisions, never to model-proposed grants. Carry these
    # through parallel joins and replay as we already do for file descriptors.
    guards: set[Callable[[], None]] = field(default_factory=set)

    def snapshot(self) -> RunIO:
        return RunIO(self.started, self.files.copy(), self.checks.copy(), guards=self.guards.copy())

    def remember(self, descriptor: FileDescriptor, part: FilePart) -> None:
        key = (part.file_id, part.kind, part.locator)
        previous, original = self.files.setdefault(key, (descriptor, part))
        # Python tuple equality treats 0, False and 0.0 as equal. JSON preserves their types.
        if (previous != descriptor or original != part
                or original is not part and json.dumps(original.rows) != json.dumps(part.rows)):
            raise PermissionError("File projection changed")

    def merge(self, other: RunIO) -> None:
        for descriptor, part in other.files.values():
            self.remember(descriptor, part)
        self.checks.update(other.checks)
        self.guards.update(other.guards)

    def recheck(self, run: _Execution) -> None:
        for guard in tuple(self.guards):
            guard()
        for operation in tuple(self.checks):
            run._require(*operation)
        for (key, kind, locator), (descriptor, part) in tuple(self.files.items()):
            if _describe(run, key) != descriptor:
                raise PermissionError("File changed")
            run._require("files", key, "read", {"version": descriptor.version, "kind": kind, "locator": locator},
                         part, resource=descriptor.resource)


@dataclass(frozen=True, slots=True)
class _Bound:
    _run: _Execution

    async def _check(self) -> None:
        await self._run.app._runner(self._run.check)()


class Files(_Bound):
    def _read(self, key: str, kind: FileKind, locator: FileLocator) -> FilePart:
        run = self._run
        run.check()
        if not _token(key) or type(kind) is not str or kind not in _KINDS or type(locator) is not FileLocator:
            raise ValueError("Expected file identifier, projection type and location")
        descriptor = _describe(run, key)
        run._require("files", key, "read", {"version": descriptor.version, "kind": kind, "locator": locator},
                     resource=descriptor.resource)
        read = run.app._context_io.read_file
        part = None
        if read is not None:
            with suppress(Exception):
                part = read(descriptor, kind, locator)
        if (type(part) is not FilePart or (part.file_id, part.version, part.kind, part.locator)
                != (key, descriptor.version, kind, locator)):
            raise PermissionError("File projection unavailable")
        run.io.remember(descriptor, part)
        run.check()
        return part

    async def read(self, file_id: str, kind: FileKind, locator: FileLocator) -> FilePart:
        part: FilePart = await self._run.app._runner(self._read)(file_id, kind, locator)
        return part


class Memory(_Bound):
    def _history(self) -> str:
        run = self._run
        run.check()
        run._require("memory", "history", "read")
        if run.history is None:
            history = run.app._history() if run.app._history else None
            if type(history) is not str or len(history) > HISTORY_INPUT_CHARS:
                raise PermissionError("History unavailable")
            run.history = history
        run.check()
        return run.context_history() or "[]"

    async def history(self) -> str:
        result: str = await self._run.app._runner(self._history)()
        return result


def _object(data: object, *, limit: int | None = _MAX_JSON) -> dict[str, Any]:
    result = _json_object(data, limit)
    if result is None:
        raise ValueError("Invalid JSON object")
    return result


@dataclass(frozen=True, slots=True)
class State(_Bound):
    _scope: tuple[str, ...]

    async def get(self, key: str) -> dict[str, Any] | None:
        await self._check()
        if not _token(key):
            raise ValueError("Invalid state key")
        data = self._run.io.state.get((self._scope, key))
        return _object(data) if data is not None else None

    async def set(self, key: str, data: dict[str, Any]) -> None:
        await self._check()
        state = self._run.io.state
        if not _token(key) or ((self._scope, key) not in state and len(state) >= 64):
            raise ValueError("Invalid state key or state limit reached")
        state[self._scope, key] = _object(data)


class Auth(_Bound):
    async def require(self, domain: str, name: str, action: str) -> None:
        """Check an operation against host bindings without accepting resource attributes."""
        await self._check()
        if not all(_token(v) for v in (domain, name, action)):
            raise ValueError("Invalid operation")
        await self._run.app._runner(self._run._require)(domain, name, action)
        self._run.io.checks.add((domain, name, action))


class Trace(_Bound):
    async def _emit(self, kind: Literal["trace", "progress"], stage: str,
                    completed: int | None = None, total: int | None = None) -> None:
        await self._check()
        io = self._run.app._context_io
        if type(stage) is not str or stage not in io.stages:
            raise ValueError("Unregistered stage")
        if io.observe is not None:
            elapsed = int((monotonic() - self._run.io.started) * 1000)
            event = ContextEvent(self._run.id, kind, stage, elapsed, completed, total)
            await self._run.app._runner(io.observe)(event)

    async def record(self, stage: str) -> None:
        await self._emit("trace", stage)


PublishCounts = Callable[[str, int, int], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class Progress(Trace):
    _publish: PublishCounts | None = None

    async def update(self, stage: str, *, completed: int, total: int) -> None:
        if type(total) is not int or type(completed) is not int or total < 1 or not 0 <= completed <= total:
            raise ValueError("Invalid progress")
        await self._emit("progress", stage, completed, total)
        if (self._publish and stage in self._run.app._context_io.public_progress
                and 0 < completed <= total < 2**53):
            await self._publish(stage, completed, total)


class Output(_Bound):
    async def json(self, data: dict[str, Any]) -> str:
        await self._check()
        return json.dumps(_object(data, limit=None), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
