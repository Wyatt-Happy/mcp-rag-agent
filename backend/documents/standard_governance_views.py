"""Authenticated HTTP lifecycle for controlled standard records."""
from django.db import DatabaseError
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .governance import GovernanceConflict
from .standard_governance import (
    adoption_detail, adoption_history, decide_standard_adoption, decide_standard_revision,
    request_standard_adoption, request_standard_revision, revision_detail, revision_history,
)


def _response(operation, *, status=200):
    try:
        result = Response(operation(), status=status)
    except PermissionError:
        result = Response({'detail': 'Not found'}, status=404)
    except GovernanceConflict:
        result = Response({'detail': 'Standard governance source, scope or record changed'}, status=409)
    except (TypeError, ValueError):
        result = Response({'detail': 'Invalid standard governance request'}, status=400)
    except DatabaseError:
        result = Response({'detail': 'Standard governance unavailable'}, status=503)
    result['Cache-Control'] = 'no-store'
    return result


def _before(request):
    raw = request.query_params.get('before')
    if set(request.query_params) - {'before'}:
        raise ValueError('Unknown governance query fields')
    return int(raw) if raw is not None else None


def _decision_payload(request):
    payload = request.data
    if not isinstance(payload, dict) or set(payload) != {'expected_revision', 'reason'}:
        raise ValueError('Invalid decision fields')
    return payload


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def standard_governance_collection(request, pk):
    def operation():
        if request.method == 'GET':
            return revision_history(request.user, pk, before=_before(request))
        payload = request.data
        if not isinstance(payload, dict) or set(payload) != {'expected_revision', 'standard', 'reason'}:
            raise ValueError('Invalid standard proposal fields')
        record_id = request_standard_revision(request.user, pk, payload['expected_revision'],
                                             payload['standard'], payload['reason'])
        return revision_detail(request.user, record_id)
    return _response(operation, status=201 if request.method == 'POST' else 200)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def standard_governance_decision(request, pk, decision):
    def operation():
        payload = _decision_payload(request)
        record_id = decide_standard_revision(request.user, pk, decision, payload['expected_revision'], payload['reason'])
        return revision_detail(request.user, record_id)
    return _response(operation)


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def standard_adoption_collection(request, pk):
    def operation():
        if request.method == 'GET':
            return adoption_history(request.user, pk, before=_before(request))
        record_id = request_standard_adoption(request.user, pk, request.data)
        return adoption_detail(request.user, record_id)
    return _response(operation, status=201 if request.method == 'POST' else 200)


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def standard_adoption_decision(request, pk, decision):
    def operation():
        payload = _decision_payload(request)
        record_id = decide_standard_adoption(request.user, pk, decision, payload['expected_revision'], payload['reason'])
        return adoption_detail(request.user, record_id)
    return _response(operation)
