"""Authorized read-only business tools for one live execution."""

import json
import re
from collections.abc import Callable, Iterable
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass, field, replace
from fractions import Fraction
from hashlib import sha256
from threading import TIMEOUT_MAX, Lock
from time import monotonic
from typing import Any, Literal, TypeGuard

_TOOL_NAME = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,31}\.[A-Za-z][A-Za-z0-9_-]{0,31}')
_MAX_ARGUMENT_BYTES = 16 * 1024
_MAX_RESULT_BYTES = 16 * 1024
_EXECUTOR_STATUSES = frozenset({'ok', 'no_record', 'denied', 'unavailable', 'error', 'cancelled'})

BusinessStatus = Literal['ok', 'no_record', 'denied', 'unavailable', 'error', 'cancelled']
_Payload = dict[str, Any]
_Authorize = Callable[[str, _Payload | None, _Payload | None], bool]


@dataclass(frozen=True, slots=True)
class _ParameterValidator:
    types: dict[str, type]
    identifiers: dict[str, Callable[[str], bool]]

    def invalid_identifiers(self, args: _Payload) -> list[str]:
        invalid = []
        for key, check in self.identifiers.items():
            valid: object = None
            with suppress(Exception):
                valid = check(args[key])
            if type(valid) is not bool:
                raise ValueError("Expected a boolean identifier validator")
            if not valid:
                invalid.append(key)
        return invalid

    def __call__(self, args: _Payload) -> bool:
        return (all(type(value) is self.types[key] for key, value in args.items())
                and not self.invalid_identifiers(args))


@dataclass(slots=True)
class _CallGuard:
    """Keep the existing cancellation callable and a separate, single send-time authorization."""

    stopped: Callable[[], bool]
    permitted: Callable[[], bool]
    denied: bool = field(init=False, default=False)

    def __call__(self) -> bool:
        return self.stopped()

    def reauthorize(self) -> bool:
        # A transient denial must survive even if the provider recovers before the post-check.
        self.denied = self.denied or not self.permitted()
        return not self.denied


@dataclass(frozen=True)
class BusinessResult:
    status: BusinessStatus
    data: _Payload | None = None


@dataclass(frozen=True)
class Measure:
    """Trusted adapter's exact, additive integer metric on a complete, revisioned snapshot."""

    key: str
    partition: str
    field: str
    unit: str
    groups: tuple[str, ...]
    operation: Literal["count", "sum", "mean", "count_sum"]
    revision: str
    unit_column: str | None = None

    def render(self, payload: _Payload) -> str | None:
        def name(value: object) -> TypeGuard[str]:
            return type(value) is str and 0 < len(value) <= 64 and value.strip() == value and value.isprintable()

        fields = [self.key, self.partition, self.field]
        if self.unit_column is not None:
            fields.append(self.unit_column)
        if (type(self.groups) is not tuple or not 1 <= len(self.groups) <= 12
                or not all(name(value) for value in (*fields, self.revision, self.unit, *self.groups))
                or len(set(fields)) != len(fields) or len(set(self.groups)) != len(self.groups)
                or self.operation not in ("count", "sum", "mean", "count_sum")):
            return None
        rows, count = payload.get("records"), payload.get("matched")
        if (payload.get("complete") is not True or payload.get("revision") != self.revision
                or type(rows) is not list or type(count) is not int or not 0 < count == len(rows)):
            return None
        values: list[int] = []
        identifiers: set[str] = set()
        found: set[str] = set()
        for row in rows:
            if type(row) is not dict:
                return None
            key, group, value = row.get(self.key), row.get(self.partition), row.get(self.field)
            if (not name(key) or key in identifiers or not name(group) or type(value) is not int
                    or not 0 <= value <= 10**10 or self.unit_column and row.get(self.unit_column) != self.unit):
                return None
            identifiers.add(key)
            if group in self.groups:
                found.add(group)
                values.append(value)
        if found != set(self.groups):
            return None
        total = sum(values)
        return {
            "count": f"共 {len(values)} 条记录。",
            "sum": f"合计 {total} {self.unit}。",
            "count_sum": f"共 {len(values)} 条记录，合计 {total} {self.unit}。",
            "mean": f"平均每条记录 {Fraction(total, len(values))} {self.unit}。",
        }[self.operation]


