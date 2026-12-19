import mimetypes
import math
import json
import hashlib
import re

from django.db import DatabaseError
from django.db.models import F, Prefetch, Q
from django.conf import settings
from django.http import JsonResponse
from rest_framework import status, viewsets
from rest_framework.decorators import api_view, parser_classes, permission_classes
from rest_framework.exceptions import ParseError, UnsupportedMediaType
from rest_framework.permissions import IsAuthenticated
from rest_framework.parsers import MultiPartParser, JSONParser
from rest_framework.response import Response
from .services import UPLOAD_SUFFIXES, UploadRejected, cancel_upload, start_upload, append_upload, finish_upload, withdraw_version
from .services import upload_session_status
from .models import Document, DocumentVersion, UploadSession
from .downloads import downloadable_versions
from .exports import exportable_versions
from knowledge_bases.services import Conflict, visible_to
from .read_policy import workflow_versions, visible_versions
from .read_binding import bind_read_view, bind_document_reads
from . import automatic_intake
from operations.quota import QuotaError
from operations.resource_pressure import ResourcePressureError


def _intake_result(data, http_status=200):
    response = Response(data, status=http_status)
    response['Cache-Control'] = 'private, no-store'
    return response


def _automatic_snapshot_response(session, projection=None, http_status=200):
    data = automatic_intake.snapshot(session)
    if projection == 'group-share-v1':
        from .upload_group_sharing import group_share_projection
        data = {'schema_version': 'group-share-v1', 'upload': data,
                'group_share': group_share_projection(session)}
    return _intake_result(data, http_status)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@parser_classes([JSONParser])
def cancel_upload_group_share(request, pk):
    from .upload_group_sharing import cancel_group_share
    try:
        if (request.query_params or not isinstance(request.data, dict) or request.data
                or request.headers.get('X-Upload-Owner', str(request.user.pk)) != str(request.user.pk)):
            raise UploadRejected('Invalid group share cancellation')
        cancel_group_share(request.user, pk)
        session = automatic_intake.require_session(request.user, pk)
        return _automatic_snapshot_response(session, 'group-share-v1')
    except (KeyError, TypeError, ValueError, UploadRejected, Conflict, NotImplementedError,
            PermissionError, LookupError, QuotaError, ResourcePressureError) as error:
        return _intake_error(error)
    except DatabaseError:
        return _intake_error(NotImplementedError('Private upload intake unavailable'))


def _intake_error(error):
    if isinstance(error, (KeyError, TypeError, ValueError, UploadRejected)):
        http_status, detail = 400, 'Upload rejected'
    elif isinstance(error, Conflict):
        http_status, detail = 409, 'Upload state or metadata changed'
    elif isinstance(error, NotImplementedError):
        http_status, detail = 503, 'Private upload intake unavailable'
    elif isinstance(error, PermissionError):
        http_status, detail = 403, 'Upload not permitted'
    elif isinstance(error, LookupError):
        http_status, detail = 404, 'Not found'
    else:
        http_status, detail = 429, 'Upload capacity unavailable'
    return _intake_result({'detail': detail}, http_status)


def _assignment_error(error):
    from .storage import StorageError
    if (isinstance(error, (DatabaseError, OSError, StorageError))
            and not isinstance(error, PermissionError)):
        error = NotImplementedError('Private upload assignment unavailable')
    if isinstance(error, (ParseError, UnsupportedMediaType)):
        error = ValueError('Invalid assignment JSON')
    response = _intake_error(error)
    response.data['code'] = {400: 'invalid_assignment', 403: 'administrator_required',
        404: 'intake_not_found', 409: 'intake_changed', 429: 'capacity_unavailable',
        503: 'intake_unavailable'}[response.status_code]
    return response


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def intake_review_list(request):
    from . import intake_assignment
    try:
        intake_assignment._administrator(request.user)
        query = request.query_params
        if set(query) - {'after_id'} or 'after_id' in query and len(query.getlist('after_id')) != 1:
            raise ValueError('Invalid assignment query')
        after_id = int(query['after_id']) if 'after_id' in query else None
        if after_id is not None and after_id < 1:
            raise ValueError('Invalid assignment cursor')
        return _intake_result(intake_assignment.list_intake_reviews(request.user, after_id=after_id))
    except (TypeError, ValueError, PermissionError, LookupError, Conflict, NotImplementedError,
            DatabaseError) as error:
        return _assignment_error(error)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@parser_classes([JSONParser])
