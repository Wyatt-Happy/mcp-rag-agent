from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view
from rest_framework.response import Response

from knowledge_bases.services import visible_to
from .feedback import review_feedback, serialize_feedback, submit_feedback, visible_feedback
from .models import EvidenceFeedback
from .services import ReviewConflict


def _feedback_payload(user, feedback):
    payload = serialize_feedback(feedback)
    payload['policy_current'] = visible_to(user, 'read').filter(
        pk=feedback.chunk.version.document.knowledge_base_id, policy_version=feedback.policy_version).exists()
    payload['can_review'] = bool(feedback.status == EvidenceFeedback.Status.PENDING
        and payload['policy_current']
        and feedback.submitted_by_id != user.pk and visible_to(user, 'review').filter(
            pk=feedback.chunk.version.document.knowledge_base_id).exists())
    return payload


@never_cache
@api_view(['GET', 'POST'])
def feedback_collection(request):
    try:
        if request.method == 'POST':
            if not isinstance(request.data, dict) or set(request.data) != {
                    'knowledge_base_id', 'chunk_id', 'category', 'notes'}:
                raise ValueError
            feedback, created = submit_feedback(request.user,
                library_id=request.data['knowledge_base_id'], chunk_id=request.data['chunk_id'],
                category=request.data['category'], notes=request.data['notes'],
                submission_key=request.headers.get('Idempotency-Key'))
            query = visible_feedback(request.user, request.data['knowledge_base_id'])
            feedback = query.get(pk=feedback.pk)
            payload = _feedback_payload(request.user, feedback)
            if not query.filter(pk=feedback.pk).exists():
                raise EvidenceFeedback.DoesNotExist
            return Response(payload, status=201 if created else 200)
        library_id = int(request.query_params.get('knowledge_base_id', ''))
        limit = int(request.query_params.get('limit', 20))
        offset = int(request.query_params.get('offset', 0))
        if not 0 < library_id < 2**63 or not 1 <= limit <= 100 or not 0 <= offset <= 1_000_000:
            raise ValueError
        if not visible_to(request.user, 'read').filter(pk=library_id).exists():
            raise EvidenceFeedback.DoesNotExist
        query = visible_feedback(request.user, library_id)
        page = list(query.order_by('-created_at', '-pk')[offset:offset + limit + 1])
        results = [_feedback_payload(request.user, feedback) for feedback in page[:limit]]
        ids = [feedback.pk for feedback in page]
        if (not visible_to(request.user, 'read').filter(pk=library_id).exists()
                or query.filter(pk__in=ids).count() != len(ids)):
            raise EvidenceFeedback.DoesNotExist
        return Response({'results': results, 'limit': limit, 'offset': offset, 'has_next': len(page) > limit})
    except EvidenceFeedback.DoesNotExist:
        return Response({'detail': 'Not found'}, status=404)
    except ReviewConflict:
        return Response({'detail': 'Feedback conflicts with an existing submission or quota'}, status=409)
    except (KeyError, TypeError, ValueError):
        return Response({'detail': 'Invalid feedback'}, status=400)


@never_cache
@api_view(['POST'])
def feedback_review(request, pk):
    try:
        if not isinstance(request.data, dict) or set(request.data) != {'decision', 'expected_revision', 'notes'}:
            raise ValueError
        feedback = review_feedback(request.user, pk, decision=request.data['decision'],
            expected_revision=request.data['expected_revision'], notes=request.data['notes'])
        query = visible_feedback(request.user, feedback.chunk.version.document.knowledge_base_id)
        payload = _feedback_payload(request.user, query.get(pk=feedback.pk))
        if not query.filter(pk=feedback.pk).exists():
            raise EvidenceFeedback.DoesNotExist
        return Response(payload)
    except EvidenceFeedback.DoesNotExist:
        return Response({'detail': 'Not found'}, status=404)
    except ReviewConflict:
        return Response({'detail': 'Feedback revision changed'}, status=409)
    except (KeyError, TypeError, ValueError):
        return Response({'detail': 'Invalid feedback review'}, status=400)
