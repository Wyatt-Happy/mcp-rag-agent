"""Evidence returned by knowledge adapters without storage or Django dependencies."""
from dataclasses import asdict, dataclass
from typing import Any

from .auth import _identifier


@dataclass(frozen=True, slots=True)
class Relation:
    """Portable value type. Constructing a relation does not install or enable a graph."""

    subject: str
    predicate: str
    object: str
    source: str

    def __post_init__(self) -> None:
        if not all(_identifier(x) and len(x) <= 512 for x in asdict(self).values()):
            raise ValueError("Expected a sourced relationship")


@dataclass(frozen=True, slots=True)
class Evidence:
    """A detached excerpt and its original locator, never an ORM object or access grant."""

    text: str
    chunk_id: str
    version_id: int
    source_chunk_id: str
    parse_artifact_id: int | None
    locator: dict[str, Any]
    standard_context: dict[str, Any] | None = None
