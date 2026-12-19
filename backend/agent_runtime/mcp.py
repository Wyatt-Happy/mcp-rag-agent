"""Read-only business MCP on trusted local stdio servers, protocol 2025-06-18.

Register at application startup only. Command tuples belong to the host and must
never come from a request. Each exchange runs a fresh process, with no inherited
credentials. The caller admits tools by name and verifies records with scope
callbacks. Document tools remain behind the workspace knowledge adapter.

This deliberately small profile requires a single tools/list page, flat closed
scalar inputs, readOnlyHint, and object structuredContent (or one JSON text
block). Unsupported schemas, server versions and changed tools fail closed.
"""
import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping
from contextlib import suppress
from contextvars import copy_context
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from threading import TIMEOUT_MAX, Event, Thread
from time import monotonic
from typing import IO, Any

from .catalog import BusinessResult, BusinessTool, _CallGuard, _ParameterValidator
from .runtime import AIApplication, Scope

_PROTOCOL = "2025-06-18"
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,31}")
_MAX_LINE = 128 * 1024
_Json = dict[str, Any]


class MCPError(RuntimeError):
    """An MCP peer could not be admitted. No peer error payload is exposed."""


@dataclass(frozen=True, slots=True)
class StdioServer:
    namespace: str
    command: tuple[str, ...] = field(repr=False)
    version: str
    timeout: float = 6.0

    def __post_init__(self) -> None:
        if (type(self.namespace) is not str or not _NAME.fullmatch(self.namespace) or type(self.command) is not tuple
                or not self.command or any(type(arg) is not str or not arg or "\0" in arg for arg in self.command)
                or not Path(self.command[0]).is_absolute()
                or Path(self.command[0]).suffix.lower() in {".cmd", ".bat"}
                or not isinstance(self.version, str) or not self.version.strip()
                or len(self.version) > 80 or type(self.timeout) not in (int, float) or not 0 < self.timeout <= TIMEOUT_MAX):
            raise ValueError("Invalid local MCP binding")


def _object(pairs: list[tuple[str, Any]]) -> _Json:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise MCPError("Ambiguous MCP response")
    return result


def _encode(value: object) -> bytes:
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def _rpc(reader: IO[bytes], writer: IO[bytes], seq: int, method: str, params: _Json) -> _Json:
    request = {"jsonrpc": "2.0", "id": seq, "method": method, "params": params}
    writer.write(_encode(request) + b"\n")
    writer.flush()
    raw = reader.readline(_MAX_LINE + 1)
    if len(raw) > _MAX_LINE or not raw.endswith(b"\n"):
        raise MCPError("Invalid MCP frame")
    response = json.loads(raw.decode(), object_pairs_hook=_object)
    if (type(response) is not dict or set(response) != {"jsonrpc", "id", "result"}
            or response["jsonrpc"] != "2.0" or type(response["id"]) is not int
            or response["id"] != seq or type(response["result"]) is not dict):
        raise MCPError("Invalid MCP response")
    return response["result"]


def _exchange(server: StdioServer, stdin: IO[bytes], stdout: IO[bytes], may_send: Callable[[], bool],
              selected: BusinessTool | None, arguments: _Json) -> _Json:
    handshake = _rpc(stdout, stdin, 1, "initialize", {
        "protocolVersion": _PROTOCOL, "capabilities": {},
        "clientInfo": {"name": "mra-agent-framework", "version": "1"},
    })
    info = handshake["serverInfo"]
    if (handshake.get("protocolVersion") != _PROTOCOL or info["version"] != server.version
            or type(info["name"]) is not str or not info["name"].strip()
            or type(handshake["capabilities"]["tools"]) is not dict):
        raise MCPError("Unrecognized MCP peer")
    stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
    listing = _rpc(stdout, stdin, 2, "tools/list", {})
    if listing.get("nextCursor") is not None or type(listing["tools"]) is not list:
        raise MCPError("Incomplete MCP catalog")
    tools: _Json = {}
    for entry in listing["tools"]:
        name = entry["name"]
        if type(name) is not str or name in tools:
            raise MCPError("Ambiguous MCP tool")
        revision = sha256(_encode([_PROTOCOL, info, entry])).hexdigest()
        tools[name] = (revision, entry)
    if selected is None:
        return tools
    remote = selected.name.split(".", 1)[1]
    if tools[remote][0] != selected.revision or not may_send():
        raise MCPError("MCP tool changed or stopped")
    result = _rpc(stdout, stdin, 3, "tools/call", {"name": remote, "arguments": arguments})
    if result.get("isError", False) is not False:
        raise MCPError("MCP tool unavailable")
    if "structuredContent" in result:
        data = result["structuredContent"]
    else:
        block, = result["content"]
        if block["type"] != "text" or type(block["text"]) is not str:
            raise MCPError("Unsupported MCP content")
        data = json.loads(block["text"], object_pairs_hook=_object)
    if type(data) is not dict:
        raise MCPError("Expected one MCP object")
    return data


