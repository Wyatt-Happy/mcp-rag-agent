from rest_framework.response import Response
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from django.db.models import Q
from .models import ParseTask, ParseArtifact
from .publication import task_completion_immutable
from knowledge_bases.services import visible_to
from knowledge_bases.workspace_administration import (workflow_administrator,
    workflow_http_boundary, workflow_libraries)
from .services import (
    _authorized_task,
    _ordinary_parse_lifecycle_retained,
    cancel_parse,
    publish_parsed_version,
    retry_parse,
    review_parse_artifact,
)


@workflow_http_boundary
@api_view(['GET'])
@permission_classes([IsAuthenticated])
def task_list(request):
    """列出当前用户可见的解析任务，不通过任务编号探测他人资料。"""
    try:
        knowledge_base_id = request.query_params.get('knowledge_base_id')
        if knowledge_base_id is not None:
            knowledge_base_id = int(knowledge_base_id)
            if knowledge_base_id < 1:
                raise ValueError
    except (TypeError, ValueError):
        return Response({'detail': 'Invalid knowledge base'},
                        status=status.HTTP_400_BAD_REQUEST)

    administrator = workflow_administrator(request.user)
    if administrator is not None:
        from documents.workspace import _audit
        _audit(administrator, 'manage_parse_tasks', target_type='parse_tasks')
    review_kbs = workflow_libraries(request.user, 'review').values('pk')
    manage_kbs = workflow_libraries(request.user, 'manage').values('pk')
    upload_kbs = visible_to(request.user, 'upload').values('pk')
    queryset = ParseTask.objects.select_related(
        'version__document', 'parseartifact').filter(
        Q(version__document__knowledge_base_id__in=review_kbs)
        | Q(version__document__knowledge_base_id__in=manage_kbs)
        | Q(version__document__knowledge_base_id__in=upload_kbs,
           version__document__created_by_id=request.user.pk)
    )
    if knowledge_base_id is not None:
        queryset = queryset.filter(
            version__document__knowledge_base_id=knowledge_base_id)
    rows = []
    for task in queryset.order_by('-updated_at', '-pk')[:100]:
        artifact = getattr(task, 'parseartifact', None)
        lifecycle_retained = _ordinary_parse_lifecycle_retained(task)
        retry_ready = not lifecycle_retained and task.sandbox_status != ParseTask.SandboxStatus.RUNNING
        actions = []
        if (not lifecycle_retained and task.status not in {'done', 'failed', 'cancelled'}
                and not task_completion_immutable(task)):
            actions.append('cancel')
        if retry_ready and task.status == 'failed' and task.version.status != 'withdrawn':
            actions.append('retry')
        artifact_incomplete = bool(
            artifact and isinstance(artifact.processing_record, dict)
            and isinstance(artifact.processing_record.get('incomplete_pages'), list)
            and artifact.processing_record.get('incomplete_pages'))
        # Incomplete PDF/OCR artifacts are review records, but cannot be
        # approved or published as a whole.  Expose an explicit retry only to
        # a reviewer or the current sole admin. Retry stages a new generation
        # and preserves this artifact for audit.
        if (retry_ready and task.status == 'review' and artifact_incomplete
                and task.version.status != 'withdrawn'
                and (administrator is not None or (
                    task.version.document.created_by_id != request.user.pk
                    and not task.version.completed_uploads.filter(user=request.user).exists()))
                and workflow_libraries(request.user, 'review').filter(
                    pk=task.version.document.knowledge_base_id).exists()):
            actions.append('retry')
        if (artifact and task.status in {'review', 'done'}
                and not artifact_incomplete
                and (administrator is not None or (
                    task.version.document.created_by_id != request.user.pk
                    and not task.version.completed_uploads.filter(user=request.user).exists()))
                and (task.version.status == 'review' or (
                    task.version.status == 'searchable'
                    and not artifact.chunks.filter(is_current=True).exists()))
                and workflow_libraries(request.user, 'review').filter(
                    pk=task.version.document.knowledge_base_id).exists()):
            actions.append('review')
            if artifact.quality_status in {'ready', 'approved'}:
                actions.append('publish')
        from operations.resource_pressure import resource_pause_reason
        rows.append({
            'id': task.pk,
            'version_id': task.version_id,
            'knowledge_base_id': task.version.document.knowledge_base_id,
            'document_name': task.version.document.name,
            'status': task.status,
            'version_status': task.version.status,
            'actions': actions,
            'error_code': task.error_code,
            'pause_reason': resource_pause_reason('parse') if task.status == 'queued' else '',
            'config_version': task.config_version,
            'config_revision': task.config_revision,
            'config_digest': task.config_digest,
            'config_snapshot': task.config_snapshot,
            'updated_at': task.updated_at.isoformat(),
            'artifact': ({
                'id': artifact.pk,
                'quality_status': artifact.quality_status,
                'quality_flags': artifact.quality_flags,
                'review_notes': artifact.review_notes,
            } if artifact else None),
        })
    return Response({'results': rows})


