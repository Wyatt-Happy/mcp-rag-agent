"""Scoped library metadata changes; creation grants no direct user permissions."""
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from .models import (AccessChange, AccessGrant, AccessRequest, ActionGrant, KnowledgeBase,
                     OrganizationMembership, ProjectMembership)
from .services import (_bump_project_policy, _lock_project_scope, _positive_int,
                       _project_decider, _active_expiry, _subject_can_join, _ACTION_ROLES,
                       can_decide_request, Conflict, visible_projects, visible_to)


def can_set_library_member(actor, library, subject_id, role, clearance, actions):
    """Use approval authority and clearance ceilings for managed assignments too."""
    if actor.pk == subject_id:
        return False
    existing = AccessGrant.objects.filter(knowledge_base=library, user_id=subject_id).first()
    high_risk = role in {'manager', 'security', 'operations'} or any(
        action in {'manage', 'manage_acl', 'operate', 'export'} for action in actions)
    if existing:
        high_risk = high_risk or existing.role in {'manager', 'security', 'operations'} or ActionGrant.objects.filter(
            knowledge_base=library, user_id=subject_id, action__in=['manage', 'manage_acl', 'operate', 'export']).exists()
    application = AccessRequest(user_id=subject_id, project_id=library.project_id,
        knowledge_base=library, join_project=False, clearance=clearance,
        requested_role='security' if high_risk else role, action='manage_acl' if high_risk else 'read')
    return can_decide_request(actor, application)


@transaction.atomic
def set_library_member(actor, library_id, subject_id, role, clearance, *, actions,
                       expected_version, expected_project_version, expires_at=None,
                       denied=False, reason):
    if (not all(_positive_int(value) for value in
                (library_id, subject_id, expected_version, expected_project_version))
            or role not in AccessGrant.Role.values or type(clearance) is not int or not 0 <= clearance <= 3
            or type(denied) is not bool or not isinstance(actions, (list, tuple))
            or any(not isinstance(action, str) or action not in AccessRequest.Action.values
                   or role not in _ACTION_ROLES[action] for action in actions)
            or not isinstance(reason, str) or not 0 < len(reason.strip()) <= 500
            or expires_at is not None and (not hasattr(expires_at, 'tzinfo')
                or not timezone.is_aware(expires_at) or expires_at <= timezone.now())):
        raise ValueError('Invalid library member')
    resource = KnowledgeBase.objects.filter(pk=library_id).first()
    if resource is None:
        raise PermissionDenied('Permission denied')
    project, libraries = _lock_project_scope(resource.project_id)
    library = next(row for row in libraries if row.pk == library_id)
    AccessGrant.objects.select_for_update().filter(knowledge_base=library, user_id=subject_id).first()
    if not can_set_library_member(actor, library, subject_id, role, clearance, actions):
        raise PermissionDenied('Permission denied')
    if library.policy_version != expected_version or project.policy_version != expected_project_version:
        raise Conflict('Library policy version changed')
    subject = get_user_model().objects.select_for_update().filter(pk=subject_id).first()
    if subject is None:
        raise PermissionDenied('Permission denied')
    if not denied and (not _subject_can_join(subject_id, project)
            or not visible_projects(subject).filter(pk=project.pk).exists()
            or not ProjectMembership.objects.select_for_update().filter(
                user_id=subject_id, project=project, denied=False,
                clearance__gte=max(clearance, library.security_level)).filter(_active_expiry()).exists()):
        raise PermissionDenied('Managed project membership is required')
    AccessGrant.objects.update_or_create(user=subject, knowledge_base=library,
        defaults={'role': role, 'clearance': clearance, 'scoped_actions': True,
                  'expires_at': None if denied else expires_at, 'denied': denied})
    ActionGrant.objects.filter(user=subject, knowledge_base=library).delete()
    if not denied:
        ActionGrant.objects.bulk_create([ActionGrant(user=subject, knowledge_base=library,
            action=action, clearance=clearance, expires_at=expires_at) for action in sorted(set(actions))])
    library.policy_version += 1
    library.save(update_fields=['policy_version'])
    AccessChange.objects.create(knowledge_base=library, actor=actor, subject_id=subject_id,
        policy_version=library.policy_version, action='scoped_revoke' if denied else 'scoped_grant',
        details={'project_policy_version': project.policy_version, 'role': role,
                 'clearance': clearance, 'actions': [] if denied else sorted(set(actions)),
                 'expires_at': None if denied or expires_at is None else expires_at.isoformat(),
                 'reason': reason.strip()})
    return library


def _valid_description(name, reason):
    return (isinstance(name, str) and 0 < len(name.strip()) <= 200
            and not any(ord(char) < 32 for char in name)
            and isinstance(reason, str) and 0 < len(reason.strip()) <= 500)


