"""HTTP adapters for existing workspace file actions and scoped state reads."""
from functools import wraps

from django.db import DatabaseError, transaction
from django.db.models import Exists, F, OuterRef, PositiveBigIntegerField, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.http import Http404
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from identity.administration import current_administrator
from knowledge_bases.authorization_query import _active_expiry
from knowledge_bases.services import Conflict
from .models import Document, GroupDocumentControl, GroupFile, GroupMembership, WorkspaceGroup
from .workspace import (_audit, _operator, _published, _with_personal_file_state,
    manageable_groups, remove_group_file, set_file_removed, set_group_file_disabled,
    set_group_file_hidden, set_question_exclusion, visible_file_versions)
from identity.display import user_label


def _boundary(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        try:
            response = view(request, *args, **kwargs)
        except PermissionError:
            response = Response({'detail': 'Workspace action not permitted'}, status=403)
        except Http404:
            response = Response({'detail': 'Workspace resource unavailable'}, status=404)
        except Conflict:
            response = Response({'detail': 'Workspace revision changed'}, status=409)
        except ValueError:
            response = Response({'detail': 'Invalid workspace action fields'}, status=400)
        except DatabaseError:
            response = Response({'detail': 'Workspace state unavailable'}, status=503)
        response['Cache-Control'] = 'no-store'
        return response
    return guarded


def _payload(data, required, optional=()):
    if (not isinstance(data, dict) or not required <= data.keys()
            or data.keys() - required - set(optional)):
        raise ValueError('Invalid workspace action fields')
    return data


def _revision(value, *, initial=False):
    if type(value) is not int or not (0 if initial else 1) <= value < 2**63:
        raise ValueError('Invalid workspace revision')
    return value


def _group(actor, group_id, *, manage=False, administrator_only=False):
    _operator(actor)
    administrator = current_administrator(actor) is not None
    if administrator_only and not administrator:
        raise PermissionError('Administrator required')
    if type(group_id) is not int or not 0 < group_id < 2**63:
        raise Http404
    manages = administrator or manageable_groups(actor).filter(pk=group_id).exists()
    if manage and not manages:
        # This check precedes all group-file lookups, including unknown IDs.
        raise PermissionError('Group management required')
    group = WorkspaceGroup.objects.select_for_update().filter(pk=group_id).first()
    if group is None:
        raise Http404
    if not manages and (not group.active or not GroupMembership.objects.filter(
            group=group, user_id=actor.pk, active=True).filter(_active_expiry()).exists()):
        raise Http404
    return group, manages, administrator


def _group_rows(group):
    controls = GroupDocumentControl.objects.filter(
        group_id=OuterRef('group_id'), document_id=OuterRef('version__document_id'))
    return GroupFile.objects.filter(group=group, active=True,
        version__document__workspace_deleted_at__isnull=True).select_related('version').annotate(
        current_admin_disabled=Exists(controls.filter(admin_disabled=True)),
        current_control_revision=Coalesce(Subquery(controls.values('revision')[:1]), Value(0),
            output_field=PositiveBigIntegerField()))


def _target(group, pk):
    if type(pk) is not int or not 0 < pk < 2**63:
        raise Http404
    row = _group_rows(group).select_for_update(of=('self',)).filter(pk=pk).first()
    if row is None:
        raise Http404
    return row


def _metadata(row, *, manages, administrator):
    actions = ['set_visibility', 'remove'] if manages else []
    if administrator:
        actions.append('set_administrative_control')
    return {'id': row.pk, 'document_id': row.version.document_id, 'version_id': row.version_id,
        'status': row.version.status, 'hidden': row.hidden,
        'admin_disabled': row.current_admin_disabled, 'revision': row.revision,
        'administrative_control_revision': row.current_control_revision, 'allowed_actions': actions,
        'shared_by': user_label(row.added_by),
        'shared_at': row.created_at.isoformat()}


def _personal_state(actor, document_id):
    row = _with_personal_file_state(Document.objects.filter(pk=document_id), actor,
        document_field='pk').values('personal_excluded', 'personal_removed', 'personal_revision').get()
    return {'document_id': document_id, 'excluded': row['personal_excluded'],
            'removed': row['personal_removed'], 'revision': row['personal_revision']}


@api_view(['GET', 'PUT'])
@permission_classes([IsAuthenticated])
@_boundary
@transaction.atomic
def conversation_preference(request, pk):
    _operator(request.user)
    if request.query_params:
        raise ValueError('Conversation preference has no query fields')
    if type(pk) is not int or not 0 < pk < 2**63:
        raise Http404
    if not visible_file_versions(request.user).filter(document_id=pk).exists():
        raise Http404
    if request.method == 'PUT':
        data = _payload(request.data, {'excluded', 'expected_revision'})
        if type(data['excluded']) is not bool:
            raise ValueError('Boolean conversation preference required')
        set_question_exclusion(request.user, pk, excluded=data['excluded'],
            expected_revision=_revision(data['expected_revision'], initial=True),
            reason='Updated personal conversation preference')
    state = _personal_state(request.user, pk)
    return Response({key: state[key] for key in ('document_id', 'excluded', 'revision')})


@api_view(['GET', 'PUT'])
@permission_classes([IsAuthenticated])
@_boundary
@transaction.atomic
def personal_file_state(request, pk):
    _operator(request.user)
    if request.query_params or request.method == 'GET' and request.data:
        raise ValueError('Personal file state has no scope fields')
    if type(pk) is not int or not 0 < pk < 2**63:
        raise Http404
    if not visible_file_versions(request.user).filter(document_id=pk).exists():
        raise Http404
    if request.method == 'PUT':
        data = _payload(request.data, {'removed', 'expected_revision'})
        if type(data['removed']) is not bool:
            raise ValueError('Boolean personal file state required')
        set_file_removed(request.user, pk, removed=data['removed'],
            expected_revision=_revision(data['expected_revision'], initial=True))
    return Response(_personal_state(request.user, pk))


@api_view(['POST'])
@permission_classes([IsAuthenticated])
@_boundary
def private_deletion(request, pk):
    from .private_deletion import delete_private_original
    from .models import Document
    if request.query_params:
        raise ValueError('Private deletion has no scope fields')
    data = _payload(request.data, {'expected_revision', 'idempotency_key'})
    try:
        result = delete_private_original(request.user, pk,
            expected_revision=data['expected_revision'], idempotency_key=data['idempotency_key'])
    except Document.DoesNotExist:
        raise Http404 from None
    except Conflict as error:
        if str(error) == 'shared_asset_requires_manager':
            return Response({'detail': 'Shared assets require group management',
                             'code': 'shared_asset_requires_manager'}, status=409)
        raise
    return Response(result)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
@_boundary
@transaction.atomic
def group_file_collection(request, group_id):
    view = request.query_params.get('view')
    if view not in {None, 'personal', 'manage'}:
        raise ValueError('Invalid group file view')
    fields = {'limit', 'offset', 'view'} if view is not None else {'limit', 'offset'}
    if view == 'personal':
        fields.add('removed')
    if request.query_params.keys() - fields:
        raise ValueError('Invalid group file filter')
    removed = request.query_params.get('removed', 'false')
    if removed not in {'true', 'false'}:
        raise ValueError('Invalid personal file filter')
    group, manages, administrator = _group(request.user, group_id, manage=view == 'manage')
    limit = int(request.query_params.get('limit', 50))
    offset = int(request.query_params.get('offset', 0))
    if not 1 <= limit <= 100 or not 0 <= offset <= 1_000_000:
        raise ValueError('Invalid group file pagination')
    query = _group_rows(group)
    if view == 'personal' or not manages:
        # A personal upload, another group, or an assignment cannot make this
        # group's hidden/disabled/expired source reappear in its own listing.
        members = GroupMembership.objects.filter(group_id=OuterRef('group_id'),
            user_id=request.user.pk, active=True,
            clearance__gte=OuterRef('version__document__knowledge_base__security_level')).filter(_active_expiry())
        query = query.filter(hidden=False, current_admin_disabled=False, group__active=True,
            version__document__sharing_allowed=True,
            group__sharing_clearance__gte=F('version__document__knowledge_base__security_level'),
            version_id__in=_published(visible_file_versions(request.user)).values('pk')).filter(
            _active_expiry()).filter(
            Q(origin='admin_assignment') | Q(origin='owner_share', version__source_upload__isnull=False))
        if not (view == 'personal' and administrator):
            query = query.filter(Exists(members))
    if view == 'personal':
        query = _with_personal_file_state(query, request.user,
            document_field='version__document_id').filter(personal_removed=removed == 'true')
    rows = list(query.select_related('version__document', 'added_by').order_by('pk')[offset:offset + limit + 1])
    if administrator and view != 'personal':
        _audit(request.user, 'manage_group_files', group=group, target_type='group', target_id=group.pk,
               revision=group.revision)
    results = [dict(_metadata(row, manages=manages if view != 'personal' else False,
                              administrator=administrator if view != 'personal' else False),
                    name=row.version.document.name)
               for row in rows[:limit]]
    if view == 'personal':
        for result, row in zip(results, rows):
            result.update(excluded=row.personal_excluded, removed=row.personal_removed,
                          personal_revision=row.personal_revision)
    return Response({'results': results, 'limit': limit, 'offset': offset, 'has_next': len(rows) > limit})


@api_view(['PUT'])
@permission_classes([IsAuthenticated])
@_boundary
@transaction.atomic
def group_file_visibility(request, group_id, pk):
    group, manages, administrator = _group(request.user, group_id, manage=True)
    data = _payload(request.data, {'hidden', 'expected_revision'})
    if type(data['hidden']) is not bool:
        raise ValueError('Boolean group visibility required')
    _target(group, pk)
    set_group_file_hidden(request.user, pk, hidden=data['hidden'],
        expected_revision=_revision(data['expected_revision']), reason='Updated group file visibility')
    return Response(_metadata(_group_rows(group).get(pk=pk), manages=manages, administrator=administrator))


@api_view(['PUT'])
@permission_classes([IsAuthenticated])
@_boundary
@transaction.atomic
def group_file_administrative_control(request, group_id, pk):
    group, manages, administrator = _group(request.user, group_id, manage=True, administrator_only=True)
    data = _payload(request.data, {'disabled', 'reason', 'expected_revision'})
    if type(data['disabled']) is not bool:
        raise ValueError('Boolean group administrative control required')
    _target(group, pk)
    set_group_file_disabled(request.user, pk, disabled=data['disabled'], reason=data['reason'],
        expected_revision=_revision(data['expected_revision'], initial=True))
    return Response(_metadata(_group_rows(group).get(pk=pk), manages=manages, administrator=administrator))


@api_view(['DELETE'])
@permission_classes([IsAuthenticated])
@_boundary
@transaction.atomic
def group_file_detail(request, group_id, pk):
    group, _, _ = _group(request.user, group_id, manage=True)
    data = _payload(request.data, {'expected_revision'}, optional=('reason',))
    _target(group, pk)
    remove_group_file(request.user, pk, expected_revision=_revision(data['expected_revision']),
        reason=data.get('reason', 'Removed group file'))
    return Response(status=204)
