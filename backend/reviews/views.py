from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import viewsets
from rest_framework.response import Response
from knowledge_bases.workspace_administration import (workflow_administrator,
    workflow_http_boundary, workflow_libraries)
from .models import ReviewTask
from .services import ReviewConflict, complete_review, retry_review
from .local_screening import screening_result


@method_decorator(never_cache, name='dispatch')
@method_decorator(workflow_http_boundary, name='dispatch')
class ReviewViewSet(viewsets.ViewSet):
    def list(self, request):
        if workflow_administrator(request.user) is not None:
            from documents.workspace import _audit
            _audit(request.user, 'manage_review_tasks', target_type='review_tasks')
        try:
            limit = int(request.query_params.get('limit', '20'))
            offset = int(request.query_params.get('offset', '0'))
            if not 1 <= limit <= 100 or not 0 <= offset <= 1_000_000:
                raise ValueError
            library_id = request.query_params.get('knowledge_base_id')
            if library_id is not None:
                library_id = int(library_id)
                if library_id < 1:
                    raise ValueError
            decision = request.query_params.get('decision')
            if decision and decision not in ReviewTask.Decision.values:
                raise ValueError
        except (TypeError, ValueError):
            return Response({'detail': 'Invalid review filters'}, status=400)
        tasks = ReviewTask.objects.select_related('version__document').filter(
            version__deletion_request__isnull=True,
            content_retired_at__isnull=True,
            version__document__knowledge_base_id__in=workflow_libraries(
                request.user, 'review').values('pk'))
        if library_id is not None:
            tasks = tasks.filter(version__document__knowledge_base_id=library_id)
        if decision:
            tasks = tasks.filter(decision=decision)
        page = list(tasks.order_by('-pk')[offset:offset + limit + 1])
        results = [{
            'id': t.pk,
            'version_id': t.version_id,
            'knowledge_base_id': t.version.document.knowledge_base_id,
            'kind': t.kind,
            'decision': t.decision,
            'status': t.decision,
            'model_name': t.model_name,
            'input_policy_version': t.input_policy_version,
            'revision': t.revision,
            'retry_count': t.retry_count,
            'retry_at': t.retry_at,
            'can_retry': t.decision == ReviewTask.Decision.DEFERRED,
            'local_screening': screening_result(t, request.user),
        } for t in page[:limit]]
        ids = [task.pk for task in page]
        if (tasks.filter(pk__in=ids).count() != len(ids)
                or (library_id is not None and not workflow_libraries(request.user, 'review').filter(
                    pk=library_id).exists())):
            return Response({'detail': 'Not found'}, status=404)
        return Response({'results': results, 'limit': limit, 'offset': offset,
                         'has_next': len(page) > limit})

    def update(self, request, pk=None):
        try:
            if not isinstance(request.data, dict):
                raise ValueError
            decision = request.data.get('decision')
            expected_revision = request.data.get('expected_revision')
            if decision == 'retry':
                task = retry_review(int(pk), request.user,
                                    expected_revision=expected_revision)
            else:
                task = complete_review(
                    int(pk), decision, request.user,
                    actual_cost_microunits=request.data.get('actual_cost_microunits'),
                    details=request.data.get('details', {}),
                    expected_revision=expected_revision)
            return Response({'id': task.pk, 'decision': task.decision,
                             'revision': task.revision, 'retry_at': task.retry_at,
                             'retry_count': task.retry_count})
        except ReviewConflict:
            return Response({'detail': 'Review revision or state changed'}, status=409)
        except ReviewTask.DoesNotExist:
            return Response({'detail': 'Not found'}, status=404)
        except (KeyError, TypeError, ValueError):
            return Response({'detail': 'Invalid review'}, status=400)