def upload_assignment(request, pk):
    from . import intake_assignment
    from .storage import StorageError
    try:
        intake_assignment._administrator(request.user)
        if request.query_params or type(request.data) is not dict:
            raise ValueError('Invalid assignment fields')
        result = intake_assignment.assign_upload_route(request.user, pk, **request.data)
        return _intake_result(result)
    except (TypeError, ValueError, PermissionError, LookupError, Conflict, NotImplementedError,
            QuotaError, ResourcePressureError, ParseError, UnsupportedMediaType,
            DatabaseError, OSError, StorageError) as error:
        return _assignment_error(error)


def _workflow_versions(user):
    """Unpublished content requires a current workflow permission."""
    versions = workflow_versions(getattr(user, 'pk', None), lambda action: visible_to(user, action))
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        versions = versions | _review_versions(user)
    return versions


def _visible_versions(user, *, purpose='browse'):
    """Apply publication and workflow visibility at immutable-version scope."""
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        from .workspace import visible_file_versions
        return visible_file_versions(user, purpose=purpose)
    if purpose != 'browse':
        return DocumentVersion.objects.none()
    return visible_versions(getattr(user, 'pk', None), lambda action: visible_to(user, action))


def _review_versions(user):
    """Reuse the unique admin's workflow authority for safe detail reads only."""
    if not getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        return DocumentVersion.objects.none()
    from knowledge_bases.workspace_administration import workflow_libraries
    from .verification import admitted_upload_source
    from .workspace import _known_uploads
    versions = _visible_versions(user, purpose='manage').filter(
        admitted_upload_source(),
        document__knowledge_base_id__in=workflow_libraries(user, 'review').values('pk'),
        document__globally_blocked=False, document__workspace_deleted_at__isnull=True,
        document__knowledge_base__recovery_content_pending=False,
        deletion_request__isnull=True,
    ).exclude(status__in=[DocumentVersion.Status.FAILED, DocumentVersion.Status.WITHDRAWN])
    return versions.filter(Q(source_upload__isnull=True)
        | Q(pk__in=_known_uploads(versions).values('pk')))


def _content_versions(user):
    """Keep unpublished admin review reads separate from workspace browse/QA."""
    versions = _visible_versions(user)
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        versions = versions | _review_versions(user)
    return versions


def _visible_documents(user, version_status='', *, purpose='browse'):
    versions = _visible_versions(user, purpose=purpose)
    if version_status:
        versions = versions.filter(status=version_status)
    return Document.objects.filter(
        documentversion__in=versions).distinct()


