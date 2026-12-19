"""Compatibility checks for one host-managed full index and its embedding contract."""
from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from hashlib import sha256

from .auth import _identifier
from .models import ModelSet


class IndexConflict(RuntimeError):
    """The requested model, source or index state could not be verified."""


def probe_models(models: ModelSet) -> tuple[str, ...]:
    """Explicit synthetic requests. A passing probe says nothing about model quality."""
    plan = models.planner.complete('仅返回以下 JSON 对象 {"tasks":[]}', json_mode=True)
    try:
        if json.loads(plan) != {"tasks": []}:
            raise IndexConflict("Planner contract failed")
    except (ValueError, TypeError, RecursionError):
        raise IndexConflict("Planner contract failed") from None
    answer = models.answer.complete("兼容性检查。请简短回复 OK。")
    if type(answer) is not str or not answer.strip():
        raise IndexConflict("Answer contract failed")
    if models.rerank is None:
        return ("planner", "answer")
    order = models.rerank("alpha", ("beta", "alpha"))
    if type(order) is not tuple or any(type(n) is not int for n in order) or order not in ((0, 1), (1, 0)):
        raise IndexConflict("Rerank contract failed")
    return ("planner", "answer", "rerank")


def _sha(value: str) -> bool:
    return type(value) is str and bool(re.fullmatch("[0-9a-f]{64}", value))


@dataclass(frozen=True, slots=True)
class EmbeddingSpec:
    """Use the host's immutable fingerprint, including model revision and preprocessing."""

    fingerprint: str
    dimension: int

    def __post_init__(self) -> None:
        if not _sha(self.fingerprint) or type(self.dimension) is not int or not 1 <= self.dimension <= 4096:
            raise ValueError("Invalid embedding fingerprint or dimension")


@dataclass(frozen=True, slots=True)
class ChunkProof:
    count: int
    digest: str

    def __post_init__(self) -> None:
        if not _sha(self.digest) or type(self.count) is not int or self.count < 1:
            raise ValueError("Expected a nonempty verified source set")

    @classmethod
    def from_rows(cls, rows: Iterable[tuple[str, str]]) -> ChunkProof:
        """Bind each stable chunk identifier to its own source fingerprint."""
        items: dict[str, str] = {}
        for key, fingerprint in rows:
            if not _identifier(key) or key in items or not _sha(fingerprint):
                raise ValueError("Missing or duplicate source proof")
            items[key] = fingerprint
        digest = sha256()
        for pair in sorted(items.items()):
            digest.update(json.dumps(pair, separators=(",", ":")).encode() + b"\n")
        return cls(len(items), digest.hexdigest())


@dataclass(frozen=True, slots=True)
class IndexSnapshot:
    generation: int
    embedding: EmbeddingSpec
    chunks: ChunkProof
    binding_current: bool = True

    def __post_init__(self) -> None:
        if (type(self.generation) is not int or self.generation < 1 or type(self.embedding) is not EmbeddingSpec
                or type(self.chunks) is not ChunkProof or type(self.binding_current) is not bool):
            raise ValueError("Invalid index generation")

    def require_query(self, generation: int, embedding: EmbeddingSpec, vector: Sequence[float]) -> None:
        """Validate the query producer against this generation, never just the vector length."""
        try:
            if (self.binding_current and type(generation) is int and generation == self.generation
                    and type(embedding) is EmbeddingSpec and isinstance(vector, (list, tuple))
                    and self.embedding == embedding and len(vector) == embedding.dimension
                    and all(type(x) in (int, float) and math.isfinite(x) for x in vector)
                    and 0 < math.hypot(*vector) < math.inf):
                return
        except (TypeError, OverflowError, ValueError):
            pass
        raise IndexConflict("Query and index generation are incompatible")


@dataclass(frozen=True, slots=True)
class RebuildPlan:
    """Pinned management scope, target model, authorized source and current published receipt."""

    application: str
    library: str
    actor: str
    revision: int
    target: EmbeddingSpec
    source: ChunkProof
    active: IndexSnapshot | None

    def __post_init__(self) -> None:
        if (not all(_identifier(item) for item in (self.application, self.library, self.actor))
                or type(self.revision) is not int or self.revision < 0
                or type(self.target) is not EmbeddingSpec or type(self.source) is not ChunkProof
                or self.active is not None and type(self.active) is not IndexSnapshot):
            raise ValueError("Invalid rebuild scope")

    @property
    def needs_rebuild(self) -> bool:
        return (self.active is None or not self.active.binding_current
                or self.active.embedding != self.target or self.active.chunks != self.source)


def rebuild(expected: RebuildPlan, *, transaction: Callable[[], AbstractContextManager[object]],
            inspect: Callable[[], RebuildPlan], publish: Callable[[], bool]) -> IndexSnapshot:
    """The host must lock the authority and roll back pointers on any exception.

    inspect reauthorizes and independently reads source and index state. publish
    stages rows, checks every vector and backing row, and updates the locked pointer.
    A candidate is invisible outside the host transaction until final verification.
    """
    if type(expected) is not RebuildPlan:
        raise ValueError("Expected a pinned rebuild plan")
    with transaction():
        before = inspect()
        if type(before) is not RebuildPlan or before != expected:
            raise IndexConflict("Rebuild plan changed")
        if publish() is not True:
            raise IndexConflict("Index publication failed")
        after = inspect()
        if (type(after) is not RebuildPlan or after.active is None or after.needs_rebuild
                or after != replace(expected, active=after.active)
                or expected.active is not None and after.active.generation <= expected.active.generation):
            raise IndexConflict("Unverified index replacement")
        return after.active
    raise IndexConflict("Index transaction aborted")
