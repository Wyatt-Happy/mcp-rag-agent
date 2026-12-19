"""Read immutable parse artifacts without exposing unpublished content to readers."""
from django.db.models import Exists, OuterRef, Q
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from ingestion.models import ContentChunk, ParseArtifact, ParseTask
from ingestion.publication import artifact_execution_accepted, publishable_artifacts
from retrieval.projections import projection_details
from .models import DocumentVersion
from .views import _content_versions, _review_versions, _workflow_versions
from .read_binding import bind_read_view


def _content_artifacts(user, version):
    workflow = _workflow_versions(user).filter(pk=version.pk).exists()
    artifacts = ParseArtifact.objects.select_related('task').filter(
        task__version=version, source_sha256=version.sha256,
        task__status__in=[ParseTask.Status.DONE, ParseTask.Status.REVIEW])
    if hasattr(version, 'deletion_request') or version.status in {DocumentVersion.Status.FAILED, DocumentVersion.Status.WITHDRAWN}:
        return artifacts.none(), workflow
    if not workflow:
        artifacts = artifacts.filter(
            pk__in=publishable_artifacts().values('pk'),
            chunks__version=version, chunks__is_current=True)
    return artifacts.distinct(), workflow


def _content_artifact_metadata(artifact):
    if artifact is None:
        return None
    return {
        'id': artifact.pk, 'generation': artifact.task.generation,
        'parser_version': artifact.parser_version, 'quality_status': artifact.quality_status,
        'quality_flags': artifact.quality_flags, 'task_status': artifact.task.status,
    }


def _parse_history_rows(page, version):
    return [{
        'id': artifact.pk, 'generation': artifact.task.generation,
        'parser_version': artifact.parser_version, 'quality_status': artifact.quality_status,
        'quality_flags': artifact.quality_flags, 'task_status': artifact.task.status,
        'created_at': artifact.created_at.isoformat(),
        'reviewed_at': artifact.reviewed_at.isoformat() if artifact.reviewed_at else None,
        'published': (version.status == DocumentVersion.Status.SEARCHABLE and artifact.has_current
            and artifact_execution_accepted(artifact)),
    } for artifact in page]


@api_view(['GET'])
@permission_classes([IsAuthenticated])
@bind_read_view('browse')
def version_parse_history(request, pk):
    try:
        library_id = int(request.query_params['knowledge_base_id'])
        limit = int(request.query_params.get('limit', 20))
        offset = int(request.query_params.get('offset', 0))
        if not (0 < library_id < 2**63 and 1 <= limit <= 100 and 0 <= offset <= 1_000_000):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        return Response({'detail': 'Invalid parse history filter'}, status=400)
    versions = _content_versions(request.user).filter(pk=pk,
        document__knowledge_base_id=library_id, deletion_request__isnull=True)
    version = versions.first()
    if version is None:
        return Response({'detail': 'Not found'}, status=404)
    artifacts, _ = _content_artifacts(request.user, version)
    current = ContentChunk.objects.filter(parse_artifact_id=OuterRef('pk'), version=version, is_current=True)
    artifacts = artifacts.annotate(has_current=Exists(current)).order_by('-task__generation', '-pk')
    page = list(artifacts[offset:offset + limit + 1])
    rows = _parse_history_rows(page, version)
    # Reuse the content permission contract, including workflow loss, source
    # withdrawal and a publication change while the bounded page is read.
    fresh = versions.filter(sha256=version.sha256).first()
    if fresh is None:
        return Response({'detail': 'Not found'}, status=404)
    allowed, _ = _content_artifacts(request.user, fresh)
    checked = allowed.filter(pk__in=[item.pk for item in page]).annotate(
        has_current=Exists(current)).order_by('-task__generation', '-pk')
    if _parse_history_rows(checked, fresh) != rows or not versions.filter(sha256=version.sha256).exists():
        return Response({'detail': 'Not found'}, status=404)
    return Response({'version_id': version.pk, 'knowledge_base_id': library_id,
        'results': rows[:limit], 'offset': offset, 'limit': limit, 'has_next': len(page) > limit})