class UploadViewSet(viewsets.ViewSet):
    parser_classes = [MultiPartParser, JSONParser]

    def _owner_matches(self, request):
        expected = request.headers.get('X-Upload-Owner')
        return expected is None or expected == str(request.user.pk)

    def _automatic_response(self, request, action, pk=None):
        try:
            if not self._owner_matches(request):
                raise LookupError('Not found')
            query = request.query_params
            if (set(query) - {'projection'}
                    or 'projection' in query and len(query.getlist('projection')) != 1):
                raise UploadRejected('Invalid upload projection')
            projection = query.get('projection')
            if projection is not None and projection != 'group-share-v1':
                raise UploadRejected('Invalid upload projection')
            if action in {'create', 'initiate'}:
                file = request.FILES['file'] if action == 'create' else None
                metadata = automatic_intake.request_metadata(request.data,
                    request.headers.get('Idempotency-Key'), file=file)
                session = start_upload(request.user, None, **metadata)
                if action == 'create':
                    if session.status == UploadSession.Status.UPLOADING:
                        offset = session.received_size
                        file.seek(offset)
                        while chunk := file.read(1024 * 1024):
                            session = append_upload(session.pk, request.user, offset, bytes(chunk))
                            offset = session.received_size
                    session = finish_upload(session.pk, request.user)
                return _automatic_snapshot_response(session, projection, 202 if action == 'create' else 201)
            session_id = int(pk)
            if action == 'append':
                session = append_upload(session_id, request.user,
                    int(request.headers.get('Upload-Offset', -1)), request.body)
            elif action == 'finalize':
                if request.data:
                    raise UploadRejected('Invalid automatic upload metadata')
                session = finish_upload(session_id, request.user)
            elif action == 'destroy':
                session = cancel_upload(request.user, session_id)
            else:
                session = upload_session_status(request.user, session_id)
            return _automatic_snapshot_response(session, projection, 202 if action == 'finalize' else 200)
        except (KeyError, TypeError, ValueError, UploadRejected, Conflict, NotImplementedError,
                PermissionError, LookupError, QuotaError, ResourcePressureError) as error:
            return _intake_error(error)

    def create(self, request):
        if automatic_intake.enabled():
            return self._automatic_response(request, 'create')
        if not self._owner_matches(request):
            return Response({'detail': 'Not found'}, status=404)
        session = None
        try:
            kb = int(request.data['knowledge_base_id'])
            file = request.FILES['file']
            document_id = request.data.get('document_id')
            process_overrides = request.data.get('process_overrides')
            if isinstance(process_overrides, str):
                process_overrides = json.loads(process_overrides)
            session = start_upload(
                request.user, kb, file.name, file.size,
                content_type=file.content_type or '',
                client_token=request.headers.get('Idempotency-Key'),
                document_id=int(document_id) if document_id else None,
                process_overrides=process_overrides,
            )
            if session.completed_version_id:
                version = session.completed_version
                return Response(
                    {'id': version.pk, 'version': version.version,
                     'status': version.status}, status=status.HTTP_200_OK)
            offset = session.received_size
            file.seek(offset)
            while chunk := file.read(1024 * 1024):
                session = append_upload(session.pk, request.user, offset, bytes(chunk))
                offset = session.received_size
            version = finish_upload(session.pk, request.user, process_overrides=process_overrides)
            return Response({'id': version.pk, 'version': version.version, 'status': version.status}, status=status.HTTP_201_CREATED)
        except Conflict:
            return Response({'detail': 'Document cannot receive or replay a version'}, status=409)
        except (KeyError, TypeError, ValueError, UploadRejected):
            return Response({'detail': 'Upload rejected'}, status=status.HTTP_400_BAD_REQUEST)

    def initiate(self, request):
        if automatic_intake.enabled():
            return self._automatic_response(request, 'initiate')
        if not self._owner_matches(request):
            return Response({'detail': 'Not found'}, status=404)
        try:
            document_id = request.data.get('document_id')
            process_overrides = request.data.get('process_overrides')
            if isinstance(process_overrides, str):
                process_overrides = json.loads(process_overrides)
            session = start_upload(
                request.user, int(request.data['knowledge_base_id']),
                request.data['name'], int(request.data['total_size']),
                content_type=request.data.get('content_type', ''),
                client_token=request.headers.get('Idempotency-Key') or request.data.get('client_token'),
                document_id=int(document_id) if document_id else None,
                source_fingerprint=request.data.get('source_fingerprint', ''),
                process_overrides=process_overrides,
            )
            return Response({'id': session.pk, 'upload_id': str(session.upload_id),
                             'received_size': session.received_size}, status=201)
        except Conflict:
            return Response({'detail': 'Document cannot receive a new version'}, status=409)
        except (KeyError, TypeError, ValueError, UploadRejected):
            return Response({'detail': 'Upload rejected'}, status=400)

    def append(self, request, pk=None):
        if automatic_intake.selected(request.user, pk):
            return self._automatic_response(request, 'append', pk)
        if not self._owner_matches(request):
            return Response({'detail': 'Not found'}, status=404)
        try:
            session = append_upload(int(pk), request.user, int(request.headers.get('Upload-Offset', -1)), request.body)
            return Response({'id': session.pk, 'received_size': session.received_size})
        except (TypeError, ValueError, UploadRejected):
            return Response({'detail': 'Chunk rejected'}, status=400)

    def finalize(self, request, pk=None):
        if automatic_intake.selected(request.user, pk):
            return self._automatic_response(request, 'finalize', pk)
        if not self._owner_matches(request):
            return Response({'detail': 'Not found'}, status=404)
        try:
            version = finish_upload(int(pk), request.user,
                                    process_overrides=request.data.get('process_overrides'))
            return Response({'id': version.pk, 'status': version.status}, status=201)
        except Conflict:
            return Response({'detail': 'Document cannot receive or replay a version'}, status=409)
        except (TypeError, ValueError, UploadRejected):
            return Response({'detail': 'Upload incomplete'}, status=400)

    def retrieve(self, request, pk=None):
        with bind_document_reads(request.user, 'browse'):
            version = _visible_versions(request.user).filter(pk=pk).first()
        if not version:
            return Response({'detail': 'Not found'}, status=404)
        return Response({'id': version.pk, 'version': version.version, 'status': version.status, 'size': version.size})

    def withdraw(self, request, pk=None):
        try:
            version = withdraw_version(request.user, int(pk))
        except (TypeError, ValueError, UploadRejected):
            return Response({'detail': 'Withdraw not permitted'}, status=403)
        return Response({'id': version.pk, 'status': version.status})

    def session_status(self, request, pk=None):
        if automatic_intake.selected(request.user, pk):
            return self._automatic_response(request, 'session_status', pk)
        if not self._owner_matches(request):
            return Response({'detail': 'Not found'}, status=404)
        try:
            session = upload_session_status(request.user, pk)
        except UploadRejected:
            return Response({'detail': 'Not found'}, status=404)
        response = Response({'id': session.pk, 'received_size': session.received_size,
                         'owner_id': session.user_id, 'source_fingerprint': session.source_fingerprint,
                         'content_type': session.content_type,
                         'process_overrides': session.process_overrides,
                         'name': session.name, 'knowledge_base_id': session.knowledge_base_id,
                         'completed_version_id': session.completed_version_id,
                         'total_size': session.total_size, 'status': session.status,
                         'error_code': session.error_code,
                         'staging_cleanup_pending': session.staging_cleanup_pending,
                         'cleanup_error': session.cleanup_error})
        response['Cache-Control'] = 'private, no-store'
        return response

    def destroy(self, request, pk=None):
        if automatic_intake.selected(request.user, pk):
            return self._automatic_response(request, 'destroy', pk)
        if not self._owner_matches(request):
            return Response({'detail': 'Not found'}, status=404)
        try:
            session = cancel_upload(request.user, int(pk))
        except (TypeError, ValueError, UploadRejected):
            return Response({'detail': 'Upload not found'}, status=404)
        return Response({'id': session.pk, 'status': session.status,
                         'completed_version_id': session.completed_version_id
                         if visible_to(request.user, 'upload').filter(pk=session.knowledge_base_id).exists() else None})


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def upload_policy(request):
    if automatic_intake.enabled():
        try:
            if request.query_params:
                raise UploadRejected('Invalid upload policy request')
            return _intake_result(automatic_intake.policy(request.user))
        except (UploadRejected, NotImplementedError, PermissionError,
                QuotaError, ResourcePressureError) as error:
            return _intake_error(error)
    try:
        library_id = int(request.query_params.get('knowledge_base_id', ''))
        if library_id < 1:
            raise ValueError
    except (TypeError, ValueError):
        return Response({'detail': 'Invalid knowledge base'}, status=400)
    if not visible_to(request.user, 'upload').filter(pk=library_id).exists():
        return Response({'detail': 'Not found'}, status=404)
    return Response({'max_file_bytes': settings.MCP_RAG_MAX_UPLOAD_BYTES,
                     'allowed_extensions': sorted(UPLOAD_SUFFIXES)})


