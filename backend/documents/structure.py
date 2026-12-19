"""Bounded navigation over recorded parse structure, never generated headings."""
from django.db.models import Exists, Min, OuterRef
from django.db.models.fields.json import KeyTextTransform
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from .read_binding import bind_read_view

from ingestion.models import ContentChunk
from .content import _content_artifacts
from .views import _content_versions


def _recorded_path(chunk):
    path = chunk.section_path
    if (not isinstance(path, list) or len(path) > 32 or any(
            not isinstance(label, str) or not label.strip() or len(label) > 512 for label in path)):
        raise ValueError('Recorded structure exceeds navigation limits')
    return path


def _chunk_label(chunk):
    # Navigation never loads the source body, table cells or model projections.
    for key, prefix in (('page', '页 '), ('sheet', '工作表 '), ('clause', '条款 '),
                        ('section', ''), ('paragraph', '段落 '), ('table', '表格 ')):
        value = chunk.locator.get(key) if isinstance(chunk.locator, dict) else None
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value):
            return (prefix + str(value))[:512]
    return f"{'父块' if chunk.content_kind == 'parent' else '证据块'} {chunk.ordinal + 1}"


def _structure_page(scope, path, parent, sections_offset, chunks_offset, limit):
    section_rows = []
    sections_has_next = depth_limit_reached = False
    if parent is not None:
        chunks = scope.filter(parent_id=parent.chunk_id, parser_version=parent.parser_version).exclude(pk=parent.pk)
    else:
        branch = scope.filter(**{f'section_path__{index}': label for index, label in enumerate(path)})
        deeper = branch.filter(**{f'section_path__{len(path)}__isnull': False})
        if len(path) == 32:
            depth_limit_reached = deeper.exists()
        else:
            # Group only one recorded path segment in the database. No complete
            # document tree or unbounded list of chunks is materialized in Python.
            sections = deeper.annotate(section_title=KeyTextTransform(str(len(path)), 'section_path')).values(
                'section_title').annotate(anchor_chunk_id=Min('pk'), first_ordinal=Min('ordinal')).order_by(
                'first_ordinal', 'anchor_chunk_id')
            page = list(sections[sections_offset:sections_offset + limit + 1])
            anchors = {item.pk: _recorded_path(item) for item in scope.filter(
                pk__in=[item['anchor_chunk_id'] for item in page])}
            if any(not isinstance(item['section_title'], str) or not item['section_title'].strip()
                   or len(item['section_title']) > 512
                   or anchors.get(item['anchor_chunk_id'], [])[:len(path) + 1] != path + [item['section_title']]
                   for item in page):
                raise ValueError('Invalid recorded section')
            section_rows = [{'title': item['section_title'], 'anchor_chunk_id': item['anchor_chunk_id'],
                             'depth': len(path) + 1} for item in page[:limit]]
            sections_has_next = len(page) > limit
        parents = scope.filter(chunk_id=OuterRef('parent_id'), parser_version=OuterRef('parser_version'),
                               content_kind='parent').exclude(pk=OuterRef('pk'))
        chunks = scope.filter(section_path=path).annotate(visible_parent=Exists(parents)).filter(visible_parent=False)
    children = scope.filter(parent_id=OuterRef('chunk_id'), parser_version=OuterRef('parser_version')).exclude(pk=OuterRef('pk'))
    page = list(chunks.annotate(has_children=Exists(children)).order_by('ordinal', 'pk')[chunks_offset:chunks_offset + limit + 1])
    chunk_rows = [{'chunk_id': item.evidence_reference, 'label': _chunk_label(item),
                   'content_kind': item.content_kind,
                   'has_children': item.content_kind == 'parent' and item.has_children} for item in page[:limit]]
    return {'sections': section_rows, 'chunks': chunk_rows, 'sections_has_next': sections_has_next,
            'chunks_has_next': len(page) > limit, 'depth_limit_reached': depth_limit_reached}


def _artifact_identity(artifact):
    return {'id': artifact.pk, 'generation': artifact.task.generation,
            'parser_version': artifact.parser_version, 'quality_status': artifact.quality_status,
            'task_status': artifact.task.status}


def _navigation_scope(user, version, artifact):
    _, workflow = _content_artifacts(user, version)
    scope = ContentChunk.objects.filter(version=version, parse_artifact=artifact).only(
        'pk', 'version_id', 'parse_artifact_id', 'chunk_id', 'parser_version', 'parent_id',
        'ordinal', 'content_kind', 'section_path', 'locator', 'is_current')
    return scope if workflow else scope.filter(is_current=True)


