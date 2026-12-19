"""Execution-local identity and conversation binding, without an HTTP dependency."""
from __future__ import annotations

import json
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field

from .auth import Subject
from .evidence import Evidence

History = tuple[tuple[str, str], ...]
Guard = Callable[[], None]


def render(turns: History) -> str:
    return json.dumps([{"user": q, "answer": a} for q, a in turns], ensure_ascii=False)


@dataclass(frozen=True)
class Prior:
    turns: History = ()
    guards: tuple[Guard, ...] = ()

    def check(self) -> None:
        for guard in self.guards:
            if guard() is not None:
                raise PermissionError("Prior scope unavailable")

    def read(self) -> str:
        self.check()
        return render(self.turns)


@dataclass
class Binding:
    """Only the active task may refresh its credential. Never retain one in a verifier."""
    prior: Prior
    resolve: Callable[[], Subject] | None
    guards: list[Guard] = field(default_factory=list)

    def require(self, actor: Subject) -> None:
        if self.resolve is None or self.resolve() != actor:
            raise PermissionError("Run identity changed")


active_turn: ContextVar[Binding] = ContextVar("mra_active_turn")
answer_sources: ContextVar[dict[int, Evidence] | None] = ContextVar("mra_answer_sources", default=None)