@dataclass(frozen=True)
class BusinessTool:
    """Server-admitted read-only tool and its independent argument validator.

    The executor must honor the supplied relative timeout and cancellation
    callback. It owns the transport and must return only the intended
    business records and fields. The public schema describes that contract.
    """

    name: str
    description: str
    input_schema: _Payload
    execute: Callable[..., BusinessResult]
    validate_arguments: Callable[[_Payload], bool] = field(kw_only=True)
    history_scope: bool = field(default=False, kw_only=True)
    revision: str = field(default='', kw_only=True)
    verbatim: tuple[str, ...] = field(default=(), kw_only=True)
    measure: Callable[[str, _Payload, _Payload], Measure | None] | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        if (type(self.name) is not str or not _TOOL_NAME.fullmatch(self.name)
                or type(self.description) is not str or not 1 <= len(self.description.strip()) <= 2000
                or not callable(self.execute) or not callable(self.validate_arguments)
                or self.measure is not None and not callable(self.measure)
                or type(self.history_scope) is not bool or type(self.revision) is not str
                or len(self.revision) > 128 or self.history_scope and not self.revision.strip()):
            raise ValueError('Invalid business tool definition')
        schema = _json_object(self.input_schema, _MAX_ARGUMENT_BYTES)
        if (schema is None or schema.get('type') != 'object' or schema.get('additionalProperties') is not False
                or not isinstance(schema.get('properties'), dict)):
            raise ValueError('Business tool requires a closed argument object')
        required = schema.get('required', [])
        if (not isinstance(required, list) or any(type(key) is not str for key in required)
                or len(set(required)) != len(required) or not set(required) <= schema['properties'].keys()):
            raise ValueError('Invalid required business argument fields')
        if (type(self.verbatim) is not tuple or any(type(k) is not str for k in self.verbatim)
                or len(set(self.verbatim)) != len(self.verbatim)
                or any(k not in required or type(schema['properties'][k]) is not dict
                       or schema['properties'][k].get('type') != 'string' for k in self.verbatim)):
            raise ValueError('Verbatim fields must be required string parameters')
        object.__setattr__(self, 'input_schema', schema)


@dataclass(frozen=True, slots=True)
class ToolLink:
    """One declared join between two read-only, single-identifier lookups."""

    source: str
    target: str
    source_key: str
    field: str
    parameter: str
    records: str | None = None
    record_key: str | None = None

    def __post_init__(self) -> None:
        if (type(self.source) is not str or type(self.target) is not str or self.source == self.target
                or not _TOOL_NAME.fullmatch(self.source) or not _TOOL_NAME.fullmatch(self.target)):
            raise ValueError("Expected two distinct registered tools")
        keys = [self.source_key, self.field, self.parameter]
        keys.extend(k for k in (self.records, self.record_key) if k is not None)
        if (any(type(k) is not str or not k.isidentifier() or len(k) > 128 for k in keys)
                or (self.record_key or self.source_key) == self.field):
            raise ValueError("Expected distinct record columns and plain field names")

    def validate(self, source: BusinessTool, target: BusinessTool) -> None:
        if source.name != self.source or target.name != self.target:
            raise ValueError("Tool link mismatch")
        for tool, key in ((source, self.source_key), (target, self.parameter)):
            if tool.verbatim != (key,) or set(tool.input_schema["properties"]) != {key}:
                raise ValueError("Tool links require a single validated verbatim identifier")

    def bind(self, args: _Payload, data: _Payload) -> _Payload | None:
        rows = data.get(self.records) if self.records else [data]
        if type(rows) is not list or len(rows) != 1 or type(rows[0]) is not dict:
            return None
        identity = args[self.source_key]
        if type(identity) is not str or not identity.strip() or rows[0].get(self.record_key or self.source_key) != identity:
            return None
        value = rows[0].get(self.field)
        if type(value) is not str or not value or not value.isprintable() or value.strip() != value:
            return None
        return {self.parameter: value}


def _json_object(value: object, limit: int | None) -> _Payload | None:
    def valid(item: object, depth: int = 0) -> bool:
        if depth > 10:
            return False
        if type(item) is dict:
            return all(type(key) is str and valid(child, depth + 1) for key, child in item.items())
        if type(item) is list:
            return all(valid(child, depth + 1) for child in item)
        return type(item) in (str, int, float, bool, type(None))

    try:
        if type(value) is not dict or not valid(value):
            return None
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
        return json.loads(encoded) if limit is None or len(encoded) <= limit else None
    except (ValueError, TypeError, RecursionError, UnicodeError):
        return None


