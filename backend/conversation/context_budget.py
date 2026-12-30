"""Deterministic context budgeting, parent-context deduplication and batch packing.

Pure functions only: no database, model or network I/O. Every transformation
preserves verbatim citable source text and deterministic ordering so replay,
authorization fingerprints and resume digests remain stable across reconnects.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
import math
from typing import TypeVar

DEFAULT_EVIDENCE_CONTEXT_MAX_CHARS = 48000
DEFAULT_INVENTORY_MAX_BATCH_CHARS = 12000
DEFAULT_CONTINUATION_MIN_TAIL_CHARS = 1024

_T = TypeVar('_T')
_CONTEXT_REF_TEMPLATE = '同[{index}]父级上下文'
_MIN_PARENT_CONTEXT_CHARS = 240


def estimate_tokens(text: str) -> int:
    """Conservative, deterministic token estimate for mixed CJK/ASCII text."""
    if not isinstance(text, str) or not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii_chars = len(text) - ascii_chars
    # CJK characters typically map to ~0.65-1.0 tokens; ASCII averages ~4 chars/token.
    return max(1, math.ceil(non_ascii_chars * 0.75 + ascii_chars / 4.0))


def compact_evidence_contexts(
    chunks: Sequence[object],
    *,
    max_total_chars: int | None = DEFAULT_EVIDENCE_CONTEXT_MAX_CHARS,
) -> list[str]:
    """Deduplicate identical sibling parent_text blocks and fit total context budget.

    Invariants:
    - Returns one context string per chunk, aligned 1:1 with ``chunks``.
    - Never alters or truncates ``chunk.text`` (verbatim citation grounding).
    - When every chunk comes from a distinct version and total size fits within
      ``max_total_chars``, outputs are byte-identical to raw ``parent_text`` so
      strict single-document ``evidence_reuse`` prompts remain untouched.
    """
    if max_total_chars is not None and (type(max_total_chars) is not int or max_total_chars < 1):
        raise ValueError('max_total_chars must be a positive integer or None')
    seen_parents: dict[tuple[object, str], int] = {}
    contexts: list[str] = []
    for index, chunk in enumerate(chunks, 1):
        parent_text = getattr(chunk, 'parent_text', '') or ''
        if not isinstance(parent_text, str):
            parent_text = ''
        version_id = getattr(chunk, 'version_id', None)
        if parent_text and version_id is not None:
            key = (version_id, parent_text)
            first = seen_parents.get(key)
            if first is not None:
                contexts.append(_CONTEXT_REF_TEMPLATE.format(index=first))
                continue
            seen_parents[key] = index
        contexts.append(parent_text)

    if max_total_chars is None or not contexts:
        return contexts

    text_chars = sum(len(getattr(chunk, 'text', '') or '') for chunk in chunks)
    total_chars = text_chars + sum(len(ctx) for ctx in contexts)
    if total_chars <= max_total_chars:
        return contexts

    # Trim only non-citable parent context starting from the lowest-ranked chunks.
    excess = total_chars - max_total_chars
    for index in range(len(contexts) - 1, -1, -1):
        if excess <= 0:
            break
        ctx = contexts[index]
        if not ctx or ctx.startswith('同[') and ctx.endswith(']父级上下文'):
            continue
        if len(ctx) <= _MIN_PARENT_CONTEXT_CHARS:
            if excess >= len(ctx):
                excess -= len(ctx)
                contexts[index] = ''
            continue
        reducible = len(ctx) - _MIN_PARENT_CONTEXT_CHARS
        if reducible >= excess:
            keep = len(ctx) - excess
            contexts[index] = ctx[:keep]
            excess = 0
        else:
            contexts[index] = ctx[:_MIN_PARENT_CONTEXT_CHARS]
            excess -= reducible
    if excess > 0:
        for index in range(len(contexts) - 1, -1, -1):
            if excess <= 0:
                break
            ctx = contexts[index]
            if not ctx or ctx.startswith('同[') and ctx.endswith(']父级上下文'):
                continue
            excess -= len(ctx)
            contexts[index] = ''
    return contexts


def pack_context_batches(
    items: Sequence[_T],
    *,
    max_items: int,
    max_budget_chars: int | None,
    overhead_chars: int = 0,
    measure: Callable[[_T], int] = len,
) -> list[list[_T]]:
    """Deterministically pack ordered items under dual count + char budget bounds.

    Always places at least one item in a batch so an oversized single item still
    makes forward progress without splitting or reordering items.
    """
    if type(max_items) is not int or max_items < 1:
        raise ValueError('max_items must be a positive integer')
    if max_budget_chars is not None and (type(max_budget_chars) is not int or max_budget_chars < 1):
        raise ValueError('max_budget_chars must be a positive integer or None')
    if not items:
        return []
    net_budget = None
    if max_budget_chars is not None:
        net_budget = max(1, max_budget_chars - max(0, overhead_chars))
    batches: list[list[_T]] = []
    current: list[_T] = []
    current_chars = 0
    for item in items:
        item_chars = max(0, int(measure(item)))
        exceeds_count = len(current) >= max_items
        exceeds_budget = net_budget is not None and bool(current) and (current_chars + item_chars > net_budget)
        if exceeds_count or exceeds_budget:
            batches.append(current)
            current = []
            current_chars = 0
        current.append(item)
        current_chars += item_chars
    if current:
        batches.append(current)
    return batches


def split_failed_keys(keys: Sequence[str]) -> list[list[str]]:
    """Split a failed batch in half so adaptive retries shrink prompt pressure."""
    items = list(keys)
    if len(items) <= 1:
        return [items] if items else []
    mid = len(items) // 2
    return [items[:mid], items[mid:]]


def continuation_budget_chars(
    rendered_prompt: str,
    default_tail_chars: int,
    *,
    max_prompt_chars: int = DEFAULT_EVIDENCE_CONTEXT_MAX_CHARS,
    min_tail_chars: int = DEFAULT_CONTINUATION_MIN_TAIL_CHARS,
) -> int:
    """Compute a safe continuation tail budget without overflowing model context."""
    if type(default_tail_chars) is not int or default_tail_chars < 1:
        raise ValueError('default_tail_chars must be a positive integer')
    if type(max_prompt_chars) is not int or max_prompt_chars < 1:
        return default_tail_chars
    prompt_len = len(rendered_prompt) if isinstance(rendered_prompt, str) else 0
    headroom = max_prompt_chars - prompt_len
    if headroom >= default_tail_chars:
        return default_tail_chars
    floor = min(default_tail_chars, max(1, min_tail_chars))
    return max(floor, headroom)
