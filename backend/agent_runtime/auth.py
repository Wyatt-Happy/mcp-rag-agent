"""Read-only policy decisions for trusted host identities and resource descriptors."""

from collections.abc import Callable, Hashable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from inspect import iscoroutinefunction
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, TypeGuard

if TYPE_CHECKING:
    from .matrix import AccessMatrix


@dataclass(frozen=True, slots=True)
class Subject:
    """Resolved by the host, never constructed from model or query fields."""

    application: str
    user_id: str
    roles: frozenset[str] = frozenset()
    projects: frozenset[str] = frozenset()
    organizations: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Resource:
    application: str
    domain: str
    name: str
    owner: str | None = None
    project: str | None = None
    organization: str | None = None
    label: str | None = None


Provider = Callable[[Subject, Resource, str, object, object], bool]
_DOMAINS = frozenset(
    {
        "agents",
        "tools",
        "business_data",
        "knowledge",
        "models",
        "memory",
        "files",
        "network",
    }
)
_ADAPTERS = frozenset({"builtin", "external", "company", "custom"})
_ACTIONS = frozenset({"read", "invoke", "search", "generate"})


def _identifier(value: object) -> TypeGuard[str]:
    return (
        type(value) is str
        and bool(value)
        and value == value.strip()
        and value.isprintable()
    )


def _path(value: str) -> bool:
    return (
        _identifier(value)
        and "\\" not in value
        and all(
            _identifier(part) and part not in (".", "..") for part in value.split("/")
        )
    )


def _valid(application: str, subject: Subject, resource: Resource, action: str) -> bool:
    return (
        type(subject) is Subject
        and type(resource) is Resource
        and _identifier(subject.application)
        and _identifier(resource.application)
        and subject.application == application == resource.application
        and _identifier(subject.user_id)
        and _identifier(resource.name)
        and _identifier(resource.domain)
        and resource.domain in _DOMAINS
        and _identifier(action)
        and action in _ACTIONS
        and all(
            type(values) is frozenset and all(_identifier(item) for item in values)
            for values in (subject.roles, subject.projects, subject.organizations)
        )
        and all(_path(org) for org in subject.organizations)
        and (resource.owner is None or _identifier(resource.owner))
        and (resource.project is None or _identifier(resource.project))
        and (resource.organization is None or _path(resource.organization))
        and (resource.label is None or _identifier(resource.label))
    )


def _rule(config: object, providers: Mapping[str, Provider]) -> Provider:
    if not isinstance(config, Mapping) or not _identifier(
        name := config.get("provider")
    ):
        raise ValueError("Missing authorization provider")
    if name == "public":
        if (
            set(config) != {"provider", "scope", "allow_write"}
            or config["scope"] != "current_application"
            or config["allow_write"] is not False
        ):
            raise ValueError(
                "Public access requires explicit read-only application scope"
            )
        return lambda *_: True
    if name == "role":
        roles = config.get("roles")
        if (
            set(config) != {"provider", "roles"}
            or type(roles) is not list
            or not roles
            or not all(_identifier(role) for role in roles)
        ):
            raise ValueError("Expected a nonempty roles list")
        allowed = frozenset(roles)
        return lambda subject, *_: not allowed.isdisjoint(subject.roles)
    if set(config) != {"provider"}:
        raise ValueError("Unsupported authorization settings")
    if name == "owner":
        return lambda subject, resource, *_: subject.user_id == resource.owner
    if name == "project":
        return lambda subject, resource, *_: resource.project in subject.projects
    if name == "organization":
        return lambda subject, resource, *_: any(
            resource.organization == org
            or (resource.organization or "").startswith(org + "/")
            for org in subject.organizations
        )
    if name in _ADAPTERS:
        return providers.get(name, lambda *_: False)
    raise ValueError("Unknown authorization provider")