@api_view(['GET'])
@permission_classes([IsAuthenticated])
@bind_read_view('browse')
def version_content(request, pk):
    try:
        limit = int(request.query_params.get('limit', 20))
        offset = int(request.query_params.get('offset', 0))
        artifact_id = request.query_params.get('artifact_id')
        artifact_id = int(artifact_id) if artifact_id is not None else None
        library_id = request.query_params.get('knowledge_base_id')
        library_id = int(library_id) if library_id is not None else None
        focus_id = request.query_params.get('focus_chunk_id')
        parent_id = request.query_params.get('parent_chunk_id')
        focus_id = int(focus_id) if focus_id is not None else None
        parent_id = int(parent_id) if parent_id is not None else None
        if (any(value is not None and not 0 < value < 2**63 for value in (focus_id, parent_id))
                or focus_id is not None and parent_id is not None
                or (focus_id is not None or parent_id is not None) and artifact_id is None):
            raise ValueError
        if (not 1 <= limit <= 100 or not 0 <= offset <= 1_000_000
                or artifact_id is not None and artifact_id < 1
                or library_id is not None and library_id < 1):
            raise ValueError
    except (TypeError, ValueError):
        return Response({'detail': 'Invalid content filter'}, status=400)
    versions = _content_versions(request.user).select_related('document')
    if library_id is not None:
        versions = versions.filter(document__knowledge_base_id=library_id)
    version = versions.filter(pk=pk).first()
    if version is None or hasattr(version, 'deletion_request'):
        return Response({'detail': 'Not found'}, status=404)
    artifacts, workflow = _content_artifacts(request.user, version)
    if artifact_id is not None:
        artifacts = artifacts.filter(pk=artifact_id)
    artifact = artifacts.order_by('-task__generation', '-pk').first()
    if artifact_id is not None and artifact is None:
        return Response({'detail': 'Not found'}, status=404)
    artifact_metadata = _content_artifact_metadata(artifact)
    query = ContentChunk.objects.filter(version=version, parse_artifact=artifact)
    if artifact is None:
        query = query.none()
    elif not workflow:
        query = query.filter(is_current=True)
    navigation_scope = query
    focus = parent = None
    if focus_id is not None:
        focus = query.filter(pk=focus_id).first()
        if focus is None:
            return Response({'detail': 'Not found'}, status=404)
        offset = query.filter(Q(ordinal__lt=focus.ordinal) | Q(
            ordinal=focus.ordinal, pk__lt=focus.pk)).count() // limit * limit
        if offset > 1_000_000:
            return Response({'detail': 'Content navigation exceeds limit'}, status=400)
    if parent_id is not None:
        parent = query.filter(pk=parent_id, content_kind='parent').first()
        if parent is None:
            return Response({'detail': 'Not found'}, status=404)
        query = query.filter(parent_id=parent.chunk_id, parser_version=parent.parser_version).exclude(pk=parent.pk)
    children = navigation_scope.filter(parent_id=OuterRef('chunk_id'),
        parser_version=OuterRef('parser_version')).exclude(pk=OuterRef('pk'))
    query = query.annotate(has_children=Exists(children))
    page = list(query.order_by('ordinal', 'pk')[offset:offset + limit + 1])
    parents = {(item.chunk_id, item.parser_version): item for item in navigation_scope.filter(
        chunk_id__in=[chunk.parent_id for chunk in page if chunk.parent_id], content_kind='parent')}
    try:
        # Unpublished admin review reads have no active-index projection and
        # do not require a separate legacy library read grant.
        reviewing = (version.status != DocumentVersion.Status.SEARCHABLE
                     and _review_versions(request.user).filter(pk=version.pk).exists())
        projections = {} if reviewing else projection_details(request.user, page[:limit])
    except PermissionError:
        return Response({'detail': 'Not found'}, status=404)
    rows = [{
        'chunk_id': chunk.evidence_reference, 'source_chunk_id': chunk.chunk_id,
        'version_id': version.pk, 'text': chunk.text, 'locator': chunk.locator,
        'source_spans': chunk.source_spans, 'section_path': chunk.section_path,
        'content_kind': chunk.content_kind, 'table_data': chunk.table_data,
        'context_header': chunk.context_header,
        'projection': projections.get(chunk.pk),
        'parent_chunk_id': (parents[(chunk.parent_id, chunk.parser_version)].evidence_reference
            if (chunk.parent_id, chunk.parser_version) in parents and chunk.parent_id != chunk.chunk_id else None),
        'has_children': chunk.content_kind == 'parent' and chunk.has_children,
        'is_current': chunk.is_current, 'ordinal': chunk.ordinal,
    } for chunk in page[:limit]]
    # Authorization and current-generation flags can change while serializing evidence.
    version = versions.filter(pk=pk, sha256=version.sha256, status=version.status).first()
    if version is None:
        return Response({'detail': 'Not found'}, status=404)
    if artifact is not None:
        artifacts, workflow = _content_artifacts(request.user, version)
        fresh_artifact = artifacts.filter(pk=artifact.pk).first()
        if _content_artifact_metadata(fresh_artifact) != artifact_metadata:
            return Response({'detail': 'Not found'}, status=404)
        required_chunks = [*page, *parents.values()]
        if parent is not None:
            required_chunks.append(parent)
        if focus is not None:
            required_chunks.append(focus)
        required_ids = {chunk.pk for chunk in required_chunks}
        expected_current = {(chunk.pk, chunk.is_current) for chunk in required_chunks}
        current_ids = ContentChunk.objects.filter(
            version=version, parse_artifact=artifact, pk__in=required_ids)
        if not workflow:
            current_ids = current_ids.filter(is_current=True)
        current_ids = set(current_ids.values_list('pk', 'is_current'))
        # Workflow access can retain historical artifacts after publication
        # switches, but cannot label their earlier current flags as fresh.
        if current_ids != expected_current:
            return Response({'detail': 'Not found'}, status=404)
    return Response({
        'version': {
            'id': version.pk, 'document_id': version.document_id,
            'knowledge_base_id': version.document.knowledge_base_id,
            'name': version.document.name, 'version': version.version,
            'status': version.status, 'size': version.size, 'sha256': version.sha256,
            'created_at': version.created_at.isoformat(),
            'standard_number': version.standard_number or version.document.standard_number,
            'equipment_tag': version.equipment_tag or version.document.equipment_tag,
            'discipline': version.discipline or version.document.discipline,
            'effective_from': version.effective_from.isoformat() if version.effective_from else None,
            'effective_to': version.effective_to.isoformat() if version.effective_to else None,
        },
        'artifact': artifact_metadata,
        'results': rows, 'content_available': artifact is not None,
        'focus_chunk_id': focus.evidence_reference if focus else None,
        'parent_chunk_id': parent.evidence_reference if parent else None,
        'offset': offset, 'limit': limit, 'has_next': len(page) > limit,
    })