def _request(server: StdioServer, timeout: float, cancelled: Callable[[], bool],
             tool: BusinessTool | None = None, arguments: _Json | None = None) -> _Json:
    deadline = monotonic() + min(timeout, server.timeout)
    if cancelled():
        raise MCPError("MCP request stopped")
    env = {key: os.environ[key] for key in ("SYSTEMROOT", "TEMP", "TMP", "TMPDIR") if key in os.environ}
    try:
        peer = subprocess.Popen(server.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, env=env, shell=False,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, ValueError):
        raise MCPError("Cannot start MCP server") from None
    output = []
    stopped = Event()

    def aborted() -> bool:
        return stopped.is_set() or monotonic() >= deadline or cancelled()

    def may_send() -> bool:
        # Handshake and discovery can outlast the original permission. Recheck
        # the exact catalog request once here, never on the polling loop.
        return (not aborted() and isinstance(cancelled, _CallGuard)
                and cancelled.reauthorize() and not aborted())

    def exchange() -> None:
        try:
            assert peer.stdin is not None and peer.stdout is not None
            # Only this thread may close the pipes: BufferedReader.close() in a
            # different thread blocks on a read lock if a helper inherited stdout.
            with peer.stdin, peer.stdout:
                output.append(_exchange(server, peer.stdin, peer.stdout, may_send, tool, arguments or {}))
        except (MCPError, OSError, LookupError, ValueError, TypeError, RecursionError):
            # Protocol/parser/peer failures never escape with private data.
            return

    # Only the host-side guard observes the request context. The subprocess
    # gets the explicit minimal environment and validated tool arguments.
    thread = Thread(target=copy_context().run, args=(exchange,), daemon=True)
    try:
        thread.start()
        while thread.is_alive():
            if aborted():
                raise MCPError("MCP request stopped")
            thread.join(timeout=0.025)
        with suppress(subprocess.TimeoutExpired):
            peer.wait(timeout=max(0, min(0.1, deadline - monotonic())))
    finally:
        stopped.set()
        # Popen.__exit__ would close pipes and wait without a deadline. Reap
        # only the process we started and never depend on a descendant's EOF.
        with suppress(OSError, subprocess.TimeoutExpired):
            if peer.poll() is None:
                peer.kill()
                peer.wait(timeout=0.1)
        if thread.is_alive():
            thread.join(timeout=0.05)
    if cancelled() or monotonic() >= deadline or not output:
        raise MCPError("MCP exchange failed")
    return output[0]


def _admit(server: StdioServer, revision: str, entry: _Json, verbatim: tuple[str, ...],
           validators: Mapping[str, Callable[[str], bool]] | None = None) -> BusinessTool:
    schema = entry.get("inputSchema")
    annotations = entry.get("annotations")
    if (type(annotations) is not dict or annotations.get("readOnlyHint") is not True
            or annotations.get("destructiveHint", False) is not False or type(schema) is not dict
            or not set(schema) <= {"type", "properties", "required", "additionalProperties", "description", "title"}
            or type(schema.get("properties")) is not dict):
        raise MCPError("MCP tool requires a closed read-only contract")
    types = {"string": str, "integer": int, "boolean": bool}
    columns = schema["properties"]
    for spec in columns.values():
        if (type(spec) is not dict or not set(spec) <= {"type", "description", "title"}
                or type(spec.get("type")) is not str or spec["type"] not in types):
            raise MCPError("Unsupported MCP parameter schema")

    checks = dict(validators or {})
    if any(not callable(check) for check in checks.values()):
        raise ValueError("Expected identifier validators")
    verbatim = (*verbatim, *(key for key in checks if key not in verbatim))
    validate = _ParameterValidator({key: types[spec["type"]] for key, spec in columns.items()}, checks)

    def execute(args: _Json, *, timeout: float, cancelled: Callable[[], bool]) -> BusinessResult:
        return BusinessResult("ok", _request(server, timeout, cancelled, tool, args))

    tool = BusinessTool(f"{server.namespace}.{entry['name']}", entry.get("description", ""), schema,
                        execute, validate_arguments=validate, revision=revision, verbatim=verbatim)
    return tool


def bind_mcp(app: AIApplication, server: StdioServer, *, scopes: Mapping[str, Scope],
             verbatim: Mapping[str, tuple[str, ...]] | None = None,
             identifier_validators: Mapping[str, Mapping[str, Callable[[str], bool]]] | None = None,
             cancelled: Callable[[], bool] = lambda: False) -> tuple[str, ...]:
    """Discover and admit the exact allowlist. Bind before the app serves requests.

    Each scope resolver validates the requested ID and the returned record,
    including its ownership. The tool is never given a host session credential.
    Optional identifier_validators maps tool names to required string fields
    and pure format checks. They imply verbatim binding. Do not check existence
    or authorization here: a format mismatch requests the missing identifier.
    """
    scopes = dict(scopes)
    exact = dict(verbatim or {})
    validators = dict(identifier_validators or {})
    if (not scopes or not exact.keys() <= scopes.keys() or not validators.keys() <= scopes.keys()
            or len(scopes) + len(app._tools) > 32
            or any(type(k) is not str or not _NAME.fullmatch(k) or not callable(v) for k, v in scopes.items())
            or any(f"{server.namespace}.{name}" in app._tools for name in scopes)):
        raise ValueError("Expected an explicit, unique MCP tool allowlist")
    listing = _request(server, server.timeout, cancelled)
    if not scopes.keys() <= listing.keys():
        raise MCPError("Missing allowed MCP tool")
    admitted = [(_admit(server, listing[name][0], listing[name][1], exact.get(name, ()), validators.get(name)), scope)
                for name, scope in scopes.items()]
    for tool, scope in admitted:
        app.tool(tool, scope=scope)
    return tuple(tool.name for tool, _ in admitted)
