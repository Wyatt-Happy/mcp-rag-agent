"""Bind model roles to private endpoints without storing credentials in YAML."""
from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from math import hypot, isfinite
from pathlib import Path
from threading import TIMEOUT_MAX, Lock
from typing import Any

from .auth import load_document
from .execution import ExecutionSettings
from .gateway import (
    Cancelled,
    GatewayError,
    GatewayMetric,
    ModelGateway,
    _ModelEndpoint,
    _read_json,
)


class EmbeddingGateway(_ModelEndpoint):
    """One vector per input; reject partial batches and dimension drift."""

    _path = "/v1/embeddings"

    def __init__(self, base_url: str, model: str, *, dimensions: int | None = None,
                 protocol: str = "openai", **options: Any):
        super().__init__(base_url, model, **options)
        if dimensions is not None and (type(dimensions) is not int or dimensions < 1):
            raise ValueError("Expected positive vector dimensions")
        if protocol not in ("openai", "embedding_gemma"):
            raise ValueError("Unknown embedding protocol")
        self.protocol = protocol
        self.contract_sha256: str | None = None
        if protocol == "embedding_gemma":
            if not self._api_key or not re.fullmatch(r"eg2-[0-9a-f]{64}", model) or dimensions not in (None, 768):
                raise ValueError("EmbeddingGemma requires a key, eg2-<contract SHA256> model and 768 dimensions")
            self.contract_sha256 = model[4:]
            dimensions = 768
        self._configured = self._dimensions = dimensions
        self._dimension_lock = Lock()

    @property
    def dimensions(self) -> int | None:
        return self._dimensions

    def __call__(self, texts: tuple[str, ...], *,
                 cancelled: Cancelled | None = None) -> tuple[tuple[float, ...], ...]:
        if type(texts) is not tuple or not texts or any(type(text) is not str or not text.strip() for text in texts):
            raise ValueError("Expected a nonempty tuple of texts")
        if self.protocol == "embedding_gemma":
            # The native single-item endpoint accepts a scalar, not an OpenAI array.
            return tuple(self._embed((text,), "document", cancelled)[0] for text in texts)
        return self._embed(texts, "document", cancelled)

    def embed_query(self, text: str, *, cancelled: Cancelled | None = None) -> tuple[float, ...]:
        if type(text) is not str or not text.strip():
            raise ValueError("Expected a nonempty query")
        return self._embed((text,), "query", cancelled)[0]

    def _embed(self, texts: tuple[str, ...], purpose: str,
               cancelled: Cancelled | None) -> tuple[tuple[float, ...], ...]:
        native = self.protocol == "embedding_gemma"
        request: dict[str, Any] = {"model": self.model, "input": texts, "encoding_format": "float"}
        if native:
            request.update(input=texts[0], input_type=purpose)
        elif self._configured is not None:
            request["dimensions"] = self._configured
        body = json.dumps(request, ensure_ascii=False).encode()
        if native and len(body) > 1024 * 1024:
            raise ValueError("EmbeddingGemma input too large")
        with self._post(body, cancelled) as reply:
            data = _read_json(reply.response, 256 * 1024 if native else 32 * 1024 * 1024)
            rows = data.get("data")
            if ("error" in data or data.get("model", self.model) != self.model
                    or type(rows) is not list or len(rows) != len(texts)):
                raise GatewayError("invalid_response")
            if native:
                usage = data.get("usage")
                if (set(data) != {"object", "model", "input_type", "contract_sha256", "data", "usage"}
                        or data["object"] != "list" or data["input_type"] != purpose
                        or data["contract_sha256"] != self.contract_sha256
                        or type(usage) is not dict or set(usage) != {"prompt_tokens", "total_tokens"}
                        or type(usage["prompt_tokens"]) is not int or not 1 <= usage["prompt_tokens"] <= 8192
                        or type(usage["total_tokens"]) is not int or usage["total_tokens"] != usage["prompt_tokens"]):
                    raise GatewayError("invalid_response")
                reply.usage_tokens = usage["total_tokens"]
            batch: dict[int, tuple[float, ...]] = {}
            width = self._dimensions
            for row in rows:
                if type(row) is not dict:
                    raise GatewayError("invalid_response")
                i, vector = row.get("index"), row.get("embedding")
                if (type(i) is not int or not 0 <= i < len(texts) or i in batch
                        or type(vector) is not list or not vector or width is not None and len(vector) != width
                        or any(type(x) not in (float, int) or not isfinite(x) for x in vector) or not any(vector)):
                    raise GatewayError("invalid_response")
                if native and (set(row) != {"object", "index", "embedding"} or row["object"] != "embedding"
                               or abs(hypot(*vector) - 1) > 1e-3):
                    raise GatewayError("invalid_response")
                width = len(vector)
                batch[i] = tuple(map(float, vector))
            reply.check()
            with self._dimension_lock:
                if self._dimensions is not None and self._dimensions != width:
                    raise GatewayError("invalid_response")
                self._dimensions = width
            return tuple(batch[i] for i in range(len(texts)))


