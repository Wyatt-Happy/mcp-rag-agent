from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view
from rest_framework.response import Response

from knowledge_bases.services import visible_to
from .candidates import (CandidateConflict, guard_graph_governance, review_candidate,
                         serialize_candidate, submit_candidate, visible_candidates)
from .models import GraphCandidate


@never_cache
@api_view(['GET', 'POST'])
def candidate_collection(request):
    try:
        guard_graph_governance(request.user)
        if request.method == 'POST':
            candidate, created = submit_candidate(request.user, request.data, request.headers.get('Idempotency-Key'))
            candidate = visible_candidates(request.user, candidate.knowledge_base_id).get(pk=candidate.pk)
            payload = serialize_candidate(request.user, candidate)
            if not visible_candidates(request.user, candidate.knowledge_base_id).filter(pk=candidate.pk).exists():
                raise GraphCandidate.DoesNotExist
            return Response(payload, status=201 if created else 200)
        library_id = int(request.query_params.get('knowledge_base_id', ''))
        limit = int(request.query_params.get('limit', 20)); offset = int(request.query_params.get('offset', 0))
        if not 0 < library_id < 2**63 or not 1 <= limit <= 100 or not 0 <= offset <= 1_000_000:
            raise ValueError
        if not visible_to(request.user, 'read').filter(pk=library_id).exists():
            raise GraphCandidate.DoesNotExist
        query = visible_candidates(request.user, library_id)
        page = list(query.order_by('-pk')[offset:offset + limit + 1])
        results = [serialize_candidate(request.user, candidate) for candidate in page[:limit]]
        if (not visible_to(request.user, 'read').filter(pk=library_id).exists()
                or query.filter(pk__in=[candidate.pk for candidate in page]).count() != len(page)):
            raise GraphCandidate.DoesNotExist
        return Response({'results': results, 'limit': limit, 'offset': offset, 'has_next': len(page) > limit})
    except NotImplementedError as error:
        return Response({'detail': str(error)}, status=503)
    except (GraphCandidate.DoesNotExist, PermissionError):
        return Response({'detail': 'Not found'}, status=404)
    except CandidateConflict:
        return Response({'detail': 'Candidate conflicts with source, revision or prior submission'}, status=409)
    except (TypeError, ValueError, KeyError):
        return Response({'detail': 'Invalid candidate'}, status=400)


@never_cache
@api_view(['POST'])
def candidate_review(request, pk):
    try:
        guard_graph_governance(request.user)
        if not isinstance(request.data, dict) or set(request.data) != {'decision', 'expected_revision', 'notes'}:
            raise ValueError
        candidate = review_candidate(request.user, pk, **request.data)
        query = visible_candidates(request.user, candidate.knowledge_base_id)
        payload = serialize_candidate(request.user, query.get(pk=candidate.pk))
        if not query.filter(pk=candidate.pk).exists():
            raise GraphCandidate.DoesNotExist
        return Response(payload)
    except NotImplementedError as error:
        return Response({'detail': str(error)}, status=503)
    except (GraphCandidate.DoesNotExist, PermissionError):
        return Response({'detail': 'Not found'}, status=404)
    except CandidateConflict:
        return Response({'detail': 'Candidate source, revision or decision changed'}, status=409)
    except (TypeError, ValueError, KeyError):
        return Response({'detail': 'Invalid review'}, status=400)
