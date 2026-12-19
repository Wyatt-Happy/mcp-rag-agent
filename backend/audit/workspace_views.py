"""Bounded administrator audit projection, never raw event details or secrets."""
from heapq import merge
from itertools import islice

from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_GET

from django.contrib.auth import get_user_model

from documents.models import (Document, DocumentVersion, FileAssignment, GroupFile, UploadSession,
                              WorkspaceEvent, WorkspaceGroup)
from documents.workspace import _audit
from documents.workspace_directory import _read_boundary
from identity.administration_views import require_workspace_administrator
from identity.models import IdentityChange, VoluntaryMFAEvent
from model_gateway.models import ModelConfiguration, ModelConfigurationEvent
from operations.models import BackupControlEvent
from identity.display import user_label


SOURCES = {'workspace': WorkspaceEvent, 'identity': IdentityChange,
           'model_configuration': ModelConfigurationEvent,
           'mfa': VoluntaryMFAEvent, 'backup': BackupControlEvent}
TARGETS = {'identity': ('user', 'subject_id'),
           'model_configuration': ('model_configuration', 'profile_id'),
           'mfa': ('user', 'user_id'),
           'backup': ('backup_configuration', 'configuration_id')}


def _parameters(request):
    fields = {'source', 'actor_id', 'action', 'target_type', 'target_id', 'result',
              'since', 'until', 'correlation', 'limit', 'offset'}
    params = request.GET
    if request.body or set(params) - fields or any(len(params.getlist(key)) != 1 for key in params):
        raise ValueError('Invalid audit filters')
    result = {}
    for key in ('source', 'action', 'target_type', 'result', 'correlation'):
        value = params.get(key, '')
        if len(value) > 200 or '\x00' in value:
            raise ValueError('Invalid audit filter')
        result[key] = value
    if result['source'] and result['source'] not in SOURCES:
        raise ValueError('Unknown audit source')
    for key, default, minimum, maximum in (
            ('limit', '30', 1, 100), ('offset', '0', 0, 1000000),
            ('actor_id', '', 1, 2**63 - 1), ('target_id', '', 1, 2**63 - 1)):
        value = params.get(key, default)
        if not value and key not in params and key in {'actor_id', 'target_id'}:
            result[key] = None
            continue
        if not value or not value.isascii() or not value.isdecimal() or len(value) > 19:
            raise ValueError('Invalid audit numeric filter')
        number = int(value)
        if not minimum <= number <= maximum:
            raise ValueError('Invalid audit numeric filter')
        result[key] = number
    for key in ('since', 'until'):
        value = params.get(key)
        parsed = parse_datetime(value) if isinstance(value, str) and len(value) <= 64 else None
        if value is not None and (parsed is None or timezone.is_naive(parsed)):
            raise ValueError('Audit timestamp requires timezone')
        result[key] = parsed
    if result['since'] and result['until'] and result['since'] > result['until']:
        raise ValueError('Invalid audit interval')
    return result


def _query(source, filters):
    query = SOURCES[source].objects.all()
    if filters['correlation']:
        # These existing tables record no cross-operation correlation field.
        return query.none()
    for key in ('actor_id',):
        if filters[key] is not None:
            query = query.filter(**{key: filters[key]})
    if filters['since']:
        query = query.filter(created_at__gte=filters['since'])
    if filters['until']:
        query = query.filter(created_at__lte=filters['until'])
    action_field = 'source' if source == 'identity' else 'action'
    if filters['action']:
        query = query.filter(**{action_field: filters['action']})
    if source == 'workspace':
        for key in ('target_type', 'result'):
            if filters[key]:
                query = query.filter(**{key: filters[key]})
        if filters['target_id'] is not None:
            query = query.filter(target_id=filters['target_id'])
    else:
        target_type, target_field = TARGETS[source]
        if filters['target_type'] and filters['target_type'] != target_type:
            return query.none()
        if filters['result']:
            if source != 'mfa' or filters['result'] not in {'succeeded', 'failed'}:
                return query.none()
            query = query.filter(successful=filters['result'] == 'succeeded')
        if filters['target_id'] is not None:
            query = query.filter(**{target_field: filters['target_id']})
    fields = ['pk', 'actor_id', 'identity_revision' if source == 'mfa' else 'revision', 'created_at', action_field]
    fields += ['target_type', 'target_id', 'result'] if source == 'workspace' else [TARGETS[source][1]]
    if source == 'mfa':
        fields.append('successful')
    return query.order_by('-created_at', '-pk').values(*fields)


