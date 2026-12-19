"""Signed restrictive replay from authoritative audit/outbox rows.

This journal covers library revoke/deny and document withdrawal/deletion only.
It never releases recovery fences or claims all identity/content deltas are known.
"""
import hashlib
import json
from uuid import UUID, uuid4

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from documents.models import DocumentEvent, DocumentVersion
from knowledge_bases.models import AccessChange, AccessGrant, ActionGrant, KnowledgeBase
from knowledge_bases.recovery import recovery_operator
from knowledge_bases.services import Conflict
from .recovery_gate import recovery_locked


_SALT = 'mcp-rag.recovery-restrictions/v2'
_LIMIT = 1000


def _key():
    key = settings.MCP_RAG_RECOVERY_SIGNING_KEY
    if not isinstance(key, str) or len(key.encode()) < 32 or key == settings.SECRET_KEY:
        raise ValueError('A separate recovery signing key of at least 32 bytes is required')
    return key


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True,
                                    separators=(',', ':')).encode()).hexdigest()


def _scope(library):
    return _digest([library.pk, library.name, library.project_id, library.project.name,
                    library.project.organization_id, library.project.organization.name])


def _identity(user):
    return _digest([user.pk, user.username, user.date_joined.isoformat()])


def _source(version):
    return _digest([version.pk, version.document_id, version.version, version.sha256,
                    version.size, version.object_key, version.created_at.isoformat()])


def _checked_plan(plan):
    fields = {'execution_id', 'library_id', 'manifest_sha256', 'scope', 'access_start',
              'access_target', 'event_start', 'event_target', 'plan_sha256'}
    if not isinstance(plan, dict) or set(plan) != fields:
        raise ValueError('Invalid recovery execution plan')
    try:
        if str(UUID(plan['execution_id'])) != plan['execution_id']:
            raise ValueError('Noncanonical execution ID')
    except (ValueError, TypeError, AttributeError) as error:
        raise ValueError('Invalid recovery execution ID') from error
    for field in ('library_id', 'access_start', 'access_target', 'event_start', 'event_target'):
        if type(plan[field]) is not int or not (1 if field == 'library_id' else 0) <= plan[field] <= 2**63 - 1:
            raise ValueError('Invalid recovery plan bound')
    if plan['access_start'] > plan['access_target'] or plan['event_start'] > plan['event_target']:
        raise ValueError('Invalid recovery plan range')
    for field in ('manifest_sha256', 'scope', 'plan_sha256'):
        if not isinstance(plan[field], str) or len(plan[field]) != 64 or any(c not in '0123456789abcdef' for c in plan[field]):
            raise ValueError('Invalid recovery plan digest')
    if _digest({key: value for key, value in plan.items() if key != 'plan_sha256'}) != plan['plan_sha256']:
        raise ValueError('Recovery plan digest mismatch')
    return plan


@transaction.atomic
def export_recovery_restrictions(actor, library_id, *, plan, access_after=None, event_after=None):
    from .authorization_gate import require_authorization_anchor
    plan = _checked_plan(plan)
    access_after = plan['access_start'] if access_after is None else access_after
    event_after = plan['event_start'] if event_after is None else event_after
    if any(type(value) is not int or value < 0 for value in (library_id, access_after, event_after)) or not library_id:
        raise ValueError('Invalid recovery export scope/cursors')
    recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().select_related('project__organization').get(pk=library_id)
    if recovery_locked() or library.recovery_content_pending:
        raise ValueError('Export requires authoritative non-recovering source data')
    if (plan['library_id'] != library.pk or plan['scope'] != _scope(library)
            or not plan['access_start'] <= access_after <= plan['access_target']
            or not plan['event_start'] <= event_after <= plan['event_target']):
        raise ValueError('Export scope or cursor is outside the recovery plan')
    require_authorization_anchor('knowledge_base', library_id)
    # Scan bounded pages, including irrelevant events, so cursors describe the
    # actual source journals. No exported grant can create permission on replay.
    changes = list(AccessChange.objects.filter(knowledge_base=library, pk__gt=access_after,
        pk__lte=plan['access_target']).order_by('pk')[:_LIMIT])
    events = list(DocumentEvent.objects.filter(version__document__knowledge_base=library,
        pk__gt=event_after, pk__lte=plan['event_target']).select_related('version').order_by('pk')[:_LIMIT])
    denials = []
    withdrawals = []
    for change in changes:
        if change.action not in {'revoke', 'deny'}:
            continue
        user = get_user_model().objects.get(pk=change.subject_id)
        denials.append({'event_id': change.pk, 'user_id': user.pk, 'identity': _identity(user)})
    for event in events:
        if event.event_type not in {'document.version.withdrawn', 'document.version.delete_core'}:
            continue
        withdrawals.append({'event_id': event.pk, 'version_id': event.version_id,
                            'source': _source(event.version), 'deletion': event.event_type.endswith('delete_core')})
    payload = {'schema': _SALT, 'batch_id': str(uuid4()), 'library_id': library.pk, 'scope': _scope(library), 'plan': plan,
        'source_policy': library.policy_version, 'issued_at': timezone.now().isoformat(),
        'access_after': access_after, 'access_through': changes[-1].pk if changes else access_after,
        'event_after': event_after, 'event_through': events[-1].pk if events else event_after,
        'denials': denials, 'withdrawals': withdrawals}
    require_authorization_anchor('knowledge_base', library_id)
    recovery_operator(actor)
    return {'package': signing.dumps(payload, key=_key(), salt=_SALT, compress=False),
            'access_through': payload['access_through'], 'event_through': payload['event_through']}


