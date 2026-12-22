"""Short-lived, signed progress for one unfinished graph extraction.

Only normalized, accepted facts and source offsets go into PostgreSQL. No raw
model reply, prompt or document text. A missing or invalid receipt is a miss.
"""
import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta

from django.core import signing
from django.db import transaction
from django.utils import timezone

from documents.models import Document, DocumentVersion
from . import window
from .models import GraphBatchReceipt, GraphExtraction

_SALT = 'knowledge_graph.accepted-batch.v1'
_LIFETIME = timedelta(days=3)


@dataclass(frozen=True, slots=True)
class BatchResult:
    """Only an uncovered source, not a rejected suggestion, prevents reuse."""
    facts: tuple[list[dict], list[dict], int]
    missing: frozenset[str] = frozenset()


def source_stamp(chunk):
    values = [chunk.pk, chunk.text, *(
        getattr(chunk, name, None) for name in ('chunk_id', 'ordinal', 'parent_id', 'parse_artifact_id',
        'parser_version', 'locator', 'section_path', 'source_spans', 'content_kind', 'table_data', 'context_header'))]
    data = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(data.encode()).hexdigest()


def batch_stamp(record, number, batch, stamps, *, system, prompt, max_tokens, binding_revision=None):
    values = [record.pk, record.version_id, record.version.sha256, record.parse_artifact_id, record.model_profile_id,
              record.model_name, record.prompt_version, binding_revision, number, system, prompt, max_tokens,
              [(key, stamps[chunk.pk]) for key, chunk in batch]]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def identical_input(batch):
    """Strictly within one pass. Match full content and context, never just a truncated prompt."""
    rows = [[key, chunk.text, *(getattr(chunk, name, None) for name in
             ('parent_id', 'section_path', 'content_kind', 'table_data', 'context_header', 'parser_version'))]
            for key, chunk in batch]
    return hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode()).digest()


def relocate(result, source, target):
    # Both batches have exactly the same ordered content. Only copy the normalized
    # facts. The new batch owns the evidence coordinates and incurs no additional tokens.
    mapping = {before.pk: after for (_, before), (_, after) in zip(source, target, strict=True)}
    if result.missing:
        raise ValueError('Cannot reuse incomplete graph evidence')
    entities, relations, dropped = result.facts
    def current(entry):
        return {**entry, 'chunk': mapping[entry['chunk'].pk]}
    return BatchResult(([current(entry) for entry in entities], [current(entry) for entry in relations], dropped))


def restore_batches(record, pending, *, previous_stamp=None, renew_access=None):
    saved = {}
    renew = []
    now = timezone.now()
    rows = GraphBatchReceipt.objects.filter(extraction=record, updated_at__gte=now - _LIFETIME)
    for row in rows.iterator():
        number = row.number
        if number not in pending:
            continue
        batch, stamp = pending[number]
        try:
            data = signing.loads(row.payload, salt=_SALT, max_age=_LIFETIME, fallback_keys=[])
            if data['stamp'] != stamp and (
                    previous_stamp is None or data['stamp'] != previous_stamp(number, batch)):
                continue
            chunks = dict(batch)
            entities = [{**item, 'chunk': chunks[item['chunk']]} for item in data['entities']]
            relations = [{**item, 'chunk': chunks[item['chunk']]} for item in data['relations']]
            saved[number] = (BatchResult((entities, relations, data['dropped'])), data['usage'])
        except (signing.BadSignature, ValueError, KeyError, TypeError, IndexError):
            continue
        if renew_access is not None and row.updated_at <= now - timedelta(days=1):
            # Only renew data authenticated against this pass's exact inputs.
            # Abandoned, expired and mismatched receipts still expire after 3 days.
            row.payload = signing.dumps(data, salt=_SALT)
            row.updated_at = now
            renew.append(row)
    for offset in range(0, len(renew), 100):
        window.require_open()
        with transaction.atomic():
            renew_access.check(lock=True)
            if not lock_source(record) or not _lock_claim(record):
                raise window.Deferred('graph_stopped')
            GraphBatchReceipt.objects.filter(extraction=record).bulk_update(
                renew[offset:offset + 100], ['payload', 'updated_at'])
    return saved


def save_batch(record, number, batch, stamp, result, usage, *, access=None):
    if result.missing:
        raise ValueError('Cannot save incomplete graph evidence')
    refs = {chunk.pk: key for key, chunk in batch}
    entities, relations, dropped = result.facts
    payload = signing.dumps({
        'stamp': stamp,
        'entities': [{**entry, 'chunk': refs[entry['chunk'].pk]} for entry in entities],
        'relations': [{**entry, 'chunk': refs[entry['chunk'].pk]} for entry in relations],
        'dropped': dropped, 'usage': usage,
    }, salt=_SALT)
    with transaction.atomic():
        # Prevent a late result from recreating derived data after retirement.
        if access is not None:
            access.check(lock=True)
        if not lock_source(record):
            return False
        if not _lock_claim(record):
            return False
        GraphBatchReceipt.objects.bulk_create(
            [GraphBatchReceipt(extraction=record, number=number, payload=payload)],
            update_conflicts=True, update_fields=['payload', 'updated_at'], unique_fields=['extraction', 'number'])
        return True


def _lock_claim(record):
    return GraphExtraction.objects.select_for_update().filter(
        pk=record.pk, started_at=record.started_at, status=GraphExtraction.Status.RUNNING).exists()


def lock_document(document_id):
    return Document.objects.select_for_update().filter(
        pk=document_id, globally_blocked=False, workspace_deleted_at__isnull=True).only('pk').first() is not None


def lock_source(record):
    if not lock_document(record.version.document_id):
        return False
    # Keep the selected PK. exists() replaces it with a constant and Django
    # can lose FOR UPDATE OF the document table on the nullable deletion join.
    return DocumentVersion.objects.select_for_update(of=('self',)).filter(
        pk=record.version_id, document_id=record.version.document_id, status='searchable', sha256=record.version.sha256,
        deletion_request__isnull=True).only('pk').first() is not None


def discard_expired():
    GraphBatchReceipt.objects.filter(updated_at__lt=timezone.now() - _LIFETIME).delete()