@workflow_http_boundary
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def retry(request, pk):
    try:
        task = retry_parse(int(pk), request.user)
    except PermissionError:
        return Response({'detail': 'Task not found'}, status=status.HTTP_404_NOT_FOUND)
    except (TypeError, ValueError):
        return Response({'detail': 'Task cannot be retried'}, status=status.HTTP_409_CONFLICT)
    return Response({'id': task.pk, 'status': task.status})


@workflow_http_boundary
@api_view(['GET', 'DELETE'])
@permission_classes([IsAuthenticated])
def task_detail(request, pk):
    try:
        task = _authorized_task(request.user, int(pk), for_update=False)
    except PermissionError:
        return Response({'detail': 'Task not found'}, status=status.HTTP_404_NOT_FOUND)
    if request.method == 'DELETE':
        try:
            cancel_parse(request.user, int(pk))
        except PermissionError:
            return Response({'detail': 'Task not found'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as error:
            return Response({'detail': str(error)}, status=status.HTTP_409_CONFLICT)
        return Response({'id': task.pk, 'status': ParseTask.Status.CANCELLED})
    if workflow_administrator(request.user) is not None:
        from documents.workspace import _audit
        _audit(request.user, 'manage_parse_task', version=task.version,
               target_type='parse_task', target_id=task.pk, revision=task.generation)
    artifact = ParseArtifact.objects.filter(task=task).first()
    return Response({'id': task.pk, 'version_id': task.version_id,
                     'status': task.status, 'error_code': task.error_code,
                     'config_version': task.config_version,
                     'config_revision': task.config_revision,
                     'config_digest': task.config_digest,
                     'config_snapshot': task.config_snapshot,
                     'artifact': ({'quality_status': artifact.quality_status,
                                   'quality_flags': artifact.quality_flags}
                                  if artifact else None)})


@workflow_http_boundary
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def publish(request, pk):
    try:
        version = publish_parsed_version(request.user, int(pk))
    except PermissionError:
        return Response({'detail': 'Task not found'}, status=status.HTTP_404_NOT_FOUND)
    except ValueError as error:
        return Response({'detail': str(error)}, status=status.HTTP_409_CONFLICT)
    return Response({'id': version.pk, 'status': version.status})


@workflow_http_boundary
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def review(request, pk):
    try:
        artifact = review_parse_artifact(
            request.user, int(pk), approved=request.data.get('approved'),
            notes=request.data.get('notes', ''))
    except PermissionError:
        return Response({'detail': 'Task not found'}, status=status.HTTP_404_NOT_FOUND)
    except ValueError as error:
        return Response({'detail': str(error)}, status=status.HTTP_409_CONFLICT)
    return Response({'task_id': artifact.task_id, 'quality_status': artifact.quality_status})