@transaction.atomic
def replay_recovery_restrictions(actor, library_id, package, *, expected_policy_version):
    if (type(library_id) is not int or library_id < 1 or type(expected_policy_version) is not int
            or expected_policy_version < 1 or not isinstance(package, str) or len(package) > 1024 * 1024):
        raise ValueError('Invalid recovery replay input')
    if not settings.MCP_RAG_RECOVERY_LOCK:
        raise PermissionDenied('Offline recovery lock is required')
    actor = recovery_operator(actor)
    try:
        payload = signing.loads(package, key=_key(), salt=_SALT, fallback_keys=[])
    except (signing.BadSignature, ValueError, TypeError) as error:
        raise ValueError('Invalid signed recovery package') from error
    expected = {'schema', 'batch_id', 'library_id', 'scope', 'plan', 'source_policy', 'issued_at',
                'access_after', 'access_through', 'event_after', 'event_through', 'denials', 'withdrawals'}
    if not isinstance(payload, dict) or set(payload) != expected or payload['schema'] != _SALT:
        raise ValueError('Invalid recovery package schema')
    library = KnowledgeBase.objects.select_for_update().select_related('project__organization').get(pk=library_id)
    if not (library.recovery_authorization_pending and library.recovery_content_pending):
        raise PermissionDenied('Both recovered authorization and content must remain quarantined')
    if payload['library_id'] != library.pk or payload['scope'] != _scope(library):
        raise ValueError('Recovery package scope mismatch')
    from .recovery_execution import execution_plan, locked_execution
    plan = _checked_plan(payload['plan'])
    execution = locked_execution(library, plan['execution_id'])
    if plan != execution_plan(execution):
        raise Conflict('Package belongs to a different recovery manifest or source horizon')
    for field in ('access_after', 'access_through', 'event_after', 'event_through', 'source_policy'):
        if type(payload[field]) is not int or payload[field] < (1 if field == 'source_policy' else 0):
            raise ValueError('Invalid recovery cursor')
    if any(payload[end] < payload[start] for start, end in (
            ('access_after', 'access_through'), ('event_after', 'event_through'))):
        raise ValueError('Invalid recovery cursor order')
    if not isinstance(payload['batch_id'], str) or len(payload['batch_id']) != 36:
        raise ValueError('Invalid recovery batch identity')
    digest = hashlib.sha256(package.encode()).hexdigest()
    prior = AccessChange.objects.filter(knowledge_base=library, action='recovery_replay',
        details__execution_id=str(execution.pk), details__batch_id=payload['batch_id']).first()
    if prior and prior.details.get('package_sha256') != digest:
        raise Conflict('Recovery batch identity was reused')
    if not prior and library.policy_version != expected_policy_version:
        raise Conflict('Recovery policy changed')
    if any(payload[end] > plan[target] or payload[start] < plan[floor] for start, end, floor, target in (
            ('access_after', 'access_through', 'access_start', 'access_target'),
            ('event_after', 'event_through', 'event_start', 'event_target'))):
        raise Conflict('Package exceeds frozen recovery bounds')
    if not prior:
        if (execution.state != 'replaying' or payload['access_after'] != execution.access_cursor
                or payload['event_after'] != execution.event_cursor):
            raise Conflict('Recovery package is out of order or execution is no longer replaying')
        if (payload['access_through'] == execution.access_cursor and payload['event_through'] == execution.event_cursor
                and (execution.access_cursor != execution.access_target or execution.event_cursor != execution.event_target)):
            raise Conflict('Package makes no progress toward the frozen source horizon')
    users, versions, deletion_versions = {}, {}, set()
    for field, fields, cursor in (
            ('denials', {'event_id', 'user_id', 'identity'}, 'access'),
            ('withdrawals', {'event_id', 'version_id', 'source', 'deletion'}, 'event')):
        rows = payload[field]
        if not isinstance(rows, list) or len(rows) > _LIMIT:
            raise ValueError('Invalid recovery record count')
        seen = set()
        for row in rows:
            if (not isinstance(row, dict) or set(row) != fields or type(row['event_id']) is not int
                    or not payload[cursor + '_after'] < row['event_id'] <= payload[cursor + '_through']
                    or row['event_id'] in seen):
                raise ValueError('Invalid recovery record')
            seen.add(row['event_id'])
            if field == 'denials':
                if type(row['user_id']) is not int or row['user_id'] < 1:
                    raise ValueError('Invalid recovered subject')
                user = get_user_model().objects.select_for_update().filter(pk=row['user_id']).first()
                if user is None or row['identity'] != _identity(user):
                    raise ValueError('Recovered subject identity mismatch')
                users[user.pk] = user
            else:
                if type(row['version_id']) is not int or row['version_id'] < 1 or type(row['deletion']) is not bool:
                    raise ValueError('Invalid recovered version')
                version = DocumentVersion.objects.select_for_update().filter(pk=row['version_id'],
                    document__knowledge_base=library).first()
                if version is None or row['source'] != _source(version):
                    raise ValueError('Recovered immutable source mismatch')
                versions[version.pk] = version
                if row['deletion']:
                    deletion_versions.add(version.pk)
    # A receipt cannot mask data resurrected after the first replay.
    if prior:
        if (AccessGrant.objects.filter(knowledge_base=library, user_id__in=users,
                denied=True, expires_at__isnull=True).count() != len(users)
                or any(version.status != 'withdrawn' for version in versions.values())):
            raise Conflict('Previously replayed restrictions changed')
        return prior
    for user in users.values():
        AccessGrant.objects.update_or_create(knowledge_base=library, user=user, defaults={
            'role': 'reader', 'clearance': 0, 'denied': True, 'expires_at': None, 'scoped_actions': False})
        ActionGrant.objects.filter(knowledge_base=library, user=user).delete()
    from ingestion.services import cancel_recovered_library_tasks
    for version in versions.values():
        version.status = DocumentVersion.Status.WITHDRAWN
        version.save(update_fields=['status'])
        # Replaying a deletion withdraws restored content, but does not invent
        # a fresh deletion approval, bypass legal hold, or claim bytes purged.
        DocumentEvent.objects.get_or_create(event_key=f'recovery-withdraw:{payload["batch_id"]}:{version.pk}',
            defaults={'version': version, 'event_type': 'document.version.withdrawn',
                      'payload': {'version_id': version.pk, 'recovery_package_sha256': digest,
                                  'recovery_deletion_marker': version.pk in deletion_versions,
                                  'recovery_source_identity': _source(version)}})
    cancel_recovered_library_tasks(library.pk)
    execution.access_cursor = payload['access_through']
    execution.event_cursor = payload['event_through']
    if execution.access_cursor == execution.access_target and execution.event_cursor == execution.event_target:
        execution.state = 'cursors_covered'
    execution.save(update_fields=['access_cursor', 'event_cursor', 'state'])
    library.policy_version += 1
    library.save(update_fields=['policy_version'])
    return AccessChange.objects.create(knowledge_base=library, actor=actor, subject_id=actor.pk,
        policy_version=library.policy_version, action='recovery_replay', details={
            'batch_id': payload['batch_id'], 'package_sha256': digest,
            'execution_id': str(execution.pk), 'plan_sha256': execution.plan_sha256,
            'source_policy': payload['source_policy'], 'access_after': payload['access_after'],
            'access_through': payload['access_through'], 'event_after': payload['event_after'],
            'event_through': payload['event_through'], 'denials': len(users), 'withdrawals': len(versions),
            'deletion_markers': sum(row['deletion'] for row in payload['withdrawals'])})
