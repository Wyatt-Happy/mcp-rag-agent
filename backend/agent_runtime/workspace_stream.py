"""Drive workspace model streams without coupling the model loop to a web framework."""
from __future__ import annotations

import json
from collections.abc import Callable, Generator, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from functools import partial
from time import monotonic
from typing import Protocol

from .answer_visibility import AnswerVisibility, strip_private_blocks

_NEXT_STREAM, _READ_PART = object(), object()


class Reasoning(Protocol):
    flush_at: float | None

    def append(self, text: str, now: float) -> bool: ...
    def flush(self) -> Iterable[object]: ...
    def finish(self) -> Iterable[object]: ...


class ModelEvent(Protocol):
    @property
    def kind(self) -> str: ...

    @property
    def text(self) -> str: ...


class InvalidReply(RuntimeError):
    """The buffered model reply violates the host's format or size contract."""


def continuation_prompt(prompt: str, delivered: Sequence[str], cited: Sequence[int], limit: int, *,
                        draft: bool = False) -> str:
    if not delivered:
        return prompt
    if draft:
        return (prompt + '\n以下是本轮尚未交付的待核验草稿末段，仅作为接续数据。请从片段末尾'
                '直接续写，只输出新增正文，保持原有格式，引用沿用原资料编号。\n'
                + json.dumps({'待核验草稿末段': ''.join(delivered)[-limit:]}, ensure_ascii=False))
    return (prompt + '\n以下是本轮已送达正文的末段，仅作为接续数据。请从片段末尾'
            '直接续写，只输出新增部分，保留与前文相同的格式，引用请沿用原资料编号。\n'
            + json.dumps({'已送达正文': ''.join(delivered)[-limit:],
                          '显示编号至原资料编号': [index + 1 for index in cited]}, ensure_ascii=False))


