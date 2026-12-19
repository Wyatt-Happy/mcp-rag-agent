"""Project-local, explicit grants. The host alone supplies verified, current roles."""
from collections.abc import Mapping
from types import MappingProxyType

from .auth import Resource, Subject, _identifier, _valid

_ACTIONS = frozenset({"read", "create", "update", "delete"})


def _names(items: object) -> frozenset[str]:
    if type(items) is not list or not all(_identifier(item) for item in items) or len(set(items)) != len(items):
        raise ValueError("Expected a list of unique names")
    return frozenset(items)


class AccessMatrix:
    """Explicit role -> action -> content labels. No ordering or implicit admin role."""

    def __init__(self, application: str, config: Mapping[str, object]):
        if (not _identifier(application) or config.get("provider") != "matrix"
                or not {"provider", "project", "permissions"} <= config.keys()
                <= {"provider", "project", "labels", "permissions"}
                or not _identifier(project := config.get("project"))):
            raise ValueError("Expected a project and permissions")
        rows = config["permissions"]
        if type(rows) is not dict or not rows or not all(_identifier(key) for key in rows):
            raise ValueError("Expected named roles")
        self.application, self.project = application, project
        self.labels = _names(config.get("labels", list(rows)))
        if not self.labels:
            raise ValueError("Expected known document labels")
        grants = {}
        for role, row in rows.items():
            if type(row) is not dict or not {"read"} <= row.keys() <= _ACTIONS | {"agents"}:
                raise ValueError("Every role must explicitly declare read access")
            values = {action: _names(row.get(action, [])) for action in _ACTIONS}
            if not values["read"] <= self.labels or any(not value <= values["read"] for value in values.values()):
                raise ValueError("Unknown label or write outside read scope")
            # Legacy tables never grant external egress or graph access implicitly.
            values["agents"] = _names(row.get("agents", ["rag", "business"]))
            grants[role] = MappingProxyType(values)
        self._grants = MappingProxyType(grants)

    def permitted(self, user: Subject, action: str = "read") -> frozenset[str]:
        # Bind roles to ONE project. Never combine a role from A with membership in B.
        if (not _valid(self.application, user, Resource(self.application, "agents", "dispatcher"), "invoke")
                or user.projects != frozenset({self.project}) or not user.roles
                or not user.roles <= self._grants.keys() or action not in _ACTIONS):
            raise PermissionError("Access denied")
        return frozenset(label for role in user.roles for label in self._grants[role][action])

    def agents(self, user: Subject) -> frozenset[str]:
        self.permitted(user)
        return frozenset(name for role in user.roles for name in self._grants[role]["agents"])

    def require(self, user: Subject, action: str, label: str) -> None:
        if not _identifier(label) or label not in self.permitted(user, action):
            raise PermissionError("Access denied")

    def allows(self, user: Subject, resource: Resource, action: str, arguments: object, data: object) -> bool:
        labels = self.permitted(user)
        if resource.project is not None and resource.project != self.project:
            return False
        allowed = self.agents(user)
        if resource.domain == "agents" and resource.name != "dispatcher" and resource.name not in allowed:
            return False
        if resource.domain in {"tools", "business_data"} and "business" not in allowed:
            return False
        if resource.domain in {"knowledge", "files"} and "rag" not in allowed:
            return False
        if resource.domain == "network":
            return action == "search" and resource.name == "web_search" and "web_search" in allowed
        if resource.domain in {"agents", "tools", "models"}:
            expected = "generate" if resource.domain == "models" else "invoke"
            return action == expected and (resource.label is None or resource.label in labels)
        if resource.domain == "memory":
            return action == "read" and user.user_id == resource.owner
        if resource.project != self.project:
            return False
        if resource.domain == "knowledge" and action == "search":
            return bool(labels)
        return (resource.domain in {"files", "knowledge", "business_data"}
                and action == "read" and resource.label in labels)