class BusinessCatalog:
    """A trusted factory binds actor and live run in the authorization callbacks.

    authorize(name, None, None) checks capability visibility. With arguments
    it checks the requested business scope. With data it must also check the
    exact returned records against that request and current actor permissions.
    The service identity, if any, never replaces the actor in these checks.
    """

    def __init__(self, tools: Iterable[BusinessTool] = (), *, authorize: _Authorize | None = None,
                 running: Callable[[], bool] | None = None,
                 links: Iterable[ToolLink] = (),
                 max_calls: int = 8, timeout: float = 8) -> None:
        if (type(max_calls) is not int or not 1 <= max_calls <= 32
                or type(timeout) not in (int, float) or not 0 < timeout <= TIMEOUT_MAX):
            raise ValueError('Invalid business tool limits')
        self._tools: dict[str, BusinessTool] = {}
        for tool in tools:
            if not isinstance(tool, BusinessTool) or tool.name in self._tools or len(self._tools) >= 32:
                raise ValueError('Invalid or duplicate business tool')
            self._tools[tool.name] = replace(tool)
        if self._tools and (not callable(authorize) or not callable(running)):
            raise ValueError('Business tool authorization and live run guards are required')
        self._authorize, self._running = authorize, running
        self._max_calls, self._timeout = max_calls, timeout
        self._calls = 0
        self._observations: list[tuple[str, _Payload, _Payload]] = []
        self._links: dict[tuple[str, str], ToolLink] = {}
        for link in links:
            if (not isinstance(link, ToolLink) or (link.source, link.target) in self._links
                    or link.source not in self._tools or link.target not in self._tools):
                raise ValueError("Duplicate or unavailable tool link")
            link.validate(self._tools[link.source], self._tools[link.target])
            self._links[link.source, link.target] = link
        self._issued: list[BusinessResult] = []
        self._lock = Lock()

    def _active(self) -> bool:
        with suppress(Exception):
            return self._running is not None and self._running() is True
        return False

    def _allowed(self, name: str, arguments: _Payload | None = None, data: _Payload | None = None) -> bool:
        with suppress(Exception):
            return self._authorize is not None and self._authorize(name, deepcopy(arguments), deepcopy(data)) is True
        return False

    @staticmethod
    def _reference_for(tool: BusinessTool, arguments: _Payload) -> _Payload:
        schema = json.dumps(tool.input_schema, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
        return {'tool': tool.name, 'revision': tool.revision,
                'schema': sha256(schema.encode()).hexdigest(), 'arguments': arguments}

    def reference(self, name: str, arguments: _Payload) -> _Payload | None:
        """Persist selectors only when the connector attests exact resource scope.

        For an opted-in tool, the preflight authorization of its validated
        arguments must cover every value the tool can return. Selectors are
        durable resource identities and cannot contain secrets or free text.
        The connector's preflight check must use locally available authority,
        since transcript requests cannot contact the business data source.
        """
        tool = self._tools.get(name) if type(name) is str else None
        if tool is None or not tool.history_scope:
            return None
        args = self._selector(tool, arguments)
        if args is None:
            return None
        # Python considers True, 1 and 1.0 equal. A receipt must bind the exact
        # JSON selector, including its scalar types, even for permissive schemas.
        selector = json.dumps(args, sort_keys=True)
        with self._lock:
            for observed_name, observed_args, _ in self._observations:
                if observed_name == name and json.dumps(observed_args, sort_keys=True) == selector:
                    return self._reference_for(tool, deepcopy(observed_args))
        return None

    @staticmethod
    def _selector(tool: BusinessTool, arguments: object) -> _Payload | None:
        # Transcript reads are local. Connector validators may contact business
        # services and must only run on authorized calls, never during replay.
        args = _json_object(arguments, _MAX_ARGUMENT_BYTES)
        schema = tool.input_schema
        if (args is None or not set(schema.get('required', ())) <= args.keys()
                or not args.keys() <= schema['properties'].keys()):
            return None
        types = {'string': (str,), 'integer': (int,), 'number': (int, float),
                 'boolean': (bool,), 'null': (type(None),), 'object': (dict,), 'array': (list,)}
        for key, value in args.items():
            spec = schema['properties'][key]
            if not isinstance(spec, dict):
                return None
            if 'type' in spec and (type(spec['type']) is not str or type(value) not in types.get(spec['type'], ())):
                return None
        return args

    def _resolve_reference(self, reference: _Payload) -> tuple[BusinessTool, _Payload] | None:
        if type(reference) is not dict or type(reference.get('tool')) is not str:
            return None
        tool = self._tools.get(reference['tool'])
        if tool is None or not tool.history_scope:
            return None
        args = self._selector(tool, reference.get('arguments'))
        if args is None or reference != self._reference_for(tool, args):
            return None
        return tool, args

    def can_read_reference(self, reference: _Payload) -> bool:
        """Recheck current resource permission without requerying business data."""
        resolved = self._resolve_reference(reference)
        if resolved is None:
            return False
        tool, args = resolved
        return (self._active() and self._allowed(tool.name)
                and self._allowed(tool.name, args) and self._active())

    def restore(self, reference: _Payload) -> BusinessResult:
        """Requery an exact known selector for a dependent, unfinished task."""
        resolved = self._resolve_reference(reference)
        if resolved is None:
            return BusinessResult('unavailable')
        tool, args = resolved
        return self.call(tool.name, args)

    def describe(self) -> list[_Payload]:
        if not self._tools or not self._active():
            return []
        visible: list[_Payload] = [{'name': name, 'description': tool.description,
                    'inputSchema': deepcopy(tool.input_schema)}
                   for name, tool in self._tools.items() if self._allowed(name)]
        by_name = {tool['name']: tool for tool in visible}
        for link in self._links.values():
            if link.source in by_name and link.target in by_name:
                by_name[link.target].setdefault('from_receipt', []).append(
                    {'source': link.source, 'field': link.field, 'parameter': link.parameter})
        return visible if self._active() else []

    def _issued_record(self, parent: BusinessResult) -> tuple[str, _Payload, _Payload]:
        # The transport result, a model-produced dict and an old turn's receipt
        # cannot stand in for the exact object issued by this live catalog.
        with self._lock:
            for index, receipt in enumerate(self._issued):
                if parent is receipt:
                    return self._observations[index]
        raise PermissionError("Receipt unavailable")

    def checked_receipts(self, receipts: tuple[BusinessResult, ...]) -> tuple[_Payload, ...]:
        if not self.revalidate():
            raise PermissionError("Business access changed")
        return tuple({'target': 'tool:' + name, 'status': 'ok', 'data': deepcopy(data)}
                     for name, _, data in map(self._issued_record, receipts))

    def measurement(self, question: str, parent: BusinessResult) -> str | None:
        """Only an opted-in reader can attest the exact requested filter, units and revision."""
        name, args, data = self._issued_record(parent)
        resolver = self._tools[name].measure
        if resolver is None:
            return None
        if not self.revalidate():
            raise PermissionError("Business access changed")
        plan = resolver(question, deepcopy(args), deepcopy(data))
        if plan is None:
            return None
        if type(plan) is not Measure or (answer := plan.render(data)) is None:
            raise ValueError("Incomplete business snapshot")
        if resolver(question, deepcopy(args), deepcopy(data)) != plan or not self.revalidate():
            raise PermissionError("Business snapshot changed")
        return answer

    def linked_arguments(self, name: str, parent: BusinessResult) -> _Payload | None:
        source, args, data = self._issued_record(parent)
        link = self._links.get((source, name))
        if link is None or not self.revalidate() or not self._allowed(name):
            raise PermissionError("Linked lookup unavailable")
        bound = link.bind(args, data)
        return None if bound is None else self._validated_args(name, bound)

    def task_reads(self, *user_text: str) -> "TaskReads":
        """Use a fresh ledger per task. Do not restore model text as a live receipt."""
        return TaskReads(self, user_text)

    def _validated_args(self, name: str, arguments: object) -> _Payload | None:
        tool = self._tools[name]
        args = _json_object(arguments, _MAX_ARGUMENT_BYTES)
        schema = tool.input_schema
        if (args is None or not set(schema.get('required', ())) <= args.keys()
                or not args.keys() <= schema['properties'].keys()):
            return None
        valid = False
        with suppress(Exception):
            valid = tool.validate_arguments(deepcopy(args)) is True
        return args if valid else None

    def call(self, name: str, arguments: _Payload, *, parent: BusinessResult | None = None) -> BusinessResult:
        tool = self._tools.get(name) if type(name) is str else None
        if tool is None:
            return BusinessResult('unavailable')
        if not self._active():
            return BusinessResult('cancelled')
        if not self._allowed(name):
            return BusinessResult('denied')
        if parent is not None:
            args = self.linked_arguments(name, parent)
            if args is None or args != arguments:
                return BusinessResult('denied')
        else:
            args = self._validated_args(name, arguments)
        if args is None:
            return BusinessResult('error')
        if not self._allowed(name, args):
            return BusinessResult('denied')
        if not self._active():
            return BusinessResult('cancelled')
        with self._lock:
            if self._calls >= self._max_calls:
                return BusinessResult('unavailable')
            self._calls += 1

        deadline = monotonic() + self._timeout
        guard = _CallGuard(lambda: monotonic() >= deadline or not self._active(),
                           lambda: (parent is None or self.revalidate())
                           and self._allowed(name) and self._allowed(name, args))
        # Connector faults still go through the cancellation and authorization checks below.
        result = BusinessResult('error')
        with suppress(Exception):
            result = tool.execute(deepcopy(args), cancelled=guard, timeout=self._timeout)
        if not self._active():
            return BusinessResult('cancelled')
        if guard.denied or not guard.permitted():
            return BusinessResult('denied')
        if not self._active():
            return BusinessResult('cancelled')
        if (monotonic() >= deadline or not isinstance(result, BusinessResult)
                or type(result.status) is not str or result.status not in _EXECUTOR_STATUSES):
            return BusinessResult('error')
        if result.status != 'ok':
            return BusinessResult(result.status) if result.data is None else BusinessResult('error')
        data = _json_object(result.data, _MAX_RESULT_BYTES)
        if data is None:
            return BusinessResult('error')
        if not self._allowed(name, args, data):
            return BusinessResult('denied')
        if not self._active():
            return BusinessResult('cancelled')
        if monotonic() >= deadline:
            return BusinessResult('error')
        receipt = BusinessResult('ok', data)
        with self._lock:
            self._observations.append((name, args, deepcopy(data)))
            self._issued.append(receipt)
        return receipt

    def _copy_observations_to(self, verifier: "BusinessCatalog") -> None:
        """Snapshot issued receipts for a new read-only check under the current actor."""
        verifier._observations = list(self._snapshot())

    def _snapshot(self) -> tuple[tuple[str, _Payload, _Payload], ...]:
        with self._lock:
            return deepcopy(tuple(self._observations))

    def revalidate(self) -> bool:
        """Recheck this execution's successful results before model output."""
        with self._lock:
            observations = tuple(self._observations)
        if not observations:
            return True
        return (self._active()
                and all(self._allowed(name) and self._allowed(name, args) and self._allowed(name, args, data)
                        for name, args, data in observations)
                and self._active())


class TaskReads:
    """Resolve synchronous workspace actions against this task's actual successful reads."""

    def __init__(self, catalog: BusinessCatalog, user_text: tuple[str, ...]):
        self._catalog = catalog
        self._inputs = user_text
        self._parents: list[BusinessResult] = []
        self._reads: dict[tuple[str, str], BusinessResult] = {}

    def execute(self, action: _Payload) -> tuple[BusinessResult, _Payload | None, bool]:
        catalog = self._catalog
        if not catalog._active():
            return BusinessResult("cancelled"), None, False
        if not catalog.revalidate():
            raise PermissionError("Business access changed")
        name = action.get("name")
        if type(name) is not str or name not in catalog._tools or action.get("kind") != "business":
            return BusinessResult("unavailable"), None, False
        parent = None
        args: _Payload | None
        if set(action) == {"kind", "name", "from_receipt"}:
            number = action["from_receipt"]
            if type(number) is not int or not 1 <= number <= len(self._parents):
                return BusinessResult("unavailable"), None, False
            parent = self._parents[number - 1]
            args = catalog.linked_arguments(name, parent)
        elif set(action) == {"kind", "name", "arguments"}:
            args = catalog._validated_args(name, action["arguments"])
            if args is not None:
                for field_name in catalog._tools[name].verbatim:
                    value = args.get(field_name)
                    if type(value) is not str or not value.strip() or not any(value in s for s in self._inputs):
                        return BusinessResult("unavailable"), None, False
        else:
            args = None
        if args is None:
            return BusinessResult("unavailable"), None, False
        key = name, json.dumps(args, sort_keys=True, allow_nan=False)
        previous = self._reads.get(key)
        if previous is None:
            previous = catalog.call(name, args, parent=parent)
            self._reads[key] = previous
        elif not (catalog._allowed(name) and catalog._allowed(name, args) and catalog.revalidate()):
            raise PermissionError("Business access changed")
        else:
            if previous.status == "ok":
                self._parents.append(previous)
            return previous, args, True
        if previous.status == "ok":
            self._parents.append(previous)
        return previous, args, False