@transaction.atomic
def create_project_library(actor, project_id, *, name, security_level,
                           expected_project_version, reason):
    from .provisioning import creation_binding
    if (not all(_positive_int(value) for value in (project_id, expected_project_version))
            or not _valid_description(name, reason)
            or type(security_level) is not int or not 0 <= security_level <= 3):
        raise ValueError('Invalid library metadata')
    get_user_model().objects.select_for_update().get(pk=actor.pk)
    project, libraries = _lock_project_scope(project_id)
    if not _project_decider(actor, project_id, clearance=security_level):
        raise PermissionDenied('Permission denied')
    if project.policy_version != expected_project_version:
        raise Conflict('Project policy version changed')
    if security_level < project.security_level:
        raise ValueError('Library level must cover project level')
    # The project-common inheritance is the existing policy. Publication is
    # separate; this creates a draft and never inserts a self-grant.
    resource_id, approval_details = creation_binding(actor, 'knowledge_base', project_id, {
        'name': name.strip(), 'security_level': security_level, 'published': False,
        'access_scope': 'project', 'reason': reason.strip()})
    library = KnowledgeBase.objects.create(pk=resource_id, project=project, name=name.strip(),
        security_level=security_level, access_scope=KnowledgeBase.AccessScope.PROJECT, published=False)
    _bump_project_policy(project, libraries, actor, actor.pk, 'library_create',
                         {'knowledge_base_id': library.pk, 'reason': reason.strip(), **approval_details})
    AccessChange.objects.create(knowledge_base=library, actor=actor, subject_id=actor.pk,
        policy_version=library.policy_version, action='library_create',
        details={'project_policy_version': project.policy_version, 'name': library.name,
                 'security_level': security_level, 'published': False,
                 'access_scope': library.access_scope, 'reason': reason.strip(), **approval_details})
    return library


@transaction.atomic
def update_library_governance(actor, project_id, library_id, *, expected_version,
                              expected_project_version, reason, **changes):
    allowed = {'name', 'security_level', 'published', 'access_scope'}
    if (not all(_positive_int(value) for value in
                (project_id, library_id, expected_version, expected_project_version))
            or not changes or changes.keys() - allowed
            or not isinstance(reason, str) or not 0 < len(reason.strip()) <= 500):
        raise ValueError('Invalid library governance')
    get_user_model().objects.select_for_update().get(pk=actor.pk)
    project, libraries = _lock_project_scope(project_id)
    library = next((row for row in libraries if row.pk == library_id), None)
    if library is None or not (visible_to(actor, 'manage').filter(pk=library_id).exists()
                               or visible_to(actor, 'manage_acl').filter(pk=library_id).exists()):
        raise PermissionDenied('Permission denied')
    if library.policy_version != expected_version or project.policy_version != expected_project_version:
        raise Conflict('Library policy version changed')
    before = {field: getattr(library, field) for field in allowed}
    for field, value in changes.items():
        if field == 'name':
            if not _valid_description(value, reason):
                raise ValueError('Invalid library name')
            value = value.strip()
        elif field == 'security_level':
            if type(value) is not int or not project.security_level <= value <= 3:
                raise ValueError('Invalid library level')
        elif field == 'published' and type(value) is not bool:
            raise ValueError('Invalid publication state')
        elif field == 'access_scope' and value not in KnowledgeBase.AccessScope.values:
            raise ValueError('Invalid library scope')
        setattr(library, field, value)
    after = {field: getattr(library, field) for field in allowed}
    actions = set()
    if any(before[field] != after[field] for field in ('name', 'published')):
        actions.add('manage')
    if any(before[field] != after[field] for field in ('security_level', 'access_scope')):
        actions.add('manage_acl')
    if before['access_scope'] != after['access_scope'] and after['access_scope'] == 'organization':
        if not OrganizationMembership.objects.select_for_update().filter(
                user_id=actor.pk, user__is_active=True, organization_id=project.organization_id,
                role='security', denied=False, clearance__gte=library.security_level).filter(_active_expiry()).exists():
            raise PermissionDenied('Organization security approval is required')
    # Check both existing and resulting scope. The caller cannot enlarge its
    # authority or abandon the control grant needed for subsequent governance.
    if any(not visible_to(actor, action).filter(pk=library_id).exists() for action in actions):
        raise PermissionDenied('Permission denied')
    library.save(update_fields=list(allowed))
    if any(not visible_to(actor, action).filter(pk=library_id).exists() for action in actions):
        raise PermissionDenied('Permission denied')
    _bump_project_policy(project, libraries, actor, actor.pk, 'library_governance',
                         {'knowledge_base_id': library_id, 'before': before,
                          'after': after, 'reason': reason.strip()}, exclude_library_id=library_id)
    library.policy_version += 1
    library.save(update_fields=['policy_version'])
    AccessChange.objects.create(knowledge_base=library, actor=actor, subject_id=actor.pk,
        policy_version=library.policy_version, action='library_governance',
        details={'project_policy_version': project.policy_version, 'before': before,
                 'after': after, 'reason': reason.strip()})
    return library
