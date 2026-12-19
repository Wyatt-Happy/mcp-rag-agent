"""本人对话容器和资料定义；不授予资料权限或执行问答。"""
from copy import deepcopy

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone

from documents.models import GroupDocumentControl, GroupFile, GroupMembership, WorkspaceEvent, WorkspaceGroup
from documents.workspace import visible_file_versions
from identity.administration import current_administrator
from identity.models import IdentityState, ManagedLocalIdentity
from knowledge_bases.authorization_query import _active_expiry

from .asset_access import current_session_matches, workspace_history_session
from .models import Conversation, ConversationProject, default_conversation_scope


class ConversationProjectConflict(ValueError):
    """项目修订冲突或尚未接通的范围操作，HTTP409。"""


def _session(user):
    if not workspace_history_session(user) or not current_session_matches(user):
        raise PermissionError('Conversation project not found')


def _locked_actor(user):
    _session(user)
    subject = get_user_model().objects.select_for_update(no_key=True).filter(pk=user.pk).first()
    state = IdentityState.objects.select_for_update().filter(user_id=user.pk).first()
    lifecycle = ManagedLocalIdentity.objects.select_for_update().filter(user_id=user.pk).first()
    if (subject is None or not subject.is_active or state is None or lifecycle is None
            or state.revision != user._identity_revision or lifecycle.revision != user._mfa_revision):
        raise PermissionError('Conversation project not found')
    _session(user)
    return subject


