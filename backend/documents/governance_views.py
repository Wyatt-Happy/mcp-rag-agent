"""Scope-limited retention metadata and optimistic management endpoint."""
from functools import wraps

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError
from django.db.models import Q
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from identity.mfa import managed_session_allowed
from identity.models import IdentityState, ManagedLocalIdentity
from knowledge_bases.services import visible_to
from .governance import GovernanceConflict, set_retention_policy
from .models import DocumentVersion


def _uncached_governance(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        try:
            response = view(request, *args, **kwargs)
        except DatabaseError:
            response = JsonResponse({'detail': 'Governance state unavailable'}, status=503)
        response['Cache-Control'] = 'no-store'
        return response
    return guarded


def _deletion_actor_current(actor):
    if (not isinstance(actor, get_user_model()) or settings.MCP_RAG_RECOVERY_LOCK
            or any(type(value) is not int or not 0 < value < 2**63 for value in (
                actor.pk, getattr(actor, '_identity_revision', None), getattr(actor, '_mfa_revision', None)))):
        return False
    return (IdentityState.objects.filter(user_id=actor.pk, user__is_active=True,
                                        revision=actor._identity_revision).exists()
            and ManagedLocalIdentity.objects.filter(user_id=actor.pk, revision=actor._mfa_revision).exists()
            and managed_session_allowed(actor.pk, actor._mfa_revision))


def _governable_version(actor, version_id, library_id):
    version = DocumentVersion.objects.select_related('document').filter(
        Q(document__knowledge_base_id__in=visible_to(actor, 'manage').values('pk'))
        | Q(document__knowledge_base_id__in=visible_to(actor, 'manage_acl').values('pk')))
    if library_id is not None:
        version = version.filter(document__knowledge_base_id=library_id)
    return version.filter(pk=version_id).first()


def _governance_metadata(actor, version):
    return {
        'version_id': version.pk, 'knowledge_base_id': version.document.knowledge_base_id,
        'governance_revision': version.governance_revision,
        'retention_until': version.retention_until.isoformat() if version.retention_until else None,
        'legal_hold': version.legal_hold, 'legal_hold_reason': version.legal_hold_reason,
        'legal_hold_set_by': version.legal_hold_set_by_id,
        'legal_hold_set_at': version.legal_hold_set_at.isoformat() if version.legal_hold_set_at else None,
        'governance_locked': getattr(getattr(version, 'deletion_request', None), 'status', None) == 'core_purged',
        # This is only a UI capability hint; it must still carry the current
        # managed identity/MFA fence used by the write service.
        'can_change_legal_hold': _deletion_actor_current(actor)
            and visible_to(actor, 'manage_acl').filter(pk=version.document.knowledge_base_id).exists(),
        'can_request_deletion': _deletion_actor_current(actor)
            and visible_to(actor, 'manage').filter(pk=version.document.knowledge_base_id).exists(),
    }


def _deletion_metadata(actor, version, record):
    permitted = (_deletion_actor_current(actor)
                 and visible_to(actor, 'manage').filter(pk=version.document.knowledge_base_id).exists())
    held = version.legal_hold or version.retention_until is not None and version.retention_until > timezone.now()
    return {
        'id': record.pk, 'version_id': version.pk,
        'knowledge_base_id': version.document.knowledge_base_id,
        'status': record.status, 'requested_revision': record.requested_revision,
        'governance_revision': version.governance_revision,
        'can_reapprove': permitted and not held and version.status == 'withdrawn'
            and record.status in {'pending', 'blocked'} and version.governance_revision > record.requested_revision,
        'blocked_reason': record.blocked_reason, 'remaining_asset_groups': record.remaining_asset_groups,
        'core_purged_at': record.core_purged_at.isoformat() if record.core_purged_at else None,
    }


@_uncached_governance
@api_view(['GET', 'PUT'])
@permission_classes([IsAuthenticated])
def version_governance(request, pk):
    try:
        library_id = request.query_params.get('knowledge_base_id')
        library_id = int(library_id) if library_id is not None else None
        if library_id is not None and library_id < 1:
            raise ValueError
    except (TypeError, ValueError):
        return Response({'detail': 'Invalid governance scope'}, status=400)
    version = _governable_version(request.user, pk, library_id)
    if version is None:
        return Response({'detail': 'Not found'}, status=404)
    if request.method == 'PUT':
        try:
            payload = request.data
            if not isinstance(payload, dict) or set(payload) != {'expected_revision', 'retention_until', 'legal_hold', 'reason'}:
                raise ValueError
            expiry = payload['retention_until']
            if expiry is not None:
                if not isinstance(expiry, str):
                    raise ValueError
                expiry = parse_datetime(expiry)
                if expiry is None or not timezone.is_aware(expiry):
                    raise ValueError
            set_retention_policy(request.user, pk, payload['expected_revision'], retention_until=expiry,
                                 legal_hold=payload['legal_hold'], reason=payload['reason'])
        except (TypeError, ValueError):
            return Response({'detail': 'Invalid governance update'}, status=400)
        except GovernanceConflict:
            return Response({'detail': 'Governance revision changed'}, status=409)
        except PermissionDenied:
            return Response({'detail': 'Governance update is not permitted'}, status=403)
        except DocumentVersion.DoesNotExist:
            return Response({'detail': 'Not found'}, status=404)
    # Re-read scope and revision after a mutation; no stale response after revoke.
    version = _governable_version(request.user, pk, library_id)
    if version is None:
        return Response({'detail': 'Not found'}, status=404)
    response = Response(_governance_metadata(request.user, version))
    response['Cache-Control'] = 'no-store'
    return response


@_uncached_governance
@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
def version_deletion(request, pk):
    from .deletion import request_version_deletion
    from .governance import RetentionBlocked
    from .models import DocumentDeletion
    try:
        library_id = request.query_params.get('knowledge_base_id')
        library_id = int(library_id) if library_id is not None else None
        if library_id is not None and library_id < 1:
            raise ValueError
    except (TypeError, ValueError):
        return Response({'detail': 'Invalid deletion scope'}, status=400)
    version = _governable_version(request.user, pk, library_id)
    if version is None:
        return Response({'detail': 'Not found'}, status=404)
    if request.method == 'POST':
        if not visible_to(request.user, 'manage').filter(pk=version.document.knowledge_base_id).exists():
            return Response({'detail': 'Not found'}, status=404)
        try:
            payload = request.data
            if not isinstance(payload, dict) or set(payload) != {'expected_revision', 'reason'}:
                raise ValueError
            record = request_version_deletion(request.user, pk, payload['expected_revision'], payload['reason'])
        except (TypeError, ValueError):
            return Response({'detail': 'Invalid deletion request'}, status=400)
        except (GovernanceConflict, RetentionBlocked):
            return Response({'detail': 'Deletion blocked by governance'}, status=409)
        except (PermissionDenied, DocumentVersion.DoesNotExist):
            return Response({'detail': 'Not found'}, status=404)
    else:
        record = DocumentDeletion.objects.filter(version=version).first()
    version = _governable_version(request.user, pk, library_id)
    if version is None:
        return Response({'detail': 'Not found'}, status=404)
    record = (DocumentDeletion.objects.filter(pk=record.pk, version=version).first() if record is not None
              else DocumentDeletion.objects.filter(version=version).first())
    if record is None:
        if request.method == 'GET':
            return Response({'version_id': version.pk, 'knowledge_base_id': version.document.knowledge_base_id,
                             'governance_revision': version.governance_revision, 'deletion': None})
        return Response({'detail': 'Not found'}, status=404)
    response = Response(_deletion_metadata(request.user, version, record),
                        status=202 if request.method == 'POST' and record.status == 'pending' else 200)
    response['Cache-Control'] = 'no-store'
    return response


@_uncached_governance
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def version_deletion_reapproval(request, pk):
    from .deletion import reapprove_version_deletion
    from .governance import RetentionBlocked
    from .models import DocumentDeletion
    try:
        library_id = request.query_params.get('knowledge_base_id')
        library_id = int(library_id) if library_id is not None else None
        if library_id is not None and library_id < 1:
            raise ValueError
    except (TypeError, ValueError):
        return Response({'detail': 'Invalid deletion scope'}, status=400)
    version = _governable_version(request.user, pk, library_id)
    if version is None or not visible_to(request.user, 'manage').filter(
            pk=version.document.knowledge_base_id).exists():
        return Response({'detail': 'Not found'}, status=404)
    record = DocumentDeletion.objects.filter(version=version).first()
    if record is None:
        return Response({'detail': 'Not found'}, status=404)
    try:
        payload = request.data
        if not isinstance(payload, dict) or set(payload) != {'expected_revision', 'expected_deletion_revision', 'reason'}:
            raise ValueError
        record = reapprove_version_deletion(request.user, record.pk, payload['expected_revision'],
            payload['expected_deletion_revision'], payload['reason'])
    except (TypeError, ValueError):
        return Response({'detail': 'Invalid deletion reapproval'}, status=400)
    except (GovernanceConflict, RetentionBlocked):
        return Response({'detail': 'Deletion blocked by governance'}, status=409)
    except (PermissionDenied, DocumentVersion.DoesNotExist, DocumentDeletion.DoesNotExist):
        return Response({'detail': 'Not found'}, status=404)
    version = _governable_version(request.user, pk, library_id)
    if version is None:
        return Response({'detail': 'Not found'}, status=404)
    record = DocumentDeletion.objects.filter(pk=record.pk, version=version).first()
    if record is None:
        return Response({'detail': 'Not found'}, status=404)
    response = Response(_deletion_metadata(request.user, version, record),
                        status=202 if record.status == 'pending' else 200)
    response['Cache-Control'] = 'no-store'
    return response