@dataclass
class ModelStream:
    """Single-use stream. The host retains its own authorization and persistence callbacks."""

    start: Callable[[], Iterable[object]]
    authorize: Callable[[], None]
    wait: Callable[[float], object]
    clock: Callable[[], float] = monotonic
    budget: Callable[[bool], object] | None = None
    check_connection: Callable[[], None] | None = None
    started: Callable[[], None] | None = None
    _parts: Iterator[object] | None = field(init=False, default=None)
    _attempts: int = field(init=False, default=0)
    _delay: float = field(init=False, default=1)
    _poll_slice: float | None = field(init=False, default=None)

    def close(self) -> None:
        parts, self._parts = self._parts, None
        if parts is not None and hasattr(parts, 'close'):
            parts.close()

    def _retry(self) -> Iterator[object]:
        until = self.clock() + self._delay
        while self.clock() < until:
            self.authorize()
            yield None
            # In a pair a blocking backoff would stall the other transport
            # while it owns the available slot. Let it drain until it closes
            # or the next authorization check is due. Keep the retry deadline.
            wake = min(until, self.clock() + .5)
            while self._poll_slice is not None and self.clock() < wake:
                if self.check_connection:
                    self.check_connection()
                yield _NEXT_STREAM
            if (remaining := wake - self.clock()) > 0:
                self.wait(remaining)
        self.authorize()
        self._delay = min(15, self._delay * 2)

    def _reserve(self) -> Iterator[object]:
        if self.budget is not None:
            yield self.budget(bool(self._attempts))
            # The consumer can pause at the budget event while access changes.
            self.authorize()
        self._attempts += 1

    def _read(self, timeout: float, *, start: Callable[[], Iterable[object]] | None = None) -> object:
        if self._parts is None:
            self._parts = iter((self.start if start is None else start)())
            if self.started is not None:
                self.started()
        if hasattr(self._parts, 'poll'):
            return self._parts.poll(timeout=timeout)
        return next(self._parts)

    def collect_reply(self, limit: int | None = None, *, control_interval: float | None = None,
                      optional: bool = False) -> Generator[object, None, str]:
        """Collect until the provider stops, unless the caller explicitly supplies a bound."""
        reply: list[str] = []
        size = 0
        self.authorize()
        check_after = self.clock() + (control_interval or 0)
        heartbeat = self.clock() + 1
        try:
            while True:
                if self.check_connection:
                    self.check_connection()
                if control_interval is None or self.clock() >= check_after:
                    self.authorize()
                    check_after = self.clock() + (control_interval or 0)
                if self._parts is None:
                    yield from self._reserve()
                deadline = heartbeat if control_interval is None else min(check_after, heartbeat)
                # Give the other reader a turn. This is just a poll interval:
                # neither the lifetime nor the size of a reply is bounded.
                if self._poll_slice is not None:
                    deadline = min(deadline, self.clock() + self._poll_slice)
                try:
                    part = self._read(max(.001, deadline - self.clock()))
                except StopIteration:
                    break
                except RuntimeError as error:
                    if optional:
                        # Let the main request take the slot. The caller can
                        # still require a full dependent review afterwards.
                        return ''
                    if getattr(error, 'retryable', False) is not True:
                        raise
                    self.close()
                    reply.clear()
                    size = 0
                    yield from self._retry()
                    check_after = self.clock() + (control_interval or 0)
                    continue
                if control_interval is None:
                    self.authorize()
                if (part is None and self._poll_slice is None) or self.clock() >= heartbeat:
                    heartbeat = self.clock() + 1
                    yield None
                if part is None:
                    if self._poll_slice is not None:
                        yield _NEXT_STREAM
                    continue
                if not isinstance(part, str):
                    raise InvalidReply('invalid_model_response')
                size += len(part) if control_interval is not None else len(part.encode('utf-8'))
                if limit is not None and size > limit:
                    raise InvalidReply('invalid_model_response')
                reply.append(part)
                if self._poll_slice is not None:
                    yield _READ_PART
        finally:
            self.close()
        self.authorize()
        return ''.join(reply)

    def collect_pair(self, independent: ModelStream, *, control_interval: float) -> Generator[object, None, tuple[str, str]]:
        """Overlap two private reads on the same authorization scope.

        Worker threads belong to the transports. Authorization, event writes
        and completion all stay on the host's original thread. Never expose a
        partial result, even if one of the reads finished before cancellation.
        """
        primary = self.collect_reply(control_interval=control_interval)
        secondary = independent.collect_reply(control_interval=control_interval, optional=True)
        pending = {0: primary, 1: secondary}
        results = ['', '']
        streams = self, independent
        # If one lane is emitting, do not slow it down by waiting for the
        # other lane's first token on every iteration. Retire the time slice
        # as soon as only one lane is left.
        self._poll_slice = independent._poll_slice = .025
        try:
            while pending:
                for index, reader in tuple(pending.items()):
                    if len(pending) == 1:
                        streams[index]._poll_slice = None
                    try:
                        event = next(reader)
                    except StopIteration as done:
                        results[index] = done.value
                        del pending[index]
                        continue
                    if event is _NEXT_STREAM or event is _READ_PART:
                        if len(pending) == 2:
                            streams[1 - index]._poll_slice = .001 if event is _READ_PART else .025
                    else:
                        yield event
            self.authorize()
            independent.authorize()
            return results[0], results[1]
        finally:
            self._poll_slice = independent._poll_slice = None
            try:
                secondary.close()
            finally:
                primary.close()

    def stream_answer(
        self, *, delivered: list[str], feed: Callable[[str], str], reset: Callable[[], None],
        publish: Callable[[str], object], reasoning: Reasoning, emit_reasoning: Callable[[object], object],
        event_type: type[ModelEvent], response_limit: int | None, private: bool, calculation: bool,
        suppress_reasoning: bool, eof: bool, batch_seconds: float, batch_parts: int, batch_chars: int,
        repair_private: Callable[[], Iterable[object]] | None = None,
        defer_publication: bool = False,
        continue_draft: Callable[[str], Iterable[object]] | None = None,
    ) -> Generator[object, None, str]:
        """Yield authorized batches. Return private output or the last batch for host-side finalization."""
        buffer: list[str] = []
        size = chars = 0
        sent = bool(delivered)
        flush_after = 0.
        heartbeat = check_after = self.clock() + 1
        attempt_start = len(delivered)
        visibility = None if private or calculation else AnswerVisibility()
        stream_prose = not private and not defer_publication
        # An unverified draft belongs only to this invocation. Keep original
        # source numbers until the full prose can go through the host once.
        if not defer_publication or visibility is None or delivered:
            continue_draft = None
        draft_prefix = ''
        has_prose = bool(delivered)
        start = self.start
        leading: list[str] = []

        def joined_draft(*, continuing: bool = False) -> str:
            segment = ''.join(buffer)
            if not segment.strip() or (continuing and draft_prefix.rstrip().endswith(segment.strip())):
                raise InvalidReply('model_incomplete_response')
            combined = draft_prefix + segment
            # A citation opener at the end of one attempt could also be the
            # first half of a private marker completed by the next attempt.
            if strip_private_blocks(combined) != combined:
                raise InvalidReply('model_incomplete_response')
            return combined

        def render(text: str) -> str:
            nonlocal has_prose
            if not text or private:
                return text
            if visibility is not None and not has_prose:
                if not text.strip():
                    leading.append(text)
                    return ''
                text = ''.join(leading) + text
                leading.clear()
                has_prose = True
            return text if continue_draft is not None else feed(text)

        def send_reasoning(payloads: Iterable[object]) -> Iterator[object]:
            nonlocal heartbeat
            for payload in payloads:
                self.authorize()
                heartbeat = self.clock() + 1
                yield emit_reasoning(payload)

        try:
            while not eof:
                if calculation:
                    self.authorize()
                elif self.check_connection:
                    self.check_connection()
                deadline = heartbeat
                if not calculation:
                    deadline = min(deadline, check_after)
                    if buffer and stream_prose:
                        deadline = min(deadline, flush_after)
                    if reasoning.flush_at is not None:
                        deadline = min(deadline, reasoning.flush_at)
                timeout = min(1, max(.001, deadline - self.clock()))
                if self._parts is None:
                    yield from self._reserve()
                    attempt_start = len(delivered)
                try:
                    part = self._read(timeout, start=start)
                except StopIteration:
                    if visibility is not None and (tail := render(visibility.finish())):
                        buffer.append(tail)
                    if draft_prefix and visibility is not None and (visibility.incomplete or visibility.unmatched):
                        raise InvalidReply('model_incomplete_response')
                    if (not draft_prefix and visibility is not None and visibility.saw_marker and not has_prose
                            and not delivered and repair_private is not None):
                        # Only a normally completed attempt with no public prose
                        # may be regenerated. Reuse host grants and checked inputs,
                        # never replay tools or feed a hidden draft into the retry.
                        self.authorize()
                        self.close()
                        start, repair_private = repair_private, None
                        buffer.clear()
                        leading.clear()
                        size = chars = 0
                        visibility = AnswerVisibility()
                        reset()
                        continue
                    break
                except RuntimeError as error:
                    if getattr(error, 'retryable', False) is not True:
                        raise
                    self.authorize()
                    self.close()
                    yield from send_reasoning(reasoning.flush())
                    if buffer and stream_prose:
                        self.authorize()
                        yield publish(''.join(buffer))
                        sent = True
                    if getattr(error, 'requires_progress', False):
                        if continue_draft is not None and visibility is not None:
                            carry = visibility.continuation_tail()
                            if carry is None or not any(piece.strip() for piece in buffer):
                                raise
                            if carry:
                                buffer.append(carry)
                            draft_prefix = joined_draft(continuing=True)
                            start = partial(continue_draft, draft_prefix)
                        elif not any(piece.strip() for piece in delivered[attempt_start:]):
                            raise
                    buffer.clear()
                    leading.clear()
                    size = chars = 0
                    reset()
                    if visibility is not None:
                        visibility = AnswerVisibility()
                        has_prose = bool(delivered)
                        if has_prose:
                            # The host builds continuations from the published
                            # prefix. Do not start the repair from scratch.
                            start = self.start
                    yield from self._retry()
                    continue
                now = self.clock()
                if isinstance(part, event_type) and not calculation:
                    if part.kind == 'reasoning':
                        if not suppress_reasoning:
                            ready = reasoning.append(part.text, now)
                            if ready or reasoning.flush_at is not None and now >= reasoning.flush_at:
                                yield from send_reasoning(reasoning.flush())
                        if now >= check_after:
                            self.authorize()
                            check_after = self.clock() + 1
                        if now >= heartbeat:
                            heartbeat = self.clock() + 1
                            yield None
                        continue
                    if part.kind != 'content':
                        raise RuntimeError('invalid_model_response')
                    part = part.text
                    if part:
                        yield from send_reasoning(reasoning.finish())
                if reasoning.flush_at is not None and now >= reasoning.flush_at:
                    yield from send_reasoning(reasoning.flush())
                if calculation:
                    self.authorize()
                if part is not None:
                    if not isinstance(part, str):
                        raise RuntimeError('invalid_model_response')
                    size += len(part.encode('utf-8'))
                    if response_limit is not None and size > response_limit:
                        raise RuntimeError('invalid_model_response')
                    # Charge the raw response, then filter before citations or
                    # any host state can observe a private draft.
                    text = render(part if visibility is None else visibility.feed(part))
                    if text:
                        if not buffer:
                            flush_after = self.clock() + batch_seconds
                        buffer.append(text)
                        chars += len(text)
                now = self.clock()
                ready = stream_prose and bool(buffer) and (not sent or now >= flush_after
                    or len(buffer) >= batch_parts or chars >= batch_chars)
                if not calculation and (ready or part is None or now >= check_after):
                    self.authorize()
                    check_after = self.clock() + 1
                if ready:
                    batch = ''.join(buffer)
                    buffer.clear()
                    chars = 0
                    sent = sent or bool(batch.strip())
                    heartbeat = self.clock() + 1
                    yield publish(batch)
                elif part is None or now >= heartbeat:
                    heartbeat = self.clock() + 1
                    yield None
            self.authorize()
            yield from send_reasoning(reasoning.finish())
            self.authorize()
            if continue_draft is not None:
                return feed(joined_draft() if draft_prefix else ''.join(buffer))
            return ''.join(buffer)
        finally:
            self.close()
