"""Incrementally remove explicit private blocks from a provider's prose channel."""
from __future__ import annotations

from collections.abc import Iterator

_OPEN = {
    '[[草稿]]': '[[答复]]',
    '<think>': '</think>',
    '<analysis>': '</analysis>',
    '<reasoning>': '</reasoning>',
}
_MARKERS = (*_OPEN, *_OPEN.values(), '[[/草稿]]', '[[/答复]]')
_LONGEST = max(map(len, _MARKERS))
_PREFIXES = {marker[:i] for marker in _MARKERS for i in range(1, len(marker))}


class _Markdown:
    """Recognize inline backticks and backtick or tilde fences across chunks."""

    def __init__(self) -> None:
        self.code: tuple[str, int, bool] | None = None
        self.width = 0
        self._line_start = True
        self._escaped = False
        self._delimiter = ''
        self._fence_end = False

    def _end_delimiter(self) -> None:
        # Delimiter runs can straddle frames. Count them without holding the
        # code itself. A fence closes only at the start of a line.
        if self.code is not None:
            char, width, fenced = self.code
            if self._delimiter == char and fenced:
                self._fence_end = self._line_start and self.width >= width
            elif self._delimiter == char and self.width == width:
                self.code = None
        elif self._line_start and self.width >= 3:
            self.code = self._delimiter, self.width, True
        elif self._delimiter == '`':
            self.code = self._delimiter, self.width, False
        self.width = 0
        self._line_start = False

    def advance(self, char: str) -> bool:
        """Return whether the character may introduce a control marker."""
        if self.width and char != self._delimiter:
            self._end_delimiter()
        if self._fence_end and char not in ' \t':
            # A fence with trailing non-whitespace is still code.
            if char in '\r\n':
                self.code = None
            self._fence_end = False
        if not self._escaped and char in '`~':
            self._delimiter = char
            self.width += 1
            return False
        self._line_start = char in '\r\n' or self._line_start and char in ' \t'
        literal = self._escaped or self.code is not None
        self._escaped = not literal and char == '\\'
        return not literal


def iter_prose_spans(text: str) -> Iterator[tuple[bool, str]]:
    """Yield (is_code, original_text). Only closed code spans skip prose checks."""
    if '`' not in text and '~~~' not in text:
        if text:
            yield False, text
        return
    markdown = _Markdown()
    start = cursor = 0
    for pos in range(len(text) + 1):
        # A synthetic newline resolves a delimiter run at the end of the text.
        width = markdown.width
        inside = markdown.code is not None
        markdown.advance(text[pos] if pos < len(text) else '\n')
        if not inside and markdown.code is not None:
            start = pos - width
        elif inside and markdown.code is None:
            if cursor < start:
                yield False, text[cursor:start]
            yield True, text[start:pos]
            cursor = pos
    if cursor < len(text):
        yield False, text[cursor:]


class AnswerVisibility:
    """Filter one provider attempt without retaining the contents of drafts.

    Match nesting in order so a mismatched closing marker cannot release a
    different private block. Within code, only a potential private example
    waits for its closing Markdown delimiter. Ordinary prose streams immediately.
    """

    def __init__(self) -> None:
        self._pending = ''
        self._before_close = ''
        self._closing: list[str] = []
        self.unmatched = False
        self.saw_marker = False
        self._delimited = False
        self._markdown = _Markdown()
        self._example: list[str] | None = None

    @property
    def incomplete(self) -> bool:
        return bool(self._closing)

    def continuation_tail(self) -> str | None:
        """Only a lone citation opener is safe to carry at a provider cutoff."""
        if (self.incomplete or self.unmatched or self._before_close or self._example is not None
                or self._pending not in ('', '[')):
            return None
        return self._pending

    def feed(self, part: str) -> str:
        if not part:
            return ''
        text = self._pending + part
        self._pending = ''
        output: list[str] = [self._before_close] if self._before_close else []
        self._before_close = ''
        start = pos = 0
        while pos < len(text):
            char = text[pos]
            prose = self._markdown.advance(char)
            code = self._markdown.code is not None
            if self._example is not None:
                if code:
                    pos += 1
                    continue
                output.extend(self._example)
                self._example = None
            if char in '[<' and (prose or (code and not self._closing)):
                head = text[pos:pos + _LONGEST].lower()
                if head in _PREFIXES:
                    self._pending = text[pos:]
                    break
                marker = next((tag for tag in _MARKERS if head.startswith(tag)), None)
                if marker is not None:
                    if code:
                        if marker in _OPEN:
                            output.append(text[start:pos])
                            start = pos
                            self._example = []
                        pos += len(marker)
                        continue
                    if not self._closing:
                        output.append(text[start:pos])
                    self.saw_marker = True
                    if marker in _OPEN:
                        self._closing.append(_OPEN[marker])
                    elif self._closing and marker == self._closing[-1]:
                        self._closing.pop()
                        if not self._closing:
                            self._delimited = True
                    elif marker.startswith('</'):
                        self.unmatched = True
                        # A provider can omit the opening tag of its preamble.
                        # Discard ambiguous prose still held in this frame. Never
                        # pop a different block or undo an explicit public boundary.
                        if not self._closing and not self._delimited:
                            output.clear()
                            self._delimited = True
                    elif marker == '[[答复]]' and not self._closing:
                        self._delimited = True
                    pos += len(marker)
                    start = pos
                    continue
            pos += 1
        if self._example is not None:
            self._example.append(text[start:pos])
        elif not self._closing:
            output.append(text[start:pos])
        if ((self._pending == '<' or self._pending.startswith('</')) and not self._delimited
                and not self._closing and self._example is None):
            # The first orphan closer may span several events. Keep its
            # unresolved same-frame prefix away from the citation parser.
            self._before_close = ''.join(output)
            return ''
        return ''.join(output)

    def finish(self) -> str:
        """At a clean EOF a lone bracket or comparison sign can be literal."""
        pending, self._pending = self._pending, ''
        before, self._before_close = self._before_close, ''
        if self._example is not None:
            self._markdown.advance('\n')
            example, self._example = self._example, None
            return ''.join(example) if self._markdown.code is None else ''
        # A partial control word is not a literal trailing bracket. Never turn
        # an unfinished marker into either a citation or a successful answer.
        if len(pending) >= 4 and self._markdown.code is None:
            self.saw_marker = True
            return before
        return '' if self._closing else before + pending


def strip_private_blocks(text: str) -> str:
    """Use the same visibility boundary for a complete, unstructured answer."""
    parser = AnswerVisibility()
    visible = parser.feed(text) + parser.finish()
    return visible if visible.strip() else ''
