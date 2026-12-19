"""Uncached administrator application user deletion HTTP boundary."""
from functools import wraps

from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from knowledge_bases.services import Conflict
from .administration import current_administrator
from .user_deletion import DeletionUnavailable, delete_user


def _uncached_deletion(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        try:
            response = view(request, *args, **kwargs)
        except (DatabaseError, DeletionUnavailable):
            response = JsonResponse({'detail': 'User deletion unavailable'}, status=503)
        response['Cache-Control'] = 'no-store'
        return response
    return guarded


@_uncached_deletion
@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
def user_deletion(request, pk):
    if current_administrator(request.user) is None:
        return Response({'detail': 'Current administrator required'}, status=403)
    data = request.data
    if (not isinstance(data, dict)
            or set(data) != {'expected_revision', 'reason', 'idempotency_key'}
            or type(data['expected_revision']) is not int or not 0 < data['expected_revision'] < 2**63
            or not isinstance(data['reason'], str) or not 0 < len(data['reason'].strip()) <= 500
            or not isinstance(data['idempotency_key'], str)
            or not 0 < len(data['idempotency_key'].strip()) <= 128):
        return Response({'detail': 'Invalid user deletion fields'}, status=400)
    try:
        result = delete_user(request.user, pk, expected_revision=data['expected_revision'],
                             reason=data['reason'], idempotency_key=data['idempotency_key'])
    except PermissionError:
        return Response({'detail': 'User deletion is not permitted'}, status=403)
    except get_user_model().DoesNotExist:
        return Response({'detail': 'User unavailable'}, status=404)
    except Conflict:
        return Response({'detail': 'User deletion conflict'}, status=409)
    except ValueError:
        return Response({'detail': 'Invalid user deletion fields'}, status=400)
    return Response(result)
