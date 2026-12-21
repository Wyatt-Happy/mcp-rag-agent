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
HISTORY_INPUT_CHARS = 32_768


def render(turns: History) -> str:
    """Fit recent authorized context to the model input. Keep the stored turns intact."""
    rows: list[str] = []
    remaining = HISTORY_INPUT_CHARS - 2  # JSON array brackets

    def excerpt(text: str, width: int) -> str:
        if len(text) <= 2 * width:
            return text
        return text[:width] + "…（中间内容已省略）…" + text[-width:]

    for question, answer in reversed(turns):
        width = remaining // 2
        while width > 0:
            row = json.dumps({"user": excerpt(question, width), "answer": excerpt(answer, width)},
                             ensure_ascii=False)
            if len(row) <= remaining:
                rows.append(row)
                remaining -= len(row) + 2  # separator before the next older turn
                break
            width //= 2  # Escaped characters can expand during JSON serialization.
        else:
            break
    return "[" + ", ".join(reversed(rows)) + "]"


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