@dataclass(frozen=True, slots=True, init=False)
class Policy:
    """Compile configuration once. Re-evaluate the supplied claims and callbacks on every use."""

    application: str
    requires_evidence_scope: bool
    matrix: "AccessMatrix | None"
    _rules: Mapping[str, Provider] = field(repr=False)

    def __init__(
        self,
        application: str,
        config: Mapping[str, object],
        *,
        providers: Mapping[str, Provider] | None = None,
    ) -> None:
        if not _identifier(application) or not isinstance(config, Mapping):
            raise ValueError("Invalid application or authorization settings")
        if providers is None:
            providers = {}
        if (
            not isinstance(providers, Mapping)
            or not set(providers) <= _ADAPTERS
            or any(
                not callable(fn) or iscoroutinefunction(fn) for fn in providers.values()
            )
        ):
            raise ValueError("Expected registered synchronous authorization adapters")
        matrix = None
        if config.get("provider") == "matrix":
            from .matrix import AccessMatrix

            matrix = AccessMatrix(application, config)
            rules: dict[str, Provider] = dict.fromkeys(_DOMAINS, matrix.allows)
        elif config.get("provider") == "hybrid":
            domains = set(config) - {"provider"}
            if not domains or not domains <= _DOMAINS:
                raise ValueError("Expected known authorization domains")
            rules = {domain: _rule(config[domain], providers) for domain in domains}
        else:
            rules = dict.fromkeys(_DOMAINS, _rule(config, providers))
        object.__setattr__(self, "matrix", matrix)
        object.__setattr__(self, "application", application)
        knowledge = config.get("knowledge") if config.get("provider") == "hybrid" else config
        # Host providers already inspect the entire returned batch. Local rules
        # need an independent trusted descriptor for every hit, even in public mode.
        object.__setattr__(self, "requires_evidence_scope",
                           isinstance(knowledge, Mapping) and knowledge.get("provider") not in _ADAPTERS)
        object.__setattr__(self, "_rules", MappingProxyType(rules))

    def require(
        self,
        subject: Subject,
        resource: Resource,
        action: str = "read",
        arguments: object = None,
        data: object = None,
    ) -> None:
        """Only literal True authorizes. Do not expose a provider's exception or payload."""
        if _valid(self.application, subject, resource, action):
            rule = self._rules.get(resource.domain)
            if rule is not None:
                # The host audits the denial. Keep provider faults and any private data out of it.
                with suppress(Exception):
                    if rule(subject, resource, action, arguments, data) is True:
                        return
        raise PermissionError("Access denied")


def load_policy(
    application: str, path: Path, *, providers: Mapping[str, Provider] | None = None
) -> Policy:
    """Load one strict permissions document. Never import a provider by configured path."""
    document = load_document(path)
    if set(document) != {"authorization"}:
        raise ValueError("Expected exactly one authorization section")
    return Policy(application, document["authorization"], providers=providers)


def load_document(path: Path) -> dict[str, Any]:
    """Read strict YAML with string keys, no duplicate keys, aliases or custom tags."""
    import yaml

    class StrictLoader(yaml.SafeLoader):
        def construct_mapping(
            self, node: yaml.Node, deep: bool = False
        ) -> dict[Hashable, object]:
            if not isinstance(node, yaml.MappingNode) or any(
                key.tag != "tag:yaml.org,2002:str" for key, _ in node.value
            ):
                raise ValueError("Expected text keys without YAML merges")
            result = super().construct_mapping(node, deep)
            if len(result) != len(node.value):
                raise ValueError("Duplicate configuration key")
            return result

    try:
        text = path.read_text(encoding="utf-8")
        forbidden = (yaml.tokens.AliasToken, yaml.tokens.TagToken)
        if any(
            isinstance(token, forbidden)
            for token in yaml.scan(text, Loader=StrictLoader)
        ):
            raise ValueError("YAML aliases and explicit tags are not accepted")
        document = yaml.load(text, Loader=StrictLoader)
    except (yaml.YAMLError, RecursionError):
        raise ValueError("Invalid configuration YAML") from None
    if type(document) is not dict:
        raise ValueError("Expected YAML mapping")
    return document