class Reranker(_ModelEndpoint):
    """Return a permutation of authorized input positions, never remote text."""

    _path = "/v1/rerank"

    def __call__(self, query: str, texts: tuple[str, ...], *,
                 cancelled: Cancelled | None = None) -> tuple[int, ...]:
        if (type(query) is not str or not query.strip() or type(texts) is not tuple or not texts
                or any(type(text) is not str or not text.strip() for text in texts)):
            raise ValueError("Expected a query and nonempty candidate texts")
        body = json.dumps({"model": self.model, "query": query, "documents": texts, "top_n": len(texts)},
                          ensure_ascii=False).encode()
        with self._post(body, cancelled) as reply:
            data = _read_json(reply.response, 256 * 1024)
            rows = data.get("results")
            if ("error" in data or data.get("model", self.model) != self.model
                    or type(rows) is not list or len(rows) != len(texts)):
                raise GatewayError("invalid_response")
            scores: dict[int, float] = {}
            for row in rows:
                if type(row) is not dict:
                    raise GatewayError("invalid_response")
                index, score = row.get("index"), row.get("relevance_score")
                if (type(index) is not int or not 0 <= index < len(texts) or index in scores
                        or (type(score) is not int and type(score) is not float) or not isfinite(score)):
                    raise GatewayError("invalid_response")
                scores[index] = score
            # A complete set of distinct in-range indices is a permutation.
            return tuple(sorted(scores, key=lambda i: (-scores[i], i)))


def _name(value: object) -> bool:
    return type(value) is str and bool(value) and value.isprintable() and value == value.strip()


def _validate_profile(value: object, *, rerank: bool, embedding: bool) -> None:
    required = {"endpoint_env", "model"}
    allowed = required | {"key_env", "model_env", "timeout_seconds", "max_concurrency"}
    if embedding:
        allowed.update({"dimensions", "protocol"})
    elif not rerank:
        allowed.update({"max_tokens", "enable_thinking", "temperature"})
    if type(value) is not dict or not required <= value.keys() <= allowed or not _name(value["model"]):
        raise ValueError("Invalid model profile fields")
    if "protocol" in value and value["protocol"] not in ("openai", "embedding_gemma"):
        raise ValueError("Unknown embedding protocol")
    if "dimensions" in value and (type(value["dimensions"]) is not int or value["dimensions"] < 1):
        raise ValueError("Expected positive vector dimensions")
    for field in ("endpoint_env", "key_env", "model_env"):
        if field in value and (type(value[field]) is not str
                               or not re.fullmatch(r"[a-zA-Z_]\w*", value[field], re.ASCII)):
            raise ValueError("Expected an environment variable name")
    timeout = value.get("timeout_seconds")
    tokens = value.get("max_tokens")
    concurrency = value.get("max_concurrency", 2)
    temperature = value.get("temperature", 0)
    if ("timeout_seconds" in value and (type(timeout) is not int and type(timeout) is not float
                                        or not 0 < timeout <= TIMEOUT_MAX)
            or type(concurrency) is not int or concurrency < 1
            or "max_tokens" in value and (type(tokens) is not int or tokens < 1)
            or type(temperature) not in (int, float) or not 0 <= temperature <= 1
            or type(value.get("enable_thinking", False)) is not bool):
        raise ValueError("Invalid model budget or thinking setting")


