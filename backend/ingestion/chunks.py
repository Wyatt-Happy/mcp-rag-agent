"""Deterministic, source-backed chunking primitives.

The chunk text in :class:`EvidenceChunk` is always source text. Structural
context (headings/table headers) is kept in separate fields so retrieval may
prepend it without changing evidence offsets. Parent/child splitting is a
small local adapter inspired by WeKnora's two-level splitter; it deliberately
does not introduce another storage identity.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace


_TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEPARATOR = re.compile(
    r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$"
)


@dataclass(frozen=True)
class EvidenceChunk:
    """One immutable source-backed evidence block."""

    chunk_id: str
    version_id: int
    text: str
    locator: dict
    parent_id: str | None = None
    content_kind: str = "paragraph"
    source_spans: tuple | list = ()
    section_path: tuple | list = ()
    table_data: dict | None = None
    context_header: str = ""
    table_id: str | None = None

    def __post_init__(self):
        if (
            not isinstance(self.chunk_id, str)
            or not self.chunk_id
            or type(self.version_id) is not int
            or self.version_id < 1
            or not isinstance(self.text, str)
            or not self.text.strip()
            or not isinstance(self.locator, dict)
            or not self.locator
            or not isinstance(self.content_kind, str)
            or not self.content_kind
            or not isinstance(self.source_spans, (tuple, list))
            or not isinstance(self.section_path, (tuple, list))
            or self.table_data is not None and not isinstance(self.table_data, dict)
            or not isinstance(self.context_header, str)
            or self.table_id is not None and not isinstance(self.table_id, str)
        ):
            raise ValueError("Chunk requires id, version, text and locator")
        if not any(key in self.locator for key in ("page", "section", "cell", "table")):
            raise ValueError("Locator must identify page, section or cell")
        if self.parent_id == self.chunk_id:
            raise ValueError("Chunk cannot parent itself")

    @property
    def embedding_content(self):
        """Return the retrieval input while preserving source ``text``."""

        body = self.text.strip()
        header = self.context_header.strip()
        return f"{header}\n\n{body}" if header else body

    @property
    def embedding_text(self):
        """Compatibility alias used by embedding adapters."""

        return self.embedding_content


@dataclass(frozen=True)
class ParentChildChunks:
    """Two-level chunk output: larger source parents and retrieval children."""

    parents: tuple[EvidenceChunk, ...]
    children: tuple[EvidenceChunk, ...]


# The upstream implementation calls this result ParentChildResult.
ParentChildResult = ParentChildChunks


def _is_table_row(line):
    return bool(_TABLE_ROW.match(line.rstrip("\r\n")))


def _is_table_separator(line):
    return bool(_TABLE_SEPARATOR.match(line.rstrip("\r\n")))


def _table_units(text):
    """Return ``(unit, is_table)`` pairs, keeping Markdown table blocks intact."""

    lines = text.splitlines(keepends=True)
    units = []
    buffer = []
    index = 0
    while index < len(lines):
        if (
            index + 1 < len(lines)
            and _is_table_row(lines[index])
            and _is_table_separator(lines[index + 1])
        ):
            if buffer:
                units.extend((part, False) for part in "".join(buffer).split("\n\n") if part.strip())
                buffer = []
            table = [lines[index], lines[index + 1]]
            index += 2
            while index < len(lines) and _is_table_row(lines[index]):
                table.append(lines[index])
                index += 1
            units.append(("".join(table), True))
            continue
        buffer.append(lines[index])
        index += 1
    if buffer:
        units.extend((part, False) for part in "".join(buffer).split("\n\n") if part.strip())
    return [(unit.strip(), table) for unit, table in units if unit.strip()]


def _token_windows(text, max_chars, tokenizer, overlap):
    """Split a non-table unit without treating opaque token IDs as source text."""

    if tokenizer is None:
        step = max_chars - overlap
        return [text[index:index + max_chars] for index in range(0, len(text), step)]
    if not callable(tokenizer):
        raise ValueError("Tokenizer must be callable")
    if callable(getattr(tokenizer, 'source_windows', None)):
        return tokenizer.source_windows(text, max_chars, overlap)
    measured = tokenizer(text)
    if isinstance(measured, str):
        measured = measured.split()
    try:
        tokens = list(measured)
    except TypeError as error:
        raise ValueError("Tokenizer must return a sequence") from error
    if not tokens:
        return []
    # String tokens are only boundaries; never join them back together.  A
    # tokenizer may normalize whitespace or split a source token into a form
    # that cannot be decoded at this boundary.  When token strings can be
    # located in order, slice the original text so punctuation, spacing and
    # Unicode source evidence remain byte-for-byte represented in each chunk.
    if all(isinstance(token, str) for token in tokens):
        if len(tokens) <= max_chars:
            return [text]
        spans = []
        cursor = 0
        for token in tokens:
            if not token:
                continue
            position = text.find(token, cursor)
            if position < 0:
                spans = []
                break
            spans.append((position, position + len(token)))
            cursor = position + len(token)
        if spans and len(spans) == len(tokens):
            step = max_chars - overlap
            windows = []
            for index in range(0, len(spans), step):
                end_index = min(index + max_chars, len(spans))
                start, _ = spans[index]
                _, end = spans[end_index - 1]
                windows.append(text[start:end])
            return windows
        # A tokenizer with normalized/subword tokens has no safe decode here;
        # fall through to source-character windows below rather than emitting
        # fabricated text.
        return _source_windows_by_measure(text, max_chars, tokenizer, overlap)

    # Integer/token-ID output has no decoder at this boundary.  Retain source
    # text and use measured character windows; this is a conservative adapter
    # until T02 freezes a tokenizer with an explicit offset/decode contract.
    return _source_windows_by_measure(text, max_chars, tokenizer, overlap)


def _source_windows_by_measure(text, max_tokens, tokenizer, overlap):
    """Slice source text while respecting a tokenizer's measured token budget."""

    def count(value):
        measured = tokenizer(value)
        if isinstance(measured, str):
            measured = measured.split()
        try:
            return len(list(measured))
        except TypeError as error:
            raise ValueError("Tokenizer must return a sequence") from error

    windows = []
    start = 0
    text_length = len(text)
    while start < text_length:
        # Find the largest source prefix that fits the budget.  Token counts
        # are monotonic for supported tokenizers; the final one-character
        # fallback guarantees progress for unusual adapters.
        low, high = start + 1, text_length
        best = start
        while low <= high:
            middle = (low + high) // 2
            if count(text[start:middle]) <= max_tokens:
                best = middle
                low = middle + 1
            else:
                high = middle - 1
        if best == start:
            best = min(start + 1, text_length)
        windows.append(text[start:best])
        if best >= text_length:
            break
        next_start = best
        if overlap:
            # Preserve a source suffix containing at most ``overlap`` tokens.
            # A bounded backward scan avoids decoding opaque token IDs.
            for candidate in range(best - 1, start, -1):
                if count(text[candidate:best]) > overlap:
                    next_start = min(best, candidate + 1)
                    break
            else:
                next_start = start
        if next_start <= start:
            next_start = best
        start = next_start
    return windows