@api_view(['GET'])
@permission_classes([IsAuthenticated])
@bind_read_view('browse')
def document_list(request):
    """按授权库分页列出逻辑文档及其不可变版本状态。"""
    workspace_enabled = getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False)
    view = request.query_params.get('view', 'visible')
    purpose = 'browse'
    if workspace_enabled:
        if view not in {'visible', 'originals'}:
            return Response({'detail': 'Invalid document view'}, status=400)
        if view == 'originals':
            from identity.administration import current_administrator
            if current_administrator(request.user) is None:
                return Response({'detail': 'Administrator required'}, status=403)
            purpose = 'manage'
    removed = request.query_params.get('removed', 'false')
    if workspace_enabled and (removed not in {'false', 'true'}
            or view == 'originals' and 'removed' in request.query_params):
        return Response({'detail': 'Invalid personal file filter'}, status=400)
    try:
        limit = int(request.query_params.get('limit', 50))
        offset = int(request.query_params.get('offset', 0))
        kb_id = request.query_params.get('knowledge_base_id')
        kb_id = int(kb_id) if kb_id is not None else None
        name_query = request.query_params.get('q', '').strip()
        version_status = request.query_params.get('status', '')
    except (TypeError, ValueError):
        return Response({'detail': 'Invalid document filter'}, status=400)
    if not 0 <= offset <= 1_000_000 or not 0 < limit <= 100:
        return Response({'detail': 'Invalid document pagination'}, status=400)
    if (len(name_query) > 200
            or version_status and version_status not in DocumentVersion.Status.values
            or kb_id is not None and kb_id < 1):
        return Response({'detail': 'Invalid document filter'}, status=400)
    query = _visible_documents(request.user, version_status, purpose=purpose)
    if kb_id is not None:
        query = query.filter(knowledge_base_id=kb_id)
    if name_query:
        query = query.filter(name__icontains=name_query)
    if workspace_enabled and view == 'visible':
        from .workspace import _with_personal_file_state
        query = _with_personal_file_state(query, request.user,
            document_field='pk').filter(personal_removed=removed == 'true')
    visible_versions = _visible_versions(request.user, purpose=purpose)
    query = query.prefetch_related(Prefetch(
        'documentversion_set', queryset=visible_versions.order_by('-version'),
        to_attr='visible_versions')).order_by('pk')
    page = list(query[offset:offset + limit + 1])
    download_ids = set() if workspace_enabled else set(downloadable_versions(request.user).filter(
        document_id__in=[document.pk for document in page]).values_list('pk', flat=True))
    export_ids = set(exportable_versions(request.user, kb_id).filter(
        document_id__in=[document.pk for document in page]).values_list('pk', flat=True)) if kb_id and not workspace_enabled else set()
    rows = []
    for document in page[:limit]:
        versions = document.visible_versions
        if not versions:
            continue
        rows.append({
            'id': document.pk, 'name': document.name,
            'knowledge_base_id': document.knowledge_base_id,
            'standard_number': document.standard_number,
            'equipment_tag': document.equipment_tag,
            'discipline': document.discipline,
            'versions': [
                {'id': version.pk, 'version': version.version,
                 'status': version.status, 'size': version.size,
                 'download_allowed': version.pk in download_ids,
                 'export_allowed': version.pk in export_ids,
                 'sha256': version.sha256,
                 'effective_from': version.effective_from.isoformat()
                 if version.effective_from else None,
                 'effective_to': version.effective_to.isoformat()
                 if version.effective_to else None}
                for version in sorted(versions,
                                      key=lambda item: item.version, reverse=True)
            ],
        })
        if workspace_enabled and view == 'originals':
            rows[-1].update(globally_blocked=document.globally_blocked, revision=document.workspace_revision,
                deleted_at=document.workspace_deleted_at.isoformat() if document.workspace_deleted_at else None)
        elif workspace_enabled:
            rows[-1].update(excluded=document.personal_excluded, removed=document.personal_removed,
                            personal_revision=document.personal_revision)
    # Prefetched versions are snapshots; recheck live authorization before returning metadata.
    current_versions = list(_visible_versions(request.user, purpose=purpose).filter(
        document_id__in=[document.pk for document in page]).values_list(
            'pk', 'document_id', 'status'))
    visible_ids = {version[0] for version in current_versions}
    matching_ids = {version[1] for version in current_versions
                    if not version_status or version[2] == version_status}
    for row in rows:
        row['versions'] = [version for version in row['versions']
                           if version['id'] in visible_ids]
    current_export_ids = set(exportable_versions(request.user, kb_id).filter(
        document_id__in=[document.pk for document in page]).values_list('pk', flat=True)) if kb_id and not workspace_enabled else set()
    for row in rows:
        for version in row['versions']:
            version['export_allowed'] = version['id'] in current_export_ids
    rows = [row for row in rows if row['versions'] and row['id'] in matching_ids]
    if workspace_enabled and view == 'visible':
        from .workspace import file_list_details
        file_list_details(request.user, rows)
    return Response({'results': rows, 'offset': offset, 'limit': limit,
                     'has_next': any(document.pk in matching_ids for document in page[limit:])})