def _anchor_identity(anchor):
    if anchor is None:
        return None
    return (anchor.pk, anchor.chunk_id, anchor.parser_version, anchor.parent_id,
            anchor.content_kind, anchor.section_path, anchor.ordinal, anchor.locator, anchor.is_current)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
@bind_read_view('browse')
def version_structure(request, pk):
    try:
        library_id = int(request.query_params['knowledge_base_id'])
        artifact_id = int(request.query_params['artifact_id'])
        limit = int(request.query_params.get('limit', 20))
        sections_offset = int(request.query_params.get('sections_offset', 0))
        chunks_offset = int(request.query_params.get('chunks_offset', 0))
        node_id = request.query_params.get('node_chunk_id')
        parent_id = request.query_params.get('parent_chunk_id')
        node_id = int(node_id) if node_id is not None else None
        parent_id = int(parent_id) if parent_id is not None else None
        depth = int(request.query_params.get('depth', 0))
        if (not 1 <= limit <= 50 or not 0 <= sections_offset <= 1_000_000
                or not 0 <= chunks_offset <= 1_000_000 or not 0 <= depth <= 32
                or any(not 0 < value < 2**63 for value in (library_id, artifact_id))
                or any(value is not None and not 0 < value < 2**63 for value in (node_id, parent_id))
                or node_id is not None and parent_id is not None
                or node_id is None and depth != 0 or node_id is not None and depth == 0):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return Response({'detail': 'Invalid structure filter'}, status=400)
    version = _content_versions(request.user).filter(pk=pk,
        document__knowledge_base_id=library_id, deletion_request__isnull=True).first()
    if version is None:
        return Response({'detail': 'Not found'}, status=404)
    artifacts, _ = _content_artifacts(request.user, version)
    artifact = artifacts.filter(pk=artifact_id).first()
    if artifact is None:
        return Response({'detail': 'Not found'}, status=404)
    scope = _navigation_scope(request.user, version, artifact)
    anchor = scope.filter(pk=node_id or parent_id).first() if node_id or parent_id else None
    if (node_id or parent_id) and (anchor is None or parent_id and anchor.content_kind != 'parent'):
        return Response({'detail': 'Not found'}, status=404)
    try:
        path = _recorded_path(anchor) if anchor else []
        if node_id is not None:
            if depth > len(path):
                return Response({'detail': 'Invalid structure depth'}, status=400)
            path = path[:depth]
        parent = anchor if parent_id is not None else None
        rows = _structure_page(scope, path, parent, sections_offset, chunks_offset, limit)
    except ValueError:
        return Response({'detail': 'Recorded structure unavailable'}, status=404)
    artifact_identity = _artifact_identity(artifact)
    # Re-read current permissions, source and the same bounded branch after
    # assembly. A changed node/order/generation cannot return a stale outline.
    fresh = _content_versions(request.user).filter(pk=pk, sha256=version.sha256,
        document__knowledge_base_id=library_id, deletion_request__isnull=True).first()
    if fresh is None or fresh.status != version.status:
        return Response({'detail': 'Not found'}, status=404)
    allowed, _ = _content_artifacts(request.user, fresh)
    checked_artifact = allowed.filter(pk=artifact_id).first()
    if checked_artifact is None or _artifact_identity(checked_artifact) != artifact_identity:
        return Response({'detail': 'Not found'}, status=404)
    checked_scope = _navigation_scope(request.user, fresh, checked_artifact)
    checked_anchor = checked_scope.filter(pk=anchor.pk).first() if anchor else None
    if _anchor_identity(checked_anchor) != _anchor_identity(anchor):
        return Response({'detail': 'Not found'}, status=404)
    try:
        checked = _structure_page(checked_scope, path, checked_anchor if parent else None,
                                  sections_offset, chunks_offset, limit)
    except ValueError:
        return Response({'detail': 'Not found'}, status=404)
    if checked != rows or not _content_versions(request.user).filter(pk=pk,
            sha256=version.sha256, document__knowledge_base_id=library_id, deletion_request__isnull=True).exists():
        return Response({'detail': 'Not found'}, status=404)
    return Response({'version_id': version.pk, 'knowledge_base_id': library_id,
        'version_sha256': version.sha256, 'artifact': artifact_identity,
        'path': path, 'node_chunk_id': node_id, 'depth': len(path),
        'parent_chunk_id': parent.evidence_reference if parent else None,
        'sections_offset': sections_offset, 'chunks_offset': chunks_offset, 'limit': limit, **rows})
