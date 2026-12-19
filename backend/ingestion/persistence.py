from django.db import transaction
from .models import ContentChunk
from operations.resource_pressure import require_resource_capacity


@transaction.atomic
def persist_chunks(chunks, *, parser_version='unknown', parse_artifact=None):
    chunks = list(chunks)
    if not chunks:
        return []
    version_ids = {chunk.version_id for chunk in chunks}
    if len(version_ids) != 1 or not isinstance(parser_version, str) or not parser_version.strip():
        raise ValueError('Chunks must belong to one parser generation')
    if parse_artifact is not None and (
            parse_artifact.task.version_id != chunks[0].version_id
            or parse_artifact.parser_version != parser_version):
        raise ValueError('Artifact does not match chunk source and parser')
    chunk_ids = [chunk.chunk_id for chunk in chunks]
    if len(set(chunk_ids)) != len(chunk_ids):
        raise ValueError('Chunk ids must be unique within a generation')
    rows = [ContentChunk(version_id=c.version_id, chunk_id=c.chunk_id, text=c.text,
        locator=dict(c.locator), parent_id=c.parent_id, parser_version=parser_version,
        content_kind=c.content_kind, source_spans=list(c.source_spans),
        section_path=list(c.section_path), table_data=c.table_data or {},
        context_header=c.context_header,
        parse_artifact=parse_artifact,
        ordinal=index) for index, c in enumerate(chunks)]
    existing = {
        row.chunk_id: row for row in ContentChunk.objects.filter(
            version_id=chunks[0].version_id, parser_version=parser_version,
            parse_artifact=parse_artifact,
            chunk_id__in=chunk_ids)
    }
    for row in rows:
        old = existing.get(row.chunk_id)
        if old and (old.text != row.text or old.locator != row.locator
                    or old.parent_id != row.parent_id
                    or old.content_kind != row.content_kind
                    or old.source_spans != row.source_spans
                    or old.section_path != row.section_path
                    or old.table_data != row.table_data
                    or old.context_header != row.context_header
                    or old.parse_artifact_id != row.parse_artifact_id):
            raise ValueError('Chunk id conflicts with existing content')
    pending = [row for row in rows if row.chunk_id not in existing]
    # Database storage can be remote: only the existing host-bound telemetry
    # gate may describe that volume. Local disk_usage would be misleading.
    require_resource_capacity('publish')
    for offset in range(0, len(pending), 100):
        ContentChunk.objects.bulk_create(pending[offset:offset + 100])
        require_resource_capacity('publish')
    return list(ContentChunk.objects.filter(
        version_id=chunks[0].version_id, parser_version=parser_version,
        parse_artifact=parse_artifact).order_by('ordinal', 'pk'))
