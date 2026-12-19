"""Explicit ordinary contribution of the caller's original uploaded versions."""
from django.db import transaction
from django.db.models import Exists, F, OuterRef
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from identity.group_creation import group_creation_capability
from knowledge_bases.authorization_query import _active_expiry
from .group_read_views import _group_read_boundary, _group_signature, _readable_group
from .models import GroupFile, GroupMembership, WorkspaceGroup
from .workspace import _known_uploads, _published, share_file, visible_file_versions
from .workspace_directory import _admit, _parameters, _read_boundary
from .workspace_views import _boundary, _payload, _revision, group_file_collection


def _creation_candidate_rows(actor, *, q, limit, offset):
    versions = _published(_known_uploads(visible_file_versions(actor))).filter(
        source_upload__user_id=actor.pk, document__sharing_allowed=True,
        source_clearance__gte=F('document__knowledge_base__security_level'),
        document__knowledge_base__security_level__lte=0)
    if q:
        versions = versions.filter(document__name__icontains=q)
    return list(versions.order_by('pk').values(
        'document_id', version_id=F('pk'), name=F('document__name'))[offset:offset + limit + 1])


@_read_boundary
@require_GET
def group_creation_candidates(request):
    actor = request.user
    _admit(actor)
    capability = group_creation_capability(actor)
    if not capability['can_create_group']:
        raise PermissionError('Group creation qualification required')
    parameters = _parameters(request)
    rows = _creation_candidate_rows(actor, **parameters)
    limit, offset = parameters['limit'], parameters['offset']
    response = JsonResponse({'results': rows[:limit], 'limit': limit,
                             'offset': offset, 'has_next': len(rows) > limit})
    _admit(actor)
    if _creation_candidate_rows(actor, **parameters) != rows:
        raise PermissionError('Creation candidates changed during read')
    if group_creation_capability(actor) != capability:
        raise PermissionError('Creation qualification changed during read')
    _admit(actor)
    return response


def _candidate_rows(actor, group, *, q, limit, offset):
    versions = _known_uploads(_published(visible_file_versions(actor))).filter(
        source_upload__user_id=actor.pk, document__sharing_allowed=True,
        source_clearance__gte=F('document__knowledge_base__security_level'),
        document__knowledge_base__security_level__lte=group.sharing_clearance)
    if group.creator_id != actor.pk:
        membership = GroupMembership.objects.filter(
            group=group, user_id=actor.pk, active=True,
            clearance__gte=OuterRef('document__knowledge_base__security_level')).filter(_active_expiry())
        versions = versions.filter(Exists(membership))
    # The existing service treats every active relation as a duplicate,
    # including hidden or expired ones; listing it cannot make POST succeed.
    existing = GroupFile.objects.filter(group=group, version_id=OuterRef('pk'), active=True)
    versions = versions.filter(~Exists(existing))
    if q:
        versions = versions.filter(document__name__icontains=q)
    return list(versions.order_by('pk').values(
        'document_id', version_id=F('pk'), name=F('document__name'))[offset:offset + limit + 1])


@_group_read_boundary
@require_GET
def group_share_candidates(request, group_id):
    actor = request.user
    _admit(actor)
    parameters = _parameters(request)
    group = _readable_group(actor, group_id)
    rows = _candidate_rows(actor, group, **parameters)
    limit, offset = parameters['limit'], parameters['offset']
    response = JsonResponse({'results': rows[:limit], 'limit': limit,
                             'offset': offset, 'has_next': len(rows) > limit})
    _admit(actor)
    current = _readable_group(actor, group_id)
    if (_group_signature(current) != _group_signature(group)
            or current.sharing_clearance != group.sharing_clearance
            or _candidate_rows(actor, current, **parameters) != rows):
        raise PermissionError('Share candidates changed during read')
    _admit(actor)
    final = _readable_group(actor, group_id)
    if (_group_signature(final) != _group_signature(group)
            or final.sharing_clearance != group.sharing_clearance):
        raise PermissionError('Group changed during read')
    return response


@_read_boundary
@api_view(['POST'])
@permission_classes([IsAuthenticated])
@_boundary
@transaction.atomic
def share_file_post(request, group_id):
    _admit(request.user)
    if request.query_params:
        raise ValueError('Sharing has no query fields')
    data = _payload(request.data, {'version_id', 'expected_revision', 'reason'})
    version_id = _revision(data['version_id'])
    revision = _revision(data['expected_revision'])
    row = share_file(request.user, group_id, version_id,
        expected_revision=revision, reason=data['reason'], owner_only=True)
    group_revision = WorkspaceGroup.objects.values_list('revision', flat=True).get(pk=group_id)
    return Response({'group_id': group_id, 'group_revision': group_revision,
                     'file': {'id': row.pk, 'document_id': row.version.document_id,
                              'version_id': row.version_id, 'name': row.version.document.name,
                              'revision': row.revision}}, status=201)


def group_files(request, group_id):
    if request.method == 'POST':
        return share_file_post(request, group_id)
    return group_file_collection(request, group_id)
