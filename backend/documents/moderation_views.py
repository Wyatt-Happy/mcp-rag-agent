"""Administrator-only logical-original moderation HTTP boundary."""
from functools import wraps

from django.db import DatabaseError
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from identity.administration import current_administrator
from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import Conflict
from .models import Document
from .moderation import moderate_document
from .workspace import _available, _subjects


def _uncached(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        try:
            response = view(request, *args, **kwargs)
        except DatabaseError:
            response = JsonResponse({'detail': 'Document moderation state unavailable'}, status=503)
        response['Cache-Control'] = 'no-store'
        return response
    return guarded


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
@_uncached
def document_moderation(request, pk):
    if request.method == 'GET':
        from .moderation_read_views import document_moderation_summary
        return document_moderation_summary(request, pk)
    if (not _available() or not _subjects(request.user).exists()
            or current_administrator(request.user) is None
            or KnowledgeBase.objects.filter(recovery_authorization_pending=True).exists()):
        return Response({'detail': 'Current administrator required'}, status=403)
    data = request.data
    if (not isinstance(data, dict)
            or set(data) != {'action', 'reason', 'expected_revision', 'idempotency_key'}
            or data['action'] not in ('block', 'unblock', 'delete')
            or type(data['expected_revision']) is not int or not 0 < data['expected_revision'] < 2**63
            or not isinstance(data['reason'], str) or not 0 < len(data['reason'].strip()) <= 500
            or not isinstance(data['idempotency_key'], str)
            or not 0 < len(data['idempotency_key'].strip()) <= 128):
        return Response({'detail': 'Invalid document moderation fields'}, status=400)
    try:
        result = moderate_document(request.user, pk, action=data['action'], reason=data['reason'],
            expected_revision=data['expected_revision'], idempotency_key=data['idempotency_key'])
    except PermissionError:
        return Response({'detail': 'Current administrator required'}, status=403)
    except Document.DoesNotExist:
        return Response({'detail': 'Document unavailable'}, status=404)
    except Conflict:
        return Response({'detail': 'Document moderation conflict'}, status=409)
    except ValueError:
        return Response({'detail': 'Invalid document moderation fields'}, status=400)
    return Response(result)
