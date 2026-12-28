"""Resolve opt-in built-in agents without importing or contacting their adapters."""
from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from importlib.util import find_spec
from typing import Any
from urllib.parse import urlsplit

from .gateway import _address

_BUILTINS = frozenset({"rag", "knowledge_graph", "web_search", "business"})
OPTIONAL_MODULES = {
    "knowledge_graph": ("relations", "graph_extract"),
    "web_search": ("web", "web_sources", "web_research", "web_pages", "web_document"),
    "milvus": ("milvus",),
    "mcp": ("mcp", "stdio"),
    "rag_files": ("rag",),
}
QUERY_LIMIT = 200


def modules(document: dict[str, Any], *, mcp: bool) -> frozenset[str]:
    """Resolve the same extensions at package build time and project startup."""
    enabled, _, _ = features(document)
    selected = set(enabled or ()) & {"knowledge_graph", "web_search"}
    options = document.get("features", {})
    if options.get("mcp") and not mcp:
        raise ValueError("MCP requires config/mcp.yaml")
    if mcp and options.get("mcp", True) and (enabled is None or "business" in enabled):
        selected.add("mcp")
    if options.get("rag_files"):
        selected.add("rag_files")
    rag = document.get("knowledge") is not None if enabled is None else "rag" in enabled
    storage = document.get("storage")
    if rag and type(storage) is dict and storage.get("index") == "milvus":
        selected.add("milvus")
    return frozenset(selected)


def require_modules(selected: frozenset[str]) -> None:
    for name in sorted(selected):
        if any(find_spec(f"agent_runtime.{module}") is None for module in OPTIONAL_MODULES[name]):
            raise ValueError(f"Missing MCP RAG module '{name}'. Rebuild the wheel with this application.yaml.")


def public_query_parts(value: object, user_questions: Sequence[str]) -> list[str]:
    """Bind every outbound query fragment to user-authored text before joining."""
    parts = [value] if isinstance(value, str) else value
    if not isinstance(parts, list) or not 1 <= len(parts) <= 3:
        return []
    if not all(isinstance(part, str) and 1 <= len(part.strip()) <= QUERY_LIMIT
               and part.strip().isprintable() and any(part.strip() in text for text in user_questions)
               for part in parts):
        return []
    parts = list(dict.fromkeys(part.strip() for part in parts))
    return parts if len(' '.join(parts)) <= QUERY_LIMIT else []


def features(document: dict[str, Any]) -> tuple[frozenset[str] | None, bool, bool | None]:
    """Return built-in agents, memory, and the optional explicit rerank switch."""
    if "features" not in document:
        agents = enabled_agents(document["agents"]) if "agents" in document else None
        return agents, True, None if agents is None or "rag" in agents else False
    items = document["features"]
    if ("agents" in document or type(items) is not dict
            or not items.keys() <= _BUILTINS | {"memory", "rerank", "mcp", "rag_files"}
            or any(type(value) is not bool for value in items.values())):
        raise ValueError("Expected boolean features without a second agents section")
    enabled = frozenset(name for name in _BUILTINS if items.get(name))
    if items.get("rerank") and "rag" not in enabled:
        raise ValueError("Reranking requires RAG")
    if items.get("rag_files") and "rag" not in enabled:
        raise ValueError("Original files require RAG")
    if items.get("mcp") and "business" not in enabled:
        raise ValueError("MCP requires business access")
    return enabled, items.get("memory", False), items.get("rerank", False)


def enabled_agents(settings: object) -> frozenset[str]:
    if type(settings) is not dict or not settings.keys() <= _BUILTINS:
        raise ValueError("Expected known agents")
    enabled = set()
    for name, entry in settings.items():
        if type(entry) is not dict or set(entry) != {"enabled"} or type(entry["enabled"]) is not bool:
            raise ValueError("Expected a boolean agent switch")
        if entry["enabled"]:
            enabled.add(name)
    return frozenset(enabled)


def web_settings(document: dict[str, Any], enabled: bool,
                 env: Mapping[str, str] | None) -> dict[str, Any] | None:
    config = document.get("web_search", {})
    if type(config) is not dict or config.get("enabled", enabled) is not enabled:
        raise ValueError("Inconsistent web search switches")
    if not enabled:
        return None
    variable = config.get("endpoint_env")
    limit = config.get("max_results", 5)
    if (not config.keys() <= {"enabled", "provider", "endpoint_env", "max_results", "allow_internal_data",
                              "preferred_sites", "read_pages", "engines", "dns_server_env", "dns_source_env"}
            or config.get("provider") != "searxng" or config.get("allow_internal_data", False) is not False
            or type(variable) is not str or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", variable)
            or type(limit) is not int or not 1 <= limit <= 20):
        raise ValueError("Expected a public-query SearXNG configuration")
    endpoint = (os.environ if env is None else env).get(variable)
    if not endpoint:
        raise ValueError("Missing SearXNG endpoint")
    validate_web_endpoint(endpoint)
    settings: dict[str, Any] = {"endpoint": endpoint, "max_results": limit}
    for key in ("read_pages", "engines"):
        if key in config:
            settings[key] = config[key]
    for option in ("dns_server", "dns_source"):
        if option + "_env" in config:
            key = config[option + "_env"]
            if type(key) is not str or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", key):
                raise ValueError("Invalid DNS environment variable")
            settings[option] = (os.environ if env is None else env).get(key, "")
            if not settings[option]:
                raise ValueError("Missing page DNS setting")
    if "preferred_sites" in config:
        from .web_sources import preferred_domains
        settings["preferred_sites"] = preferred_domains(config["preferred_sites"])
    if set(config) & {"read_pages", "engines", "dns_server_env", "dns_source_env"}:
        from .web import WebSearchAgent
        WebSearchAgent(**settings)
    return settings


def validate_web_endpoint(endpoint: str) -> None:
    """Require a private literal address; never resolve DNS or include credentials."""
    try:
        _address(endpoint, "/search")
        parsed = urlsplit(endpoint)
        if (parsed.path not in ("", "/", "/search", "/search/") or parsed.hostname == "localhost"
                or parsed.netloc.endswith(":")):
            raise ValueError
    except ValueError:
        raise ValueError("Invalid private SearXNG endpoint") from None