def _preview_artifacts(user, version):
    from ingestion.models import ParseArtifact, ParseTask
    artifacts = ParseArtifact.objects.select_related('task').filter(
        task__version=version, task__parser='pdf', source_sha256=version.sha256)
    quality = Q(quality_status__in=['ready', 'approved'])
    if (getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False)
            and _review_versions(user).filter(pk=version.pk).exists()):
        quality |= Q(quality_status=ParseArtifact.QualityStatus.REVIEW,
                     task__status=ParseTask.Status.REVIEW)
    artifacts = artifacts.filter(quality)
    if version.status == DocumentVersion.Status.SEARCHABLE:
        artifacts = artifacts.filter(chunks__version=version, chunks__is_current=True)
    return artifacts.distinct()


def _preview_snapshot(version, artifact):
    """Freeze everything used by the preview, including its publication scope."""
    from ingestion.models import ContentChunk
    from retrieval.models import IndexGeneration, IndexedChunk
    snapshot = {
        'version': [version.pk, version.document_id, version.document.name,
            version.document.knowledge_base_id, version.document.knowledge_base.policy_version,
            version.object_key, version.sha256, version.version, version.size, version.status,
            version.metadata, version.governance_revision],
        'artifact': [artifact.pk, artifact.source_sha256, artifact.parser_version, artifact.render_version,
            artifact.quality_status, artifact.quality_flags, artifact.processing_record,
            artifact.task_id, artifact.task.generation, artifact.task.parser, artifact.task.status,
            artifact.task.config_digest],
        'chunks': list(ContentChunk.objects.filter(version=version, parse_artifact=artifact)
            .order_by('pk').values('pk', 'version_id', 'parse_artifact_id', 'parser_version',
                                  'is_current', 'source_spans')),
        'publication': list(IndexGeneration.objects.filter(
            knowledge_base_id=version.document.knowledge_base_id, status='active',
            pk__in=IndexedChunk.objects.filter(chunk__version=version,
                chunk__parse_artifact=artifact).values('generation_id')).order_by('pk')
            .values('pk', 'generation', 'status', 'parser_version', 'embedding_version', 'context_version')),
    }
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


# Characters of parsed Word/Excel text one preview returns.
OFFICE_PREVIEW_LIMIT = 256 * 1024