def _project(source, row):
    return {'source': source, 'id': row['pk'], 'actor_id': row['actor_id'],
            'action': row['source'] if source == 'identity' else row['action'],
            'target_type': row['target_type'] if source == 'workspace' else TARGETS[source][0],
            'target_id': row['target_id'] if source == 'workspace' else row[TARGETS[source][1]],
            'result': row['result'] if source == 'workspace' else ('succeeded' if row['successful'] else 'failed') if source == 'mfa' else None,
            'revision': row['identity_revision' if source == 'mfa' else 'revision'], 'created_at': row['created_at'].isoformat(),
            'correlation': None}


def _page(filters):
    names = [filters['source']] if filters['source'] else list(SOURCES)
    end = filters['offset'] + filters['limit'] + 1
    # Bind each source in a separate generator; do not capture the loop variable.
    def stream(source):
        for row in _query(source, filters)[:end].iterator(chunk_size=200):
            yield _project(source, row)
    streams = [stream(source) for source in names]
    rows = list(islice(merge(*streams, key=lambda row: (
        parse_datetime(row['created_at']), row['source'], row['id']), reverse=True),
        filters['offset'], end))
    return {'results': rows[:filters['limit']], 'limit': filters['limit'],
            'offset': filters['offset'], 'has_next': len(rows) > filters['limit']}


def _user_name(user):
    return user_label(user)


def _names(rows):
    """Operator and target names for one page; read after the stable page check."""
    wanted = {}
    for row in rows:
        wanted.setdefault('user', set()).add(row['actor_id'])
        if row['target_id'] is not None:
            wanted.setdefault(row['target_type'], set()).add(row['target_id'])
    User = get_user_model()
    names = {('user', user.pk): _user_name(user) for user in User.objects.filter(
        pk__in=wanted.get('user', set()) - {None})}
    for kind in ('group', 'workspace_group'):
        names.update({(kind, pk): name for pk, name in WorkspaceGroup.objects.filter(
            pk__in=wanted.get(kind, ())).values_list('pk', 'name')})
    names.update({('document', pk): name for pk, name in Document.objects.filter(
        pk__in=wanted.get('document', ())).values_list('pk', 'name')})
    for kind, model, field in (('document_version', DocumentVersion, 'document__name'),
                               ('group_file', GroupFile, 'version__document__name'),
                               ('file_assignment', FileAssignment, 'version__document__name'),
                               ('upload_session', UploadSession, 'name'),
                               ('model_configuration', ModelConfiguration, 'label')):
        names.update({(kind, pk): name for pk, name in model.objects.filter(
            pk__in=wanted.get(kind, ())).values_list('pk', field)})
    for row in rows:
        row['actor_name'] = names.get(('user', row['actor_id']), '')
        row['target_name'] = names.get((row['target_type'], row['target_id']), '')


@_read_boundary
@require_GET
def management_logs(request):
    administrator = require_workspace_administrator(request.user)
    filters = _parameters(request)
    _audit(administrator, 'manage_logs', target_type='audit')
    result = _page(filters)
    require_workspace_administrator(request.user)
    if _page(filters) != result:
        raise PermissionError('Audit page changed during read')
    require_workspace_administrator(request.user)
    _names(result['results'])
    return JsonResponse(result)