def _table_windows(table, max_chars, tokenizer=None):
    """Split a long table by row groups while repeating its header rows."""

    lines = table.splitlines(keepends=True)
    measure = (lambda value: len(tokenizer(value))) if tokenizer is not None else len
    if len(lines) < 2:
        return [table]
    header = "".join(lines[:2])
    rows = lines[2:]
    if measure(table) <= max_chars or not rows:
        return [table]
    windows = []
    current = header
    for row in rows:
        if current != header and measure(current + row) > max_chars:
            windows.append(current.rstrip())
            current = header
        # A header plus one unusually large row is indivisible: preserving the
        # table schema is safer than cutting a numeric row in half.
        if current == header and measure(current + row) > max_chars:
            windows.append((header + row).rstrip())
            current = header
        else:
            current += row
    if current != header:
        windows.append(current.rstrip())
    return windows or [table]


def _row_group_windows(table, max_chars, tokenizer=None):
    """Split parser-provided row text without cutting a row in half."""
    lines = table.splitlines(keepends=True)
    measure = (lambda value: len(tokenizer(value))) if tokenizer is not None else len
    if len(lines) < 2 or measure(table) <= max_chars:
        return [table]
    header = lines[0]
    windows = []
    current = header
    for row in lines[1:]:
        if current != header and measure(current + row) > max_chars:
            windows.append(current.rstrip())
            current = header
        if current == header and measure(current + row) > max_chars:
            windows.append((header + row).rstrip())
            current = header
        else:
            current += row
    if current != header:
        windows.append(current.rstrip())
    return windows or [table]


def make_chunks(
    version_id,
    text,
    locator,
    max_chars=2000,
    *,
    tokenizer=None,
    overlap=0,
    parent_id=None,
    content_kind="paragraph",
    source_spans=(),
    section_path=(),
    table_data=None,
    context_header="",
    table_id=None,
    id_prefix=None,
):
    """Split source text into source-backed chunks.

    ``max_chars`` is the historical argument. With a tokenizer it specifies
    a token budget; pinned offset-aware tokenizers preserve source spans.
    Markdown tables split only between complete rows with repeated headers.
    """

    if type(version_id) is not int or version_id < 1:
        raise ValueError("Invalid chunk input")
    return _make_source_chunks(
        version_id, text, locator, max_chars, tokenizer=tokenizer, overlap=overlap,
        parent_id=parent_id, content_kind=content_kind, source_spans=source_spans,
        section_path=section_path, table_data=table_data, context_header=context_header,
        table_id=table_id, id_prefix=id_prefix)