def _addressed_table_preview(table, original):
    """Label the cited row group with physical addresses from this exact parse."""
    if not isinstance(table, dict) or table.get('kind') != 'xlsx_rows':
        return original
    rows, refs, sheet = table.get('rows'), table.get('row_cell_refs'), table.get('sheet')
    if not (isinstance(rows, list) and isinstance(refs, list) and rows and len(rows) == len(refs)
            and isinstance(sheet, str) and sheet.strip()):
        return original
    lines = [f'工作表：{sheet}']
    for values, addresses in zip(rows, refs):
        if not (isinstance(values, list) and isinstance(addresses, list) and values
                and len(values) == len(addresses)
                and all(isinstance(addr, str) and re.fullmatch(r'[A-Z]{1,3}[1-9]\d{0,6}', addr)
                        for addr in addresses) and all(isinstance(value, str) for value in values)):
            return original
        lines.append(' | '.join(f'{addr}：{value}' for addr, value in zip(addresses, values)))
    return '\n'.join(lines)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
@bind_read_view('browse')
def version_preview(request, pk):
    """返回受权版本的有限预览；原始对象仍由服务端校验和控制。"""
    version = (_content_versions(request.user).select_related('document__knowledge_base')
               .filter(pk=pk).first())
    if not version or hasattr(version, 'deletion_request'):
        return Response({'detail': 'Not found'}, status=404)
    is_cover = request.query_params.get('representation') == 'cover'
    if is_cover and (not version.document.name.lower().endswith('.pdf')
            or set(request.query_params) != {'representation', 'expected_source_sha256'}
            or any(len(request.query_params.getlist(key)) != 1 for key in request.query_params)):
        return Response({'detail': 'Cover unavailable'}, status=400)
    if is_cover and request.query_params.get('expected_source_sha256') != version.sha256:
        return Response({'detail': 'Cover source changed'}, status=409)
    binding = {}
    names = ('artifact_id', 'generation', 'source_sha256', 'knowledge_base_id')
    if any(name in request.query_params for name in names):
        try:
            binding = {name: request.query_params[name] for name in names}
            for name in ('artifact_id', 'generation', 'knowledge_base_id'):
                binding[name] = int(binding[name])
                if not 0 < binding[name] < 2**63:
                    raise ValueError
            if re.fullmatch('[a-f0-9]{64}', binding['source_sha256']) is None:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return Response({'detail': 'Invalid preview binding'}, status=400)
        if binding['knowledge_base_id'] != version.document.knowledge_base_id:
            return Response({'detail': 'Not found'}, status=404)
        if binding['source_sha256'] != version.sha256:
            return Response({'detail': 'Preview source changed'}, status=409)
    requested_snapshot = request.query_params.get('snapshot_sha256')
    if requested_snapshot is not None and re.fullmatch('[a-f0-9]{64}', requested_snapshot) is None:
        return Response({'detail': 'Invalid preview snapshot'}, status=400)
    from .storage import StorageError, object_path, sha256
    try:
        if sha256(version.object_key) != version.sha256:
            return Response({'detail': 'Source integrity failure'}, status=409)
    except (OSError, StorageError):
        return Response({'detail': 'Preview unavailable'}, status=503)
    result = {'id': version.pk, 'document_id': version.document_id,
              'knowledge_base_id': version.document.knowledge_base_id, 'source_sha256': version.sha256,
              'name': version.document.name, 'version': version.version,
              'status': version.status, 'size': version.size,
              'content_type': mimetypes.guess_type(version.document.name)[0]
              or 'application/octet-stream', 'preview_available': False}
    if version.status in {DocumentVersion.Status.WITHDRAWN,
                          DocumentVersion.Status.FAILED}:
        return Response(result)
    suffix = version.document.name.lower()
    focus = request.query_params.get('chunk')
    if suffix.endswith(('.txt', '.md')) and focus is None:
        try:
            path = object_path(version.object_key)
            with path.open('rb') as source:
                content = source.read(256 * 1024)
            result['text'] = content.decode('utf-8')
            result['truncated'] = path.stat().st_size > len(content)
            result['preview_available'] = True
        except (OSError, UnicodeDecodeError):
            return Response({'detail': 'Preview unavailable'}, status=503)
    elif suffix.endswith(('.docx', '.doc', '.xlsx', '.xls', '.txt', '.md')):
        # For files without page images, locate citations in current parsed text.
        # A citation names its chunk; the window then starts near it and marks it (like a PDF region).
        from ingestion.models import ContentChunk
        if focus is not None and not 0 < len(focus) <= 160:
            return Response({'detail': 'Invalid preview chunk'}, status=400)
        current = ContentChunk.objects.filter(version=version, is_current=True)
        rows = [(chunk, text.strip()) for chunk, text in current.order_by('ordinal', 'pk').values_list(
                'chunk_id', 'text').iterator(chunk_size=200) if (text or '').strip()]
        start = 0
        if focus is not None:
            index = next((i for i, row in enumerate(rows) if row[0] == focus), None)
            if index is None:
                return Response({'detail': 'Preview evidence changed'}, status=409)
            if suffix.endswith(('.xls', '.xlsx')):
                data = current.filter(chunk_id=focus).values_list('table_data', flat=True).first()
                rows[index] = (focus, _addressed_table_preview(data, rows[index][1]))
            # Keep up to half the budget before the cited passage for context.
            start, used = index, len(rows[index][1])
            while start > 0 and used + len(rows[start - 1][1]) + 2 <= OFFICE_PREVIEW_LIMIT // 2:
                start -= 1
                used += len(rows[start][1]) + 2
        segments, used = [], 0
        for chunk, text in rows[start:]:
            if segments and used + len(text) > OFFICE_PREVIEW_LIMIT:
                break
            segments.append({'chunk': chunk, 'text': text})
            used += len(text) + 2
        if segments:
            result['segments'] = segments
            result['text'] = '\n\n'.join(segment['text'] for segment in segments)
            result['truncated'] = start + len(segments) < len(rows)
            result['truncated_before'] = start > 0
            if focus is not None:
                result['focus_chunk'] = focus
            result['preview_available'] = True
    elif suffix.endswith('.pdf'):
        from ingestion.models import ContentChunk
        from ingestion.pdf_backend import validate_pdf_image_regions
        from ingestion.pdf_geometry import CROP_RENDER_VERSION, MEDIA_RENDER_VERSION
        artifacts = _preview_artifacts(request.user, version)
        if binding:
            artifacts = artifacts.filter(pk=binding['artifact_id'], task__generation=binding['generation'])
        artifact = artifacts.order_by('-pk').first()
        if artifact is None:
            return Response({'detail': 'Preview unavailable'}, status=409)
        try:
            snapshot = _preview_snapshot(version, artifact)
        except (TypeError, ValueError):
            return Response({'detail': 'Preview unavailable'}, status=409)
        if requested_snapshot is not None and requested_snapshot != snapshot:
            return Response({'detail': 'Preview snapshot changed'}, status=409)
        record = artifact.processing_record if artifact else {}
        if (artifact.render_version not in {'', MEDIA_RENDER_VERSION, CROP_RENDER_VERSION}
                or artifact.render_version != record.get('render_version', '')
                or artifact.parser_version != record.get('parser_version', artifact.parser_version)):
            return Response({'detail': 'Preview unavailable'}, status=409)
        pages = record.get('pages') if isinstance(record, dict) else None
        if not isinstance(pages, list):
            pages = []
        elif any(not isinstance(page, dict)
                 or type(page.get('page')) is not int
                 or page['page'] < 1 for page in pages):
            # A malformed parser record must never become a selectable page
            # frame or reach the rasterizer.  Keep the failure bounded and
            # explainable instead of turning a bad artifact into a 500.
            return Response({'detail': 'Preview unavailable'}, status=409)
        page_count = record.get('page_count', len(pages)) if isinstance(record, dict) else 0
        if (type(page_count) is not int or page_count < 1
                or page_count > getattr(settings, 'MCP_RAG_MAX_PDF_PAGES', 500)
                or page_count != len(pages)
                or len({page['page'] for page in pages}) != len(pages)
                or {page['page'] for page in pages} != set(range(1, page_count + 1))):
            return Response({'detail': 'Preview unavailable'}, status=409)
        try:
            validate_pdf_image_regions(record, version.pk, settings.MCP_RAG_MAX_PDF_PIXELS)
        except (ValueError, TypeError, KeyError, OverflowError):
            return Response({'detail': 'Preview unavailable'}, status=409)
        page_value = '1' if is_cover else request.query_params.get('page')
        bbox_value = request.query_params.get('bbox')
        if bbox_value is not None and artifact.render_version == CROP_RENDER_VERSION and not binding:
            return Response({'detail': 'Exact artifact binding is required for this coordinate frame'}, status=400)
        if bbox_value is not None and page_value is None:
            return Response({'detail': 'Page is required for bbox'}, status=400)
        selected_page = None
        if page_value is not None:
            try:
                page_number = int(page_value)
            except (TypeError, ValueError):
                return Response({'detail': 'Invalid page'}, status=400)
            if page_number < 1:
                return Response({'detail': 'Invalid page'}, status=400)
            selected_page = next((page for page in pages
                                  if page.get('page') == page_number), None)
            if selected_page is None:
                return Response({'detail': 'Page not found'}, status=404)
        focus = None
        if bbox_value is not None:
            try:
                focus = [float(value) for value in bbox_value.split(',')]
            except (TypeError, ValueError):
                return Response({'detail': 'Invalid bbox'}, status=400)
            if (len(focus) != 4 or not all(math.isfinite(value) for value in focus)
                    or not all(0 <= value <= 1 for value in focus)
                    or focus[0] >= focus[2] or focus[1] >= focus[3]):
                return Response({'detail': 'Invalid bbox'}, status=400)
        chunks = ContentChunk.objects.filter(version=version, parse_artifact=artifact)
        spans = []
        for chunk in chunks:
            if not isinstance(chunk.source_spans, list):
                return Response({'detail': 'Preview unavailable'}, status=409)
            for span in chunk.source_spans:
                if not isinstance(span, dict) or type(span.get('page')) is not int:
                    return Response({'detail': 'Preview unavailable'}, status=409)
                span_page = span['page']
                if span_page < 1 or span_page > page_count:
                    return Response({'detail': 'Preview unavailable'}, status=409)
                bbox = span.get('bbox')
                if bbox is not None:
                    if (not isinstance(bbox, list) or len(bbox) != 4
                            or not all(isinstance(value, (int, float))
                                       and math.isfinite(value) for value in bbox)
                            or not all(0 <= value <= 1 for value in bbox)
                            or bbox[0] >= bbox[2] or bbox[1] >= bbox[3]):
                        return Response({'detail': 'Preview unavailable'}, status=409)
                if not selected_page or span_page == selected_page['page']:
                    spans.append(span)
        result.update({
            'artifact': {'id': artifact.pk, 'generation': artifact.task.generation,
                         'parser_version': artifact.parser_version},
            'snapshot_sha256': snapshot,
            'image_regions_version': record.get('image_regions_version'),
            'coordinate_space': record.get('coordinate_space'),
            'render_version': artifact.render_version or MEDIA_RENDER_VERSION,
            'preview_available': bool(pages),
            'page_count': page_count,
            'pages': pages if selected_page is None else [selected_page],
            'source_spans': spans,
            'focus': ({'page': selected_page['page'], 'bbox': focus}
                      if selected_page and focus else None),
        })
        image_data = None
        if is_cover or request.query_params.get('representation') == 'image':
            if selected_page is None:
                return Response({'detail': 'Page is required'}, status=400)
            from django.http import HttpResponse
            from .pdf_preview import render_pdf_page
            try:
                if artifact.render_version == CROP_RENDER_VERSION:
                    image_data = render_pdf_page(version, selected_page['page'],
                        render_version=artifact.render_version, frame=selected_page['frame'],
                        **({'max_edge': 320} if is_cover else {}))
                else:
                    image_data = render_pdf_page(version, selected_page['page'],
                        **({'max_edge': 320} if is_cover else {}))
            except (ValueError, OSError, StorageError):
                return Response({'detail': 'Page rendering unavailable'}, status=409)
        # Rendering and serialization can take time. Re-read the same source,
        # artifact, quality and publication scope before releasing either form.
        fresh = (_content_versions(request.user).select_related('document__knowledge_base')
                 .filter(pk=version.pk, deletion_request__isnull=True).first())
        if fresh is None:
            return Response({'detail': 'Not found'}, status=404)
        current_artifact = _preview_artifacts(request.user, fresh).filter(pk=artifact.pk).first()
        try:
            unchanged = (current_artifact is not None and sha256(fresh.object_key) == fresh.sha256
                         and _preview_snapshot(fresh, current_artifact) == snapshot)
        except (OSError, StorageError, TypeError, ValueError):
            unchanged = False
        if not unchanged:
            return Response({'detail': 'Preview snapshot changed'}, status=409)
        if not _content_versions(request.user).filter(pk=version.pk, deletion_request__isnull=True).exists():
            return Response({'detail': 'Not found'}, status=404)
        if image_data is not None:
            response = HttpResponse(image_data, content_type='image/png')
            response['Cache-Control'] = 'private, no-store'
            response['X-Content-Type-Options'] = 'nosniff'
            response['X-MCP-Preview-Snapshot'] = snapshot
            if is_cover:
                response['X-MCP-Preview-Version'] = str(version.pk)
                response['X-MCP-Preview-Source'] = version.sha256
                response['X-MCP-Preview-Page'] = '1'
            return response
    # The source/metadata above may have been read from a lazy snapshot.  Do
    # one final authoritative check before returning any preview fields so a
    # revoke committed during serialization cannot disclose stale content.
    if not _content_versions(request.user).filter(pk=version.pk, deletion_request__isnull=True).exists():
        return Response({'detail': 'Not found'}, status=404)
    response = Response(result)
    response['Cache-Control'] = 'private, no-store'
    return response
