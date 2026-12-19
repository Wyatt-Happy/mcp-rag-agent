"""Bounded invitation and membership request HTTP transport."""
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from knowledge_bases.services import Conflict
from .group_request_views import _payload, _uncached
from .group_membership_requests import (issue_group_invitation, request_group_membership,
                                         revoke_group_invitation)


def invitation_metadata(row):
    return {'id': row.pk, 'group_id': row.group_id, 'revision': row.revision,
            'expires_at': row.expires_at.isoformat(), 'max_uses': row.max_uses,
            'uses': row.uses, 'revoked': row.revoked}


@_uncached
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def invitation_collection(request, pk):
    try:
        data = _payload(request.data, {'expected_revision'}, {'expires_at', 'max_uses'})
        expiry = data.get('expires_at')
        if expiry is not None:
            if not isinstance(expiry, str):
                raise ValueError
            expiry = parse_datetime(expiry)
            if expiry is None or not timezone.is_aware(expiry):
                raise ValueError
        row, token = issue_group_invitation(request.user, pk, expected_revision=data['expected_revision'],
                                            expires_at=expiry, max_uses=data.get('max_uses', 1))
    except (TypeError, ValueError):
        return Response({'detail': 'Invalid group invitation'}, status=400)
    except PermissionError:
        return Response({'detail': 'Group invitation is not permitted'}, status=403)
    except Conflict:
        return Response({'detail': 'Group revision changed'}, status=409)
    return Response({**invitation_metadata(row), 'invitation_token': token}, status=201)


@_uncached
@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
def invitation_detail(request, pk, invitation_id):
    try:
        data = _payload(request.data, {'expected_revision'}, {'reason'})
        row = revoke_group_invitation(request.user, pk, invitation_id,
                                      expected_revision=data['expected_revision'], reason=data.get('reason', ''))
    except (TypeError, ValueError):
        return Response({'detail': 'Invalid invitation revocation'}, status=400)
    except PermissionError:
        return Response({'detail': 'Invitation revocation is not permitted'}, status=403)
    except Conflict:
        return Response({'detail': 'Invitation revision changed'}, status=409)
    return Response(invitation_metadata(row))


@_uncached
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def membership_request(request, pk, kind):
    try:
        optional = {'reason', 'invitation_token'} if kind == 'join' else {'reason'}
        data = _payload(request.data, {'idempotency_key'}, optional)
        row = request_group_membership(request.user, pk, kind=kind,
            idempotency_key=data['idempotency_key'], invitation_token=data.get('invitation_token'),
            reason=data.get('reason', ''))
    except (TypeError, ValueError):
        return Response({'detail': 'Invalid membership request'}, status=400)
    except PermissionError:
        return Response({'detail': 'Membership request is not permitted'}, status=403)
    except Conflict:
        return Response({'detail': 'Membership request changed'}, status=409)
    from .group_request_views import _membership_metadata
    return Response(_membership_metadata(row, request.user), status=202)