def _make_source_chunks(source, text, locator, max_chars=2000, *, tokenizer=None,
                        overlap=0, parent_id=None, content_kind="paragraph",
                        source_spans=(), section_path=(), table_data=None,
                        context_header="", table_id=None, id_prefix=None):
    from .source_fragments import make_source_chunk, source_prefix
    base = id_prefix or source_prefix(source)
    source_prefix(source)

    if (
        not isinstance(text, str)
        or not text.strip()
        or type(max_chars) is not int
        or max_chars < 1
        or type(overlap) is not int
        or not 0 <= overlap < max_chars
        or not isinstance(locator, dict)
        or not locator
    ):
        raise ValueError("Invalid chunk input")
    if tokenizer is not None and not callable(tokenizer):
        raise ValueError("Tokenizer must be callable")
    units = []
    source_units = _table_units(text)
    batch = getattr(type(tokenizer), "batch_text_units", None)
    prepared = (batch(tokenizer, source_units, max_chars) if callable(batch) and content_kind == "paragraph"
                else ((unit, is_table, False) for unit, is_table in source_units))
    for unit, is_table, fits in prepared:
        if fits:
            windows = [unit]
        elif is_table:
            windows = _table_windows(unit, max_chars, tokenizer)
        elif content_kind.startswith("table"):
            windows = _row_group_windows(unit, max_chars, tokenizer)
        else:
            windows = _token_windows(unit, max_chars, tokenizer, overlap)
        for window in windows:
            if window.strip():
                units.append((window.strip(), is_table))
    # Preserve the historical paragraph merge behavior: nearby prose shares a
    # chunk when it fits, while tables remain hard boundaries.  Token-aware
    # callers already receive explicit windows and are not reassembled from
    # reconstructed token strings.
    if tokenizer is None:
        merged = []
        current = ""
        for unit, is_table in units:
            if is_table:
                if current:
                    merged.append((current, False))
                    current = ""
                merged.append((unit, True))
                continue
            candidate = f"{current}\n\n{unit}".strip() if current else unit
            if current and len(candidate) > max_chars:
                merged.append((current, False))
                current = unit
            else:
                current = candidate
        if current:
            merged.append((current, False))
        units = merged
    chunks = []
    for index, (unit, is_table) in enumerate(units, 1):
        current_kind = "table_row_group" if is_table else content_kind
        current_table_data = table_data
        current_table_id = table_id
        if is_table and current_table_data is None:
            lines = unit.splitlines()
            current_table_data = {
                "header": lines[0] if lines else "",
                "separator": lines[1] if len(lines) > 1 else "",
                "rows": lines[2:] if len(lines) > 2 else [],
            }
            current_table_id = current_table_id or f"{base}:table"
        chunks.append(
            make_source_chunk(
                f"{base}:{index}",
                source,
                unit,
                dict(locator),
                parent_id,
                current_kind,
                tuple(source_spans) if isinstance(source_spans, tuple) else list(source_spans),
                tuple(section_path) if isinstance(section_path, tuple) else list(section_path),
                current_table_data,
                context_header,
                current_table_id,
            )
        )
    return chunks


def make_parent_child_chunks(
    version_id,
    text,
    locator,
    parent_max_chars=4000,
    child_max_chars=1000,
    *,
    parent_overlap=0,
    child_overlap=0,
    tokenizer=None,
    source_spans=(),
    section_path=(),
    table_data=None,
    context_header="",
    table_id=None,
    id_prefix=None,
):
    """Build larger source parents and smaller retrieval children."""

    if type(parent_max_chars) is not int or parent_max_chars < 1:
        raise ValueError("Invalid parent chunk size")
    if type(child_max_chars) is not int or child_max_chars < 1:
        raise ValueError("Invalid child chunk size")
    parents = make_chunks(
        version_id,
        text,
        locator,
        parent_max_chars,
        tokenizer=tokenizer,
        overlap=parent_overlap,
        content_kind="parent",
        source_spans=source_spans,
        section_path=section_path,
        table_data=table_data,
        context_header=context_header,
        table_id=table_id,
        id_prefix=f"{id_prefix or version_id}:parent",
    )
    parents = [replace(parent, content_kind='parent') for parent in parents]
    children = []
    for parent_index, parent in enumerate(parents, 1):
        child_kind = "table_row_group" if parent.table_data is not None else "child"
        children.extend(
            make_chunks(
                version_id,
                parent.text,
                parent.locator,
                child_max_chars,
                tokenizer=tokenizer,
                overlap=child_overlap,
                parent_id=parent.chunk_id,
                content_kind=child_kind,
                source_spans=parent.source_spans,
                section_path=parent.section_path,
                table_data=parent.table_data,
                context_header=parent.context_header,
                table_id=parent.table_id,
                id_prefix=f"{id_prefix or version_id}:child:{parent_index}",
            )
        )
    return ParentChildChunks(tuple(parents), tuple(children))


# Short alias useful for callers describing the operation.
split_parent_child = make_parent_child_chunks