@dataclass(frozen=True, slots=True)
class ModelSet:
    """One shared gateway per selected chat alias. Reranking is opt-in."""

    planner: ModelGateway
    answer: ModelGateway
    rerank: Reranker | None = None
    embedding: EmbeddingGateway | None = None
    graph: ModelGateway | None = None

    @classmethod
    def from_file(cls, path: Path, *, env: Mapping[str, str] | None = None,
                  execution: ExecutionSettings | None = None, enable_rerank: bool | None = None,
                  enable_embedding: bool = True, enable_graph: bool = False,
                  metrics: Callable[[str, GatewayMetric], None] | None = None) -> ModelSet:
        """Bind selected profiles once. The optional observer receives only the alias and usage."""
        document = load_document(path)
        roles, profiles = document.get("models"), document.get("profiles")
        if (type(roles) is not dict or type(enable_embedding) is not bool or type(enable_graph) is not bool
                or enable_rerank is not None and type(enable_rerank) is not bool):
            raise ValueError("Expected model bindings")
        if set(document) == {"models"} and {"chat"} <= roles.keys() <= {"chat", "embedding", "rerank", "graph"}:
            profiles = roles
            roles = {"planner": "chat", "answer": "chat", **{k: k for k in profiles if k != "chat"}}
        elif (set(document) != {"models", "profiles"} or type(profiles) is not dict
              or not {"planner", "answer"} <= roles.keys() <= {"planner", "answer", "rerank", "embedding", "graph"}):
            raise ValueError("Expected bound planner, answer and optional model profiles")
        if not enable_graph:
            roles.pop("graph", None)
        if enable_rerank is False:
            roles.pop("rerank", None)
        if not enable_embedding:
            roles.pop("embedding", None)
        if (enable_rerank and "rerank" not in roles
                or any(not _name(alias) or alias not in profiles for alias in roles.values())
                or any(not _name(alias) for alias in profiles)):
            raise ValueError("Missing or invalid model alias")
        rank, vector = roles.get("rerank"), roles.get("embedding")
        if vector is not None and vector in (rank, roles["planner"], roles["answer"]):
            raise ValueError("Embedding requires a dedicated profile")
        if "graph" in roles and roles["graph"] in (rank, vector):
            raise ValueError("Graph extraction requires a chat profile")
        for alias, profile in profiles.items():
            if alias in roles.values() or (enable_rerank is not False and enable_embedding):
                _validate_profile(profile, rerank=alias == rank, embedding=alias == vector)

        # Keep unused profiles portable across hosts with different credentials.
        environment = os.environ if env is None else env
        settings = execution or ExecutionSettings()

        def resolve(name: str) -> str:
            value = environment.get(name)
            if type(value) is not str or not value.strip():
                raise ValueError(f"Expected a nonempty environment variable for {name}")
            return value

        def options(alias: str) -> dict[str, Any]:
            profile = profiles[alias]
            model = profile["model"]
            if "model_env" in profile:
                override = environment.get(profile["model_env"], "")
                if override != "":
                    if not _name(override):
                        raise ValueError("Invalid model name in environment")
                    model = override
            timeout = settings.operation_timeout_seconds if alias in (rank, vector) else settings.timeout_seconds
            return {
                "base_url": resolve(profile["endpoint_env"]),
                "model": model,
                "api_key": resolve(profile["key_env"]) if "key_env" in profile else None,
                "timeout": profile.get("timeout_seconds", timeout),
                "max_concurrency": profile.get("max_concurrency", execution.max_concurrency if execution else 2),
                "metrics": partial(metrics, alias) if metrics is not None else None,
                **{k: profile[k] for k in (
                    "enable_thinking", "max_tokens", "temperature", "dimensions", "protocol",
                ) if k in profile},
            }

        planner = ModelGateway(**options(roles["planner"]))
        answer = planner if roles["planner"] == roles["answer"] else ModelGateway(**options(roles["answer"]))
        graph = None
        if "graph" in roles:
            alias = roles["graph"]
            graph = {roles["planner"]: planner, roles["answer"]: answer}.get(alias) or ModelGateway(**options(alias))
        return cls(planner, answer, Reranker(**options(rank)) if rank is not None else None,
                   EmbeddingGateway(**options(vector)) if vector is not None else None, graph)