def _positive(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError('Invalid conversation project identifier or revision')
    return value


def _name(value):
    if type(value) is not str or not 1 <= len(value.strip()) <= 160:
        raise ValueError('Invalid conversation project name')
    return value.strip()


def _definition(value):
    if (type(value) is not dict or type(value.get('version')) is not int
            or value['version'] != 1):
        raise ValueError('Invalid conversation scope')
    mode = value.get('mode')
    if mode == 'all' and set(value) == {'version', 'mode'}:
        return default_conversation_scope()
    if mode == 'files' and set(value) == {'version', 'mode', 'document_ids'}:
        ids = value['document_ids']
        if type(ids) is not list or not 1 <= len(ids) <= 200:
            raise ValueError('Invalid selected files')
        return {'version': 1, 'mode': 'files', 'document_ids': sorted({_positive(pk) for pk in ids})}
    if mode == 'group' and set(value) == {'version', 'mode', 'group_id'}:
        return {'version': 1, 'mode': 'group', 'group_id': _positive(value['group_id'])}
    raise ValueError('Invalid conversation scope')


def _live_group_files(user, group_id):
    """Only group predicates. Callers always intersect with the user's allowed versions."""
    from documents.workspace import _subjects
    disabled = GroupDocumentControl.objects.filter(
        group_id=OuterRef('group_id'), document_id=OuterRef('version__document_id'), admin_disabled=True)
    query = GroupFile.objects.filter(group_id=group_id, group__active=True, active=True, hidden=False,
        version__document__sharing_allowed=True,
        group__sharing_clearance__gte=F('version__document__knowledge_base__security_level'),
    ).filter(_active_expiry()).filter(~Exists(disabled)).filter(
        Q(origin='admin_assignment') | Q(origin='owner_share', version__source_upload__isnull=False))
    if current_administrator(user) is not None:
        return query.filter(Exists(_subjects(user).filter(administrator_binding__pk=1)))
    members = GroupMembership.objects.filter(
        group_id=OuterRef('group_id'), user=user, active=True,
        clearance__gte=OuterRef('version__document__knowledge_base__security_level'),
    ).filter(_active_expiry())
    return query.filter(Exists(members))


def _group_versions(user, group_id, versions):
    """Use this group's live source, even if a separate personal grant survives."""
    return _live_group_files(user, group_id).filter(version_id__in=versions.values('pk'))


def _scope_available(user, definition):
    versions = visible_file_versions(user, purpose='qa')
    if definition['mode'] == 'all':
        return versions.exists()
    if definition['mode'] == 'files':
        ids = definition['document_ids']
        available = set(versions.filter(document_id__in=ids).values_list('document_id', flat=True))
        return available == set(ids)
    return _group_versions(user, definition['group_id'], versions).exists()


def _selected_scope(user, value):
    definition = _definition(value)
    if definition['mode'] != 'all' and not _scope_available(user, definition):
        raise PermissionError('Conversation scope not available')
    return definition


def _metadata(user, project):
    definition = _definition(project.scope_definition)
    return {'id': project.pk, 'name': project.name, 'revision': project.revision,
        'scope_definition': deepcopy(definition),
        'scope_status': 'available' if _scope_available(user, definition) else 'unavailable',
        'created_at': project.created_at.isoformat(), 'updated_at': project.updated_at.isoformat()}


def _owned_project(user, project_id, *, lock=False):
    query = ConversationProject.objects.filter(owner=user, pk=_positive(project_id), deleted_at__isnull=True)
    if lock:
        query = query.select_for_update()
    project = query.first()
    if project is None:
        raise PermissionError('Conversation project not found')
    return project


def _revision(current, expected):
    if _positive(expected) != current or current >= 2**63 - 1:
        raise ConversationProjectConflict('Conversation project revision changed')


def _audit_project(user, action, *, target_type, target_id, revision, definition, **details):
    WorkspaceEvent.objects.create(actor=user, action=action, target_type=target_type,
        target_id=target_id, revision=revision, result='allowed',
        details={'scope_mode': definition['mode'], **details})


def list_projects(user, *, name='', before=None):
    _session(user)
    if type(name) is not str or len(name) > 160:
        raise ValueError('Invalid project search')
    query = ConversationProject.objects.filter(owner=user, deleted_at__isnull=True)
    if name.strip():
        query = query.filter(name__icontains=name.strip())
    if before is not None:
        query = query.filter(pk__lt=_positive(before))
    rows = list(query.order_by('-pk')[:21])
    page = rows[:20]
    results = [_metadata(user, row) for row in page]
    _session(user)
    ids = {row.pk for row in page}
    if set(query.filter(pk__in=ids).values_list('pk', flat=True)) != ids:
        raise PermissionError('Conversation project not found')
    return {'results': results, 'next_before': page[-1].pk if len(rows) > 20 else None}


def get_project(user, project_id):
    _session(user)
    project = _owned_project(user, project_id)
    result = _metadata(user, project)
    _session(user)
    _owned_project(user, project_id)
    return result


@transaction.atomic
def create_project(user, *, name, scope_definition):
    subject = _locked_actor(user)
    name = _name(name)
    definition = _selected_scope(user, scope_definition)
    project = ConversationProject.objects.create(owner=subject, name=name, scope_definition=definition)
    _audit_project(user, 'conversation_project_create', target_type='conversation_project',
        target_id=project.pk, revision=project.revision, definition=definition)
    result = _metadata(user, project)
    _session(user)
    return result


@transaction.atomic
def update_project(user, project_id, *, revision, changes):
    _locked_actor(user)
    project = _owned_project(user, project_id, lock=True)
    _revision(project.revision, revision)
    if not changes or set(changes) - {'name', 'scope_definition'}:
        raise ValueError('A project change is required')
    if 'name' in changes:
        project.name = _name(changes['name'])
    if 'scope_definition' in changes:
        project.scope_definition = _selected_scope(user, changes['scope_definition'])
    project.revision += 1
    project.save(update_fields=['name', 'scope_definition', 'revision', 'updated_at'])
    _audit_project(user, 'conversation_project_update', target_type='conversation_project',
        target_id=project.pk, revision=project.revision, definition=project.scope_definition,
        changed_fields=sorted(changes))
    result = _metadata(user, project)
    _session(user)
    return result


@transaction.atomic
def delete_project(user, project_id, *, revision):
    subject = _locked_actor(user)
    project = _owned_project(user, project_id, lock=True)
    _revision(project.revision, revision)
    definition = _definition(project.scope_definition)
    children = list(Conversation.objects.select_for_update().filter(
        owner=subject, conversation_project=project, deleted_at__isnull=True).order_by('pk'))
    if any(row.revision >= 2**63 - 1 for row in children):
        raise ConversationProjectConflict('Conversation revision changed')
    Conversation.objects.filter(pk__in=[row.pk for row in children], owner=subject).update(
        conversation_project=None, scope_definition=definition, revision=F('revision') + 1,
        updated_at=timezone.now())
    project.deleted_at = timezone.now()
    project.revision += 1
    project.save(update_fields=['deleted_at', 'revision', 'updated_at'])
    _audit_project(user, 'conversation_project_delete', target_type='conversation_project',
        target_id=project.pk, revision=project.revision, definition=definition)
    _session(user)
    return {'id': project.pk, 'deleted': True, 'conversations_retained': True}


def list_project_conversations(user, project_id, *, cursor=None):
    from .history import conversation_sidebar
    _session(user)
    project = _owned_project(user, project_id)
    result = conversation_sidebar(user, cursor=cursor, project_id=project.pk)
    _session(user)
    _owned_project(user, project_id)
    return result


@transaction.atomic
def move_project_conversation(user, conversation_id, values):
    subject = _locked_actor(user)
    candidate = Conversation.objects.filter(owner=subject, pk=_positive(conversation_id),
        deleted_at__isnull=True).values('conversation_project_id').first()
    if candidate is None:
        raise PermissionError('Conversation not found')
    source_id, target_id = candidate['conversation_project_id'], values['project_id']
    fields = {'conversation_revision', 'project_id'}
    if source_id is not None:
        fields.add('source_project_revision')
    if target_id is not None:
        _positive(target_id)
        fields.add('project_revision')
    if set(values) != fields:
        raise ValueError('Invalid project move fields')
    ids = {pk for pk in (source_id, target_id) if pk is not None}
    projects = {row.pk: row for row in ConversationProject.objects.select_for_update().filter(
        owner=subject, pk__in=ids, deleted_at__isnull=True).order_by('pk')}
    if set(projects) != ids:
        raise PermissionError('Conversation project not found')
    conversation = Conversation.objects.select_for_update().filter(
        owner=subject, pk=conversation_id, deleted_at__isnull=True).first()
    if conversation is None:
        raise PermissionError('Conversation not found')
    if conversation.conversation_project_id != source_id:
        raise ConversationProjectConflict('Conversation project association changed')
    _revision(conversation.revision, values['conversation_revision'])
    if source_id is not None:
        _revision(projects[source_id].revision, values['source_project_revision'])
    if target_id is not None:
        _revision(projects[target_id].revision, values['project_revision'])
    if (conversation.knowledge_base_id is not None or conversation.runs.exclude(scope_mode='auto').exists()
            or conversation.runs.filter(status__in=('queued', 'running', 'awaiting_input')).exists()):
        raise ConversationProjectConflict('Conversation cannot be moved while generating or in single mode')
    definition = _definition(projects[target_id if target_id is not None else source_id].scope_definition
        if ids else conversation.scope_definition)
    conversation.conversation_project_id = target_id
    conversation.scope_definition = definition
    conversation.revision += 1
    conversation.save(update_fields=['conversation_project', 'scope_definition', 'revision', 'updated_at'])
    _audit_project(user, 'conversation_project_move', target_type='conversation',
        target_id=conversation.pk, revision=conversation.revision, definition=definition,
        source_project_id=source_id, conversation_project_id=target_id)
    _session(user)
    return {'id': conversation.pk, 'conversation_project_id': target_id, 'revision': conversation.revision}


def lock_unscoped_conversation(user, conversation_id):
    """Called with user/identity locks held, before any new run or derived work."""
    candidate = Conversation.objects.filter(owner=user, pk=conversation_id,
        deleted_at__isnull=True).values('conversation_project_id').first()
    if candidate is None:
        raise PermissionError('Conversation not found')
    project_id = candidate['conversation_project_id']
    if project_id is not None:
        _owned_project(user, project_id, lock=True)
    conversation = Conversation.objects.select_for_update().filter(owner=user, pk=conversation_id,
        deleted_at__isnull=True).first()
    if conversation is None:
        raise PermissionError('Conversation not found')
    try:
        unselected = _definition(conversation.scope_definition) == default_conversation_scope()
    except ValueError:
        unselected = False
    if project_id is not None or conversation.conversation_project_id is not None or not unselected:
        raise ConversationProjectConflict('Selected conversation scope is not ready for questions')
    return conversation


def lock_selected_conversation(user, conversation_id, selection):
    """Resolve P2 input with identity locks already held, before library locks."""
    fields = {'version', 'conversation_revision', 'project_id', 'project_revision', 'scope_definition'}
    if (type(selection) is not dict or set(selection) != fields
            or selection['version'] != 'conversation-selection/v1'):
        raise ValueError('Invalid conversation selection')
    definition = _definition(selection['scope_definition'])
    project_id = selection['project_id']
    if project_id is None:
        if selection['project_revision'] is not None:
            raise ValueError('Invalid conversation project revision')
    else:
        _positive(project_id)
        _positive(selection['project_revision'])
    if conversation_id is None:
        if selection['conversation_revision'] is not None:
            raise ValueError('Invalid conversation revision')
        source_id = None
    else:
        _positive(selection['conversation_revision'])
        candidate = Conversation.objects.filter(owner=user, pk=_positive(conversation_id),
            deleted_at__isnull=True).values('conversation_project_id', 'revision').first()
        if candidate is None:
            raise PermissionError('Conversation not found')
        # A deleted/moved project advances this revision; reject the stale
        # metadata before trying to resolve its former project association.
        _revision(candidate['revision'], selection['conversation_revision'])
        source_id = candidate['conversation_project_id']
    projects = {pk: _owned_project(user, pk, lock=True)
                for pk in sorted({pk for pk in (source_id, project_id) if pk is not None})}
    conversation = None
    if conversation_id is not None:
        conversation = Conversation.objects.select_for_update().filter(
            owner=user, pk=conversation_id, deleted_at__isnull=True).first()
        if conversation is None:
            raise PermissionError('Conversation not found')
        if conversation.conversation_project_id != source_id or source_id != project_id:
            raise ConversationProjectConflict('Conversation project association changed')
        _revision(conversation.revision, selection['conversation_revision'])
        if (conversation.knowledge_base_id is not None
                or conversation.runs.exclude(scope_mode='auto').exists()
                or conversation.runs.filter(status__in=('queued', 'running', 'awaiting_input')).exists()):
            raise ConversationProjectConflict('Conversation cannot select scope while generating or in single mode')
    project = projects.get(project_id)
    if project is not None:
        _revision(project.revision, selection['project_revision'])
    base = _definition(project.scope_definition if project is not None else (
        conversation.scope_definition if conversation is not None else default_conversation_scope()))
    return conversation, project, base, definition


def definition_versions(user, definition, versions):
    """Narrow existing QA rows, retaining a group's own live source requirement."""
    definition = _definition(definition)
    if definition['mode'] == 'files':
        return versions.filter(document_id__in=definition['document_ids'])
    if definition['mode'] == 'group':
        # The outer queryset already carries every QA and previous scope filter.
        return versions.filter(pk__in=_live_group_files(
            user, definition['group_id']).values('version_id'))
    return versions


@transaction.atomic
def get_conversation_scope(user, conversation_id):
    """Read one consistent owner-only revision/association without business writes."""
    subject = _locked_actor(user)
    candidate = Conversation.objects.filter(owner=subject, pk=_positive(conversation_id),
        deleted_at__isnull=True).values('conversation_project_id').first()
    if candidate is None:
        raise PermissionError('Conversation not found')
    project_id = candidate['conversation_project_id']
    project = _owned_project(subject, project_id, lock=True) if project_id is not None else None
    conversation = Conversation.objects.select_for_update().filter(
        owner=subject, pk=conversation_id, deleted_at__isnull=True).first()
    if conversation is None:
        raise PermissionError('Conversation not found')
    if conversation.conversation_project_id != project_id:
        raise ConversationProjectConflict('Conversation project association changed')
    if conversation.knowledge_base_id is not None or conversation.runs.exclude(scope_mode='auto').exists():
        raise ValueError('Scope metadata requires an automatic conversation')
    definition = _definition(project.scope_definition if project is not None else conversation.scope_definition)
    _positive(conversation.revision)
    if project is not None:
        _positive(project.revision)
    _session(user)
    return {'version': 'conversation-scope/v1', 'conversation_id': conversation.pk,
        'conversation_revision': conversation.revision, 'project_id': project_id,
        'project_revision': project.revision if project is not None else None,
        'scope_definition': deepcopy(definition)}
