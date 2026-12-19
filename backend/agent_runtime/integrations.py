"""Bind host-authenticated identity, resource metadata and current access decisions."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from inspect import iscoroutine, iscoroutinefunction
from pathlib import Path
from typing import Any

from .auth import (
    _ACTIONS,
    _DOMAINS,
    Provider,
    Resource,
    Subject,
    _identifier,
    _path,
    _valid,
    load_document,
)

AccessService = Callable[[Mapping[str, object], object, object], object]
_CLAIMS = {"application", "user_id", "roles", "projects", "organizations"}
_RECORD = {"application", "name", "owner", "project", "organization"}
_FIELDS = _CLAIMS | _RECORD | {"domain", "action"}


def _columns(value: object, allowed: set[str] | frozenset[str],
             required: set[str] | None = None) -> dict[str, str]:
    if (type(value) is not dict or not value or not (required or set()) <= value.keys() <= allowed
            or not all(_identifier(item) for item in value.values())
            or len(set(value.values())) != len(value)):
        raise ValueError("Expected a unique mapping of supported fields")
    return dict(value)


def _synchronous(fn: object) -> None:
    if not callable(fn) or iscoroutinefunction(fn) or iscoroutinefunction(type(fn).__call__):
        raise ValueError("Expected a synchronous host function")


@dataclass(frozen=True, slots=True)
class _ServiceMap:
    domains: dict[str, str]
    actions: dict[str, str]
    fields: dict[str, str]
    names: dict[str, dict[str, str]]

    @classmethod
    def compile(cls, config: object) -> _ServiceMap:
        if (type(config) is not dict
                or not {"domains", "actions"} <= config.keys() <= {"domains", "actions", "fields", "names"}):
            raise ValueError("Expected service domain and action mappings")
        domains = _columns(config["domains"], _DOMAINS)
        actions = _columns(config["actions"], _ACTIONS)
        fields = {key: key for key in _FIELDS}
        if "fields" in config:
            fields.update(_columns(config["fields"], _FIELDS))
            if len(set(fields.values())) != len(fields):
                raise ValueError("Service field collision")
        names = config.get("names", {})
        if type(names) is not dict or not names.keys() <= domains.keys():
            raise ValueError("Expected resource names for a mapped domain")
        mapped = {}
        for domain, items in names.items():
            if type(items) is not dict or not all(_identifier(k) for k in items):
                raise ValueError("Invalid resource names")
            mapped[domain] = _columns(items, set(items))
        return cls(domains, actions, fields, mapped)

    def bind(self, application: str, service: AccessService) -> Provider:
        _synchronous(service)

        def check(subject: Subject, resource: Resource, action: str, arguments: object, data: object) -> bool:
            if not _valid(application, subject, resource, action):
                return False
            # Unlisted operations and names in a restricted domain fail before calling the host.
            with suppress(Exception):
                domain = resource.domain
                name = self.names[domain][resource.name] if domain in self.names else resource.name
                fields = {
                    "application": application, "user_id": subject.user_id,
                    "roles": sorted(subject.roles), "projects": sorted(subject.projects),
                    "organizations": sorted(subject.organizations), "action": self.actions[action],
                    "domain": self.domains[domain], "name": name, "owner": resource.owner,
                    "project": resource.project, "organization": resource.organization,
                }
                # Keep untrusted arguments and returned data separate from trusted identity fields.
                decision = service({self.fields[k]: v for k, v in fields.items()}, arguments, data)
                if iscoroutine(decision):
                    decision.close()
                return decision is True
            return False

        return check


class AccessMapping:
    """Compile trusted field names once. Resolve claims and permissions on every check."""

    def __init__(self, application: str, config: Mapping[str, object]):
        if (not _identifier(application) or not isinstance(config, Mapping)
                or not {"claims"} <= config.keys() <= {"claims", "resources", "providers"}):
            raise ValueError("Expected an application and identity mappings")
        self._application = application
        self._claims = _columns(config["claims"], _CLAIMS, {"application", "user_id"})
        resources = config.get("resources", {})
        providers = config.get("providers", {})
        if type(resources) is not dict or not resources.keys() <= _DOMAINS:
            raise ValueError("Unknown resource domain")
        if type(providers) is not dict or not providers.keys() <= {"external", "company"}:
            raise ValueError("Unknown service provider")
        self._resources = {k: _columns(v, _RECORD, {"application", "name"}) for k, v in resources.items()}
        self._services = {k: _ServiceMap.compile(v) for k, v in providers.items()}

    @classmethod
    def from_file(cls, application: str, path: Path) -> AccessMapping:
        return cls(application, load_document(path))

    def _extract(self, columns: Mapping[str, str], source: Mapping[str, object]) -> dict[str, Any]:
        if not isinstance(source, Mapping):
            raise PermissionError("Access denied")
        selected: dict[str, Any] = {}
        for key, column in columns.items():
            if column not in source:
                raise PermissionError("Access denied")
            value = source[column]
            if key in ("roles", "projects", "organizations"):
                if not isinstance(value, (tuple, list, frozenset)):
                    raise PermissionError("Access denied")
                items = tuple(value)
                if (not all(_identifier(v) for v in items)
                        or key == "organizations" and not all(_path(v) for v in items)):
                    raise PermissionError("Access denied")
                selected[key] = frozenset(items)
            elif not _identifier(value) or key == "organization" and not _path(value):
                raise PermissionError("Access denied")
            else:
                selected[key] = value
        if selected["application"] != self._application:
            raise PermissionError("Access denied")
        return selected

    def subject(self, claims: Mapping[str, object]) -> Subject:
        """Map claims verified by the host. No signature or login checks are performed here."""
        with suppress(Exception):
            return Subject(**self._extract(self._claims, claims))
        raise PermissionError("Access denied")

    def identity(self, current_claims: Callable[[], Mapping[str, object]]) -> Callable[[], Subject]:
        """Adapt a request-scoped resolver for AIApplication.identity."""
        _synchronous(current_claims)

        def current() -> Subject:
            with suppress(Exception):
                return self.subject(current_claims())
            raise PermissionError("Access denied")

        return current

    def resource(self, domain: str, record: Mapping[str, object]) -> Resource:
        """Resolve a trusted record from the requested or returned resource identifier."""
        with suppress(Exception):
            return Resource(domain=domain, **self._extract(self._resources[domain], record))
        raise PermissionError("Access denied")

    def providers(self, *, company: AccessService | None = None,
                  external: AccessService | None = None) -> dict[str, Provider]:
        """Supply synchronous trusted host functions to load_policy or Policy."""
        functions = {"company": company, "external": external}
        if self._services.keys() != {k for k, fn in functions.items() if fn is not None}:
            raise ValueError("Bind exactly the configured permission services")
        return {k: self._services[k].bind(self._application, fn)
                for k, fn in functions.items() if fn is not None}
