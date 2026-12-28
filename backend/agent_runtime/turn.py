"""Execution-local identity and conversation binding, without an HTTP dependency."""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field

from .auth import Subject
from .evidence import Evidence

History = tuple[tuple[str, str], ...]
Guard = Callable[[], None]
HISTORY_INPUT_CHARS = 32_768
_POINT = re.compile(
    r"(?m)^[ \t]*(?:#{1,6}[ \t]+|[-*+•][ \t]+|(?:\*\*)?"
    r"(?:[（(]?(?:[0-9]{1,4}|[一二三四五六七八九十百]+)[)）、．]|[0-9]{1,4}\.(?!\d)|第[一二三四五六七八九十百0-9]+[点项条步]))"
)


def answer_excerpt(answer: str, room: int) -> str:
    """Preserve a long answer's outline as literal excerpts, never reconstructed facts."""
    if len(answer) <= room:
        return answer
    marker = "…（中间内容已省略）…"
    if room <= len(marker):
        return marker if room == len(marker) else ""
    available = room - len(marker)
    # Preserve the introduction and conclusion. Spend part of the intervening
    # space on the beginning of each list item, in order, when that is possible.
    left = available // 4
    right = len(answer) - left
    points: list[int] = []
    for match in _POINT.finditer(answer, left, right):
        points.append(match.start())
        if len(points) * 12 > available // 2:
            points = []
            break
    if points:
        prefix = "\n…（各项原文节选）\n"
        width = (available - 2 * left - len(prefix)) // len(points) - 2
        if width >= 10:
            excerpts = [answer[start:min(start + width, stop)].rstrip()
                        for start, stop in zip(points, [*points[1:], right], strict=True)]
            return answer[:left] + prefix + "…\n".join(excerpts) + marker + answer[right:]
    return answer[:available // 2] + marker + answer[len(answer) - (available + 1) // 2:]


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
            row = json.dumps({"user": excerpt(question, width), "answer": answer_excerpt(answer, 2 * width)},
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
