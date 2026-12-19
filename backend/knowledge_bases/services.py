"""知识库授权查询和带版本的撤权事务。"""
from django.core.exceptions import PermissionDenied
from django.conf import settings
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q
from django.db.models.functions import Now
from django.utils import timezone
from identity.mfa import guard_managed_identity
from .authorization_query import authorized_libraries, _ACTION_ROLES, _active_expiry
from .workspace_administration import (workflow_administrator, workflow_libraries,
    workspace_access_request_supported, workspace_workflows_enabled)

from .models import (
    AccessChange,
    AccessGrant,
    AccessRequest,
    ActionGrant,
    KnowledgeBase,
    OrganizationMembership,
    Project,
    ProjectAccessChange,
    ProjectActionGrant,
    ProjectMembership,
)


class Conflict(Exception):
    """调用依据的策略版本已过期。"""




def _positive_int(value):
    return type(value) is int and value > 0




def grant_access(actor, knowledge_base_id, subject_id, role, clearance, expected_version,
                 expires_at=None, denied=False, reason=''):
    """安全管理员按策略版本新增或修改单一库授权，并写入审计。"""
    from django.contrib.auth import get_user_model
    if (not all(_positive_int(value) for value in
                (knowledge_base_id, subject_id, expected_version))
            or type(clearance) is not int or not 0 <= clearance <= 3
            or role not in dict(AccessGrant.Role.choices)
            or type(denied) is not bool
            or not isinstance(reason, str) or len(reason) > 500
            or (expires_at is not None and (
                not hasattr(expires_at, 'tzinfo') or not timezone.is_aware(expires_at)
                or expires_at <= timezone.now()))):
        raise ValueError('Invalid grant')
    with transaction.atomic():
        library = KnowledgeBase.objects.select_for_update().filter(pk=knowledge_base_id).first()
        actor_can_manage_acl = bool(library and visible_to(actor, 'manage_acl').filter(pk=knowledge_base_id).exists())
        actor_can_manage = bool(library and visible_to(actor, 'manage').filter(pk=knowledge_base_id).exists())
        if not denied:
            actor_can_manage_acl = actor_can_manage_acl and _can_manage_library_clearance(
                actor, library, 'manage_acl', clearance)
            actor_can_manage = actor_can_manage and _can_manage_library_clearance(
                actor, library, 'manage', clearance)
        high_risk_role = role in {AccessGrant.Role.MANAGER, AccessGrant.Role.SECURITY,
                                  AccessGrant.Role.OPERATIONS}
        if not library or not actor_can_manage_acl and (not actor_can_manage or high_risk_role):
            raise PermissionDenied('Permission denied')
        existing_grant = AccessGrant.objects.select_for_update().filter(
            knowledge_base_id=knowledge_base_id, user_id=subject_id).first()
        if (existing_grant and existing_grant.role in {
                AccessGrant.Role.SECURITY, AccessGrant.Role.OPERATIONS,
            } and not actor_can_manage_acl):
            raise PermissionDenied('Permission denied')
        if actor.pk == subject_id and (high_risk_role or denied):
            raise PermissionDenied('Self elevation or self deny is not permitted')
        if library.policy_version != expected_version:
            raise Conflict('Policy version changed')
        if not get_user_model().objects.filter(pk=subject_id, is_active=True).exists():
            raise ValueError('Invalid subject')
        AccessGrant.objects.update_or_create(
            knowledge_base_id=knowledge_base_id, user_id=subject_id,
            defaults={'role': role, 'clearance': clearance, 'expires_at': expires_at,
                      'denied': denied, 'scoped_actions': False})
        library.policy_version = expected_version + 1
        library.save(update_fields=['policy_version'])
        AccessChange.objects.create(knowledge_base=library, actor=actor,
            subject_id=subject_id, policy_version=expected_version + 1,
            action='deny' if denied else 'grant',
            details={'role': role, 'clearance': clearance,
                     'expires_at': expires_at.isoformat() if expires_at else None,
                     'reason': reason})
        return expected_version + 1


def visible_to(user, action='read'):
    if settings.MCP_RAG_RECOVERY_LOCK:
        return KnowledgeBase.objects.none()
    identity_guard = None
    if hasattr(user, '_identity_revision'):
        from identity.models import IdentityState
        identity_guard = IdentityState.objects.filter(
            user_id=user.pk, user__is_active=True,
            revision=user._identity_revision)
        if not identity_guard.exists():
            return KnowledgeBase.objects.none()
    if (not getattr(user, 'is_authenticated', False)
            or not getattr(user, 'is_active', False)
            or not isinstance(action, str) or action not in _ACTION_ROLES):
        return KnowledgeBase.objects.none()

    mfa_revision = getattr(user, '_mfa_revision', None)
    if hasattr(user, '_mfa_revision') and type(mfa_revision) is not int:
        # Preserve the local-only unmanaged identity exception. Production
        # and the RLS pilot require a managed identity, so an impossible
        # revision safely rejects invalid session bindings there.
        mfa_revision = -1
    queryset = authorized_libraries(
        user.pk, action, identity_revision=getattr(user, '_identity_revision', None),
        mfa_revision=mfa_revision,
        require_managed=(not settings.LOCAL_MODE or getattr(settings, 'MCP_RAG_DOCUMENT_RLS_ENABLED', False)),
        allow_break_glass=action == 'operate')
    from identity.break_glass import guard_break_glass_scope
    return guard_break_glass_scope(queryset, user, action)

@transaction.atomic
def revoke_access(actor, knowledge_base_id, subject_id, expected_version):
    from django.contrib.auth import get_user_model
    if any(type(value) is not int or value < 1 for value in (knowledge_base_id, subject_id, expected_version)):
        raise ValueError('Positive integer identifiers and version required')
    authorized = KnowledgeBase.objects.select_for_update().filter(pk=knowledge_base_id).filter(
        Q(pk__in=visible_to(actor, 'manage_acl').values('pk'))
        | Q(pk__in=visible_to(actor, 'manage').values('pk'))
    )
    library = authorized.first()
    if library is None:
        raise PermissionDenied('Permission denied')
    acl_authorized = visible_to(actor, 'manage_acl').filter(pk=knowledge_base_id).exists()
    if not get_user_model().objects.filter(pk=subject_id).exists():
        raise ValueError('Invalid subject')
    # Library managers may revoke ordinary content access, but changing a
    # security/operations grant is an ACL administration action.  Keep the
    # same separation enforced by grant_access/approval, including when the
    # operation is a revocation that writes a denial tombstone.
    target_grant = AccessGrant.objects.select_for_update().filter(
        knowledge_base_id=knowledge_base_id, user_id=subject_id).first()
    inherited_high_risk = ProjectMembership.objects.filter(
        user_id=subject_id, project_id=library.project_id,
        role__in={AccessGrant.Role.SECURITY, AccessGrant.Role.OPERATIONS},
        denied=False, clearance__gte=library.security_level,
    ).filter(_active_expiry()).exists() or OrganizationMembership.objects.filter(
        user_id=subject_id,
        organization_id=library.project.organization_id,
        role__in={AccessGrant.Role.SECURITY, AccessGrant.Role.OPERATIONS},
        denied=False, clearance__gte=library.security_level,
    ).filter(_active_expiry()).exists()
    if ((target_grant and target_grant.role in {
            AccessGrant.Role.SECURITY, AccessGrant.Role.OPERATIONS,
        } or inherited_high_risk) and not acl_authorized):
        raise PermissionDenied('Permission denied')
    if not authorized.filter(policy_version=expected_version).update(
            policy_version=F('policy_version') + 1):
        raise Conflict('Policy version changed')
    # Keep a denial tombstone so inherited project/organization access cannot revive it.
    AccessGrant.objects.update_or_create(
        knowledge_base_id=knowledge_base_id, user_id=subject_id,
        defaults={'role': AccessGrant.Role.READER, 'clearance': 0,
                  'denied': True, 'expires_at': None})
    ActionGrant.objects.filter(knowledge_base_id=knowledge_base_id, user_id=subject_id).delete()
    AccessChange.objects.create(knowledge_base_id=knowledge_base_id, actor=actor,
        subject_id=subject_id, policy_version=expected_version + 1,
        action='revoke', details={})
    return expected_version + 1


@transaction.atomic
def set_action_grant(actor, knowledge_base_id, subject_id, action, clearance,
                     expected_version, *, expires_at=None, enabled=True, reason=''):
    from django.contrib.auth import get_user_model
    if (not all(_positive_int(value) for value in (knowledge_base_id, subject_id, expected_version))
            or action not in {'download', 'export'} or type(clearance) is not int
            or not 0 <= clearance <= 3 or type(enabled) is not bool
            or not isinstance(reason, str) or len(reason) > 500
            or expires_at is not None and (not hasattr(expires_at, 'tzinfo')
                or not timezone.is_aware(expires_at) or expires_at <= timezone.now())):
        raise ValueError('Invalid action grant')
    library = KnowledgeBase.objects.select_for_update().filter(pk=knowledge_base_id).first()
    if (library is None or getattr(actor, 'pk', None) == subject_id
            or not (visible_to(actor, 'manage_acl').filter(pk=knowledge_base_id).exists()
                or action == 'download' and visible_to(actor, 'manage').filter(pk=knowledge_base_id).exists())):
        raise PermissionDenied('Action approval is not permitted')
    if enabled and not (_can_manage_library_clearance(actor, library, 'manage_acl', clearance)
            or action == 'download' and _can_manage_library_clearance(actor, library, 'manage', clearance)):
        raise PermissionDenied('Action approval is not permitted')
    if library.policy_version != expected_version:
        raise Conflict('Policy version changed')
    if not get_user_model().objects.filter(pk=subject_id, is_active=True).exists():
        raise ValueError('Invalid subject')
    if enabled:
        ActionGrant.objects.update_or_create(
            user_id=subject_id, knowledge_base=library, action=action,
            defaults={'clearance': clearance, 'expires_at': expires_at})
    else:
        ActionGrant.objects.filter(user_id=subject_id, knowledge_base=library, action=action).delete()
    library.policy_version += 1
    library.save(update_fields=['policy_version'])
    AccessChange.objects.create(knowledge_base=library, actor=actor, subject_id=subject_id,
        policy_version=library.policy_version, action='action_grant' if enabled else 'action_revoke',
        details={'action': action, 'clearance': clearance,
                 'expires_at': expires_at.isoformat() if expires_at else None, 'reason': reason})
    return library.policy_version


def visible_projects(user, action='discover'):
    """项目目录只向成员或已开放申请的同组织成员展示。"""
    if (not getattr(user, 'is_authenticated', False)
            or not getattr(user, 'is_active', False) or action not in _ACTION_ROLES):
        return Project.objects.none()
    members = ProjectMembership.objects.filter(
        user_id=user.pk, user__is_active=True, project_id=OuterRef('pk'),
        denied=False, clearance__gte=OuterRef('security_level')).filter(_active_expiry())
    organizations = OrganizationMembership.objects.filter(
        user_id=user.pk, user__is_active=True, organization_id=OuterRef('organization_id'),
        denied=False, clearance__gte=OuterRef('security_level')).filter(_active_expiry())
    project_denials = ProjectMembership.objects.filter(
        user_id=user.pk, project_id=OuterRef('pk')).filter(
            (Q(denied=True) & _active_expiry()) | Q(denied=False, expires_at__lte=Now()))
    organization_denials = OrganizationMembership.objects.filter(
        user_id=user.pk, organization_id=OuterRef('organization_id'),
        denied=True).filter(_active_expiry())
    if action == 'discover':
        scope = Exists(members) | (Q(allow_access_requests=True) & Exists(organizations))
    else:
        actions = ProjectActionGrant.objects.filter(
            user_id=user.pk, project_id=OuterRef('pk'), action=action,
            clearance__gte=OuterRef('security_level')).filter(_active_expiry())
        legacy = members.filter(scoped_actions=False, role__in=_ACTION_ROLES[action])
        scope = Exists(legacy) | (Exists(members.filter(scoped_actions=True)) & Exists(actions))
    queryset = Project.objects.filter(scope, ~Exists(project_denials), ~Exists(organization_denials))
    if hasattr(user, '_identity_revision'):
        from identity.models import IdentityState
        identity_guard = IdentityState.objects.filter(
            user_id=user.pk, user__is_active=True, revision=user._identity_revision)
        queryset = queryset.filter(Exists(identity_guard))
    return guard_managed_identity(queryset, user).order_by('pk')


def _lock_project_scope(project_id):
    project = Project.objects.select_for_update().filter(pk=project_id).first()
    if project is None:
        raise PermissionDenied('Permission denied')
    libraries = list(KnowledgeBase.objects.select_for_update().filter(
        project_id=project_id).order_by('pk'))
    return project, libraries


def _bump_project_policy(project, libraries, actor, subject_id, action, details,
                         *, exclude_library_id=None):
    project.policy_version += 1
    project.save(update_fields=['policy_version'])
    ProjectAccessChange.objects.create(
        project=project, actor=actor, subject_id=subject_id,
        policy_version=project.policy_version, action=action, details=details)
    for library in libraries:
        if library.pk == exclude_library_id:
            continue
        library.policy_version += 1
        library.save(update_fields=['policy_version'])
        AccessChange.objects.create(
            knowledge_base=library, actor=actor, subject_id=subject_id,
            policy_version=library.policy_version, action='project_membership',
            details={'project_id': project.pk, 'project_policy_version': project.policy_version,
                     'action': action, **details})
    return project.policy_version


def _project_decider(actor, project_id, *, high_risk=False, clearance=0):
    for action in ('manage_acl',) if high_risk else ('manage_acl', 'manage'):
        if not visible_projects(actor, action).filter(pk=project_id).exists():
            continue
        membership = ProjectMembership.objects.filter(
            user_id=actor.pk, project_id=project_id, denied=False,
            clearance__gte=clearance).filter(_active_expiry()).first()
        if membership and (not membership.scoped_actions
                or ProjectActionGrant.objects.filter(
                    user_id=actor.pk, project_id=project_id, action=action,
                    clearance__gte=clearance).filter(_active_expiry()).exists()):
            return True
    return False


def _subject_can_join(subject_id, project):
    from django.contrib.auth import get_user_model
    if not get_user_model().objects.filter(pk=subject_id, is_active=True).exists():
        return False
    organization = OrganizationMembership.objects.filter(
        user_id=subject_id, organization_id=project.organization_id,
        denied=False, clearance__gte=project.security_level).filter(_active_expiry())
    return organization.exists()


@transaction.atomic
def set_project_membership(actor, project_id, subject_id, role, clearance,
                           expected_version, *, actions, expires_at=None,
                           denied=False, reason=''):
    """受管项目管理员按独立动作配置成员；不能自行提权或撤销自己。"""
    if (not all(_positive_int(value) for value in (project_id, subject_id, expected_version))
            or role not in AccessGrant.Role.values or type(clearance) is not int
            or not 0 <= clearance <= 3 or type(denied) is not bool
            or not isinstance(actions, (list, tuple))
            or any(not isinstance(action, str) or action not in _ACTION_ROLES
                   or action == 'discover' or role not in _ACTION_ROLES[action] for action in actions)
            or not isinstance(reason, str) or len(reason) > 500
            or expires_at is not None and (not hasattr(expires_at, 'tzinfo')
                or not timezone.is_aware(expires_at) or expires_at <= timezone.now())):
        raise ValueError('Invalid project membership')
    project, libraries = _lock_project_scope(project_id)
    existing = ProjectMembership.objects.select_for_update().filter(
        user_id=subject_id, project=project).first()
    high_risk = role in {'manager', 'security', 'operations'} or 'export' in actions
    if existing and (existing.role in {'manager', 'security', 'operations'}
                     or ProjectActionGrant.objects.filter(
                         user_id=subject_id, project=project,
                         action__in=['manage', 'manage_acl', 'operate', 'export']).filter(_active_expiry()).exists()):
        high_risk = True
    if getattr(actor, 'pk', None) == subject_id or not _project_decider(
            actor, project_id, high_risk=high_risk, clearance=clearance):
        raise PermissionDenied('Permission denied')
    if project.policy_version != expected_version:
        raise Conflict('Project policy version changed')
    if not denied and not _subject_can_join(subject_id, project):
        raise PermissionDenied('Managed organization membership is required')
    ProjectMembership.objects.update_or_create(
        user_id=subject_id, project=project,
        defaults={'role': role, 'clearance': clearance, 'expires_at': expires_at,
                  'denied': denied, 'scoped_actions': True})
    ProjectActionGrant.objects.filter(user_id=subject_id, project=project).delete()
    if not denied:
        ProjectActionGrant.objects.bulk_create([
            ProjectActionGrant(user_id=subject_id, project=project, action=action,
                               clearance=clearance, expires_at=expires_at)
            for action in sorted(set(actions))])
    return _bump_project_policy(project, libraries, actor, subject_id,
        'member_deny' if denied else 'member_grant',
        {'role': role, 'clearance': clearance, 'actions': sorted(set(actions)),
         'expires_at': expires_at.isoformat() if expires_at else None, 'reason': reason})


def revoke_project_membership(actor, project_id, subject_id, expected_version, *, reason=''):
    return set_project_membership(actor, project_id, subject_id, 'reader', 0,
                                  expected_version, actions=[], denied=True, reason=reason)


@transaction.atomic
def request_project_access(user, project_id, action, requested_role, clearance,
                           expires_at=None, reason='', *, knowledge_base_id=None):
    if (not _positive_int(project_id)
            or knowledge_base_id is not None and not _positive_int(knowledge_base_id)
            or action not in AccessRequest.Action.values
            or requested_role not in _ACTION_ROLES.get(action, [])
            or type(clearance) is not int or not 0 <= clearance <= 3
            or not isinstance(reason, str) or len(reason) > 500
            or expires_at is not None and (not hasattr(expires_at, 'tzinfo')
                or not timezone.is_aware(expires_at) or expires_at <= timezone.now())):
        raise ValueError('Invalid access request')
    if workspace_workflows_enabled() and (
            action not in {'read', 'upload'} or requested_role not in {'reader', 'uploader'}):
        raise ValueError('Workspace requests cannot grant management or export capabilities')
    project = Project.objects.select_for_update().filter(pk=project_id).first()
    if project is None or not visible_projects(user).filter(pk=project_id).exists():
        raise PermissionDenied('Permission denied')
    member = ProjectMembership.objects.filter(
        user_id=user.pk, project=project, denied=False).filter(_active_expiry()).exists()
    if not member and not _subject_can_join(user.pk, project):
        raise PermissionDenied('Permission denied')
    library = None
    if knowledge_base_id is not None:
        library = KnowledgeBase.objects.filter(pk=knowledge_base_id, project=project).first()
        if library is None:
            raise PermissionDenied('Permission denied')
        known = visible_to(user, 'discover').filter(pk=library.pk).exists()
        if not known:
            organization = OrganizationMembership.objects.filter(
                user_id=user.pk, organization_id=project.organization_id,
                denied=False, clearance__gte=library.security_level).filter(_active_expiry())
            if library.access_scope != 'project' or not organization.exists():
                raise PermissionDenied('Permission denied')
            if AccessGrant.objects.filter(user_id=user.pk, knowledge_base=library).filter(
                    (Q(denied=True) & _active_expiry()) | Q(denied=False, expires_at__lte=Now())).exists():
                raise PermissionDenied('Permission denied')
    application, _ = AccessRequest.objects.get_or_create(
        user=user, project=project, knowledge_base=library,
        action=action, status=AccessRequest.Status.PENDING,
        defaults={'requested_role': requested_role, 'clearance': clearance,
                  'expires_at': expires_at, 'reason': reason.strip(),
                  'policy_version': library.policy_version if library else project.policy_version,
                  'project_policy_version': project.policy_version, 'join_project': True})
    return application


def request_access(user, project_id, knowledge_base_id, action, requested_role,
                   clearance, expires_at=None, reason=''):
    """Create an application; a pending application never grants access."""
    if knowledge_base_id is None:
        return request_project_access(user, project_id, action, requested_role,
                                      clearance, expires_at, reason)
    if (not getattr(user, 'is_authenticated', False) or not getattr(user, 'is_active', False)
            or not _positive_int(project_id) or not _positive_int(knowledge_base_id)
            or action not in AccessRequest.Action.values
            or requested_role not in dict(AccessGrant.Role.choices)
            or type(clearance) is not int or not 0 <= clearance <= 3
            or not isinstance(reason, str) or len(reason) > 500
            or (expires_at is not None and (
                not hasattr(expires_at, 'tzinfo') or not timezone.is_aware(expires_at)
                or expires_at <= timezone.now()))):
        raise ValueError('Invalid access request')
    if requested_role not in _ACTION_ROLES[action]:
        raise ValueError('Role cannot perform requested action')
    if workspace_workflows_enabled() and (
            action not in {'read', 'upload'} or requested_role not in {'reader', 'uploader'}):
        raise ValueError('Workspace requests cannot grant management or export capabilities')
    library = visible_to(user, 'discover').filter(pk=knowledge_base_id, project_id=project_id).first()
    if not library:
        # Do not reveal whether a project/KB exists to an unauthorized caller.
        raise PermissionDenied('Permission denied')
    request, _ = AccessRequest.objects.get_or_create(
        user=user, project_id=project_id, knowledge_base=library,
        action=action, status=AccessRequest.Status.PENDING,
        defaults={'requested_role': requested_role, 'clearance': clearance,
                  'expires_at': expires_at, 'reason': reason.strip(),
                  'policy_version': library.policy_version,
                  'project_policy_version': library.project.policy_version})
    return request


def _can_decide(actor, library_id):
    return (visible_to(actor, 'manage_acl').filter(pk=library_id).exists()
            or visible_to(actor, 'manage').filter(pk=library_id).exists())


def _can_manage_library_clearance(actor, library, action, clearance):
    """Apply the existing approval clearance ceiling within current authority."""
    if not visible_to(actor, action).filter(pk=library.pk).exists():
        return False
    direct = AccessGrant.objects.filter(
        user_id=actor.pk, knowledge_base=library, denied=False,
        clearance__gte=clearance).filter(_active_expiry())
    direct_actions = ActionGrant.objects.filter(
        user_id=actor.pk, knowledge_base=library, action=action,
        clearance__gte=clearance).filter(_active_expiry())
    if (direct.filter(scoped_actions=False, role__in=_ACTION_ROLES[action]).exists()
            or direct.filter(scoped_actions=True).exists() and direct_actions.exists()):
        return True
    if library.access_scope == 'project' and _project_decider(
            actor, library.project_id, high_risk=action == 'manage_acl', clearance=clearance):
        return True
    if library.access_scope == 'organization' and OrganizationMembership.objects.filter(
            user_id=actor.pk, organization_id=library.project.organization_id,
            denied=False, role__in=_ACTION_ROLES[action],
            clearance__gte=clearance).filter(_active_expiry()).exists():
        return True
    return False


def can_decide_request(actor, request):
    """审批提示和动作共用范围；提示不会替代锁后检查。"""
    if workspace_workflows_enabled():
        if workflow_administrator(actor) is None:
            return False
        if request.knowledge_base_id is None:
            return bool(request.join_project and Project.objects.filter(pk=request.project_id).exists())
        return workflow_libraries(actor, 'manage_acl').filter(
            pk=request.knowledge_base_id, project_id=request.project_id).exists()
    high_risk = request.requested_role in {'manager', 'security', 'operations'} or request.action == 'export'
    if request.user_id == getattr(actor, 'pk', None):
        return False
    if request.join_project and not _project_decider(
            actor, request.project_id, high_risk=high_risk, clearance=request.clearance):
        return False
    if request.knowledge_base_id is None:
        return request.join_project
    library = request.knowledge_base
    for action in ('manage_acl',) if high_risk else ('manage_acl', 'manage'):
        if _can_manage_library_clearance(actor, library, action, request.clearance):
            return True
    return False


def _later_expiry(existing_expiry, requested_expiry):
    # The enclosing membership is only a ceiling; every action keeps its own
    # original deadline, so extending membership never extends other actions.
    if existing_expiry is None or requested_expiry is None:
        return None
    return max(existing_expiry, requested_expiry)


def _add_project_application_membership(request):
    member = ProjectMembership.objects.select_for_update().filter(
        user_id=request.user_id, project_id=request.project_id).first()
    if member and (member.denied or member.expires_at is not None and member.expires_at <= timezone.now()):
        raise PermissionError('A revoked or expired membership requires managed regrant')
    if member is None:
        member = ProjectMembership.objects.create(
            user_id=request.user_id, project_id=request.project_id,
            role=request.requested_role, clearance=request.clearance,
            expires_at=request.expires_at, scoped_actions=True)
    else:
        if not member.scoped_actions:
            ProjectActionGrant.objects.filter(
                user_id=request.user_id, project_id=request.project_id).exclude(
                    action__in=['download', 'export']).delete()
            for action, roles in _ACTION_ROLES.items():
                if action not in {'discover', 'download', 'export'} and member.role in roles:
                    ProjectActionGrant.objects.get_or_create(
                        user_id=request.user_id, project_id=request.project_id, action=action,
                        defaults={'clearance': member.clearance, 'expires_at': member.expires_at})
        member.scoped_actions = True
        member.clearance = max(member.clearance, request.clearance)
        member.expires_at = _later_expiry(member.expires_at, request.expires_at)
        member.save(update_fields=['scoped_actions', 'clearance', 'expires_at'])
    if request.knowledge_base_id is None:
        ProjectActionGrant.objects.update_or_create(
            user_id=request.user_id, project_id=request.project_id, action=request.action,
            defaults={'clearance': request.clearance, 'expires_at': request.expires_at})


def _grant_requested_library_action(actor, request, library, reason):
    from django.contrib.auth import get_user_model
    if not get_user_model().objects.filter(pk=request.user_id, is_active=True).exists():
        raise PermissionError('Applicant is unavailable')
    existing = AccessGrant.objects.select_for_update().filter(
        user_id=request.user_id, knowledge_base=library).first()
    if existing and (existing.denied or existing.expires_at is not None and existing.expires_at <= timezone.now()):
        raise PermissionError('An explicit refusal requires managed regrant')
    if request.action not in {'download', 'export'}:
        if existing is None:
            existing = AccessGrant.objects.create(
                user_id=request.user_id, knowledge_base=library,
                role=request.requested_role, clearance=request.clearance,
                expires_at=request.expires_at, scoped_actions=True)
        else:
            if not existing.scoped_actions:
                ActionGrant.objects.filter(user_id=request.user_id, knowledge_base=library).exclude(
                    action__in=['download', 'export']).delete()
                for action, roles in _ACTION_ROLES.items():
                    if action not in {'discover', 'download', 'export'} and existing.role in roles:
                        ActionGrant.objects.get_or_create(
                            user_id=request.user_id, knowledge_base=library, action=action,
                            defaults={'clearance': existing.clearance, 'expires_at': existing.expires_at})
            existing.scoped_actions = True
            existing.clearance = max(existing.clearance, request.clearance)
            existing.expires_at = _later_expiry(existing.expires_at, request.expires_at)
            existing.save(update_fields=['scoped_actions', 'clearance', 'expires_at'])
    ActionGrant.objects.update_or_create(
        user_id=request.user_id, knowledge_base=library, action=request.action,
        defaults={'clearance': request.clearance, 'expires_at': request.expires_at})
    library.policy_version += 1
    library.save(update_fields=['policy_version'])
    AccessChange.objects.create(
        knowledge_base=library, actor=actor, subject_id=request.user_id,
        policy_version=library.policy_version,
        action='action_grant' if request.action in {'download', 'export'} else 'grant',
        details={'request_id': request.pk, 'action': request.action,
                 'role': request.requested_role, 'clearance': request.clearance,
                 'join_project': request.join_project,
                 'expires_at': request.expires_at.isoformat() if request.expires_at else None,
                 'reason': reason})


def _expire_access_request(request):
    """Transition a pending request whose requested access window elapsed."""
    if (request.status == AccessRequest.Status.PENDING
            and request.expires_at is not None
            and request.expires_at <= timezone.now()):
        request.status = AccessRequest.Status.EXPIRED
        request.decided_at = timezone.now()
        request.decision_reason = 'Requested access window elapsed before approval'
        request.save(update_fields=['status', 'decided_at', 'decision_reason'])
        return True
    return False


def _workspace_request_subjects(actor, applicant_id):
    if not workspace_workflows_enabled():
        return
    from django.contrib.auth import get_user_model
    from identity.models import IdentityState
    from documents.workspace import _operator
    list(get_user_model().objects.select_for_update().filter(
        pk__in={actor.pk, applicant_id}).order_by('pk'))
    list(IdentityState.objects.select_for_update().filter(
        user_id__in={actor.pk, applicant_id}).order_by('user_id'))
    _operator(actor)
    if workflow_administrator(actor) is None:
        raise PermissionError('Current administrator required')


@transaction.atomic
def approve_access_request(actor, request_id, expected_version, reason='', *,
                           expected_project_version=None):
    if workspace_workflows_enabled() and workflow_administrator(actor) is None:
        raise PermissionError('Current administrator required')
    if (not _positive_int(request_id) or not _positive_int(expected_version)
            or not isinstance(reason, str) or len(reason) > 500
            or expected_project_version is not None and not _positive_int(expected_project_version)):
        raise ValueError('Invalid access request')
    candidate = AccessRequest.objects.filter(pk=request_id).first()
    if candidate is None:
        raise AccessRequest.DoesNotExist
    _workspace_request_subjects(actor, candidate.user_id)
    project, libraries = (_lock_project_scope(candidate.project_id)
                          if candidate.join_project else (None, []))
    library = (next((item for item in libraries if item.pk == candidate.knowledge_base_id), None)
               if candidate.join_project else KnowledgeBase.objects.select_for_update().filter(
                   pk=candidate.knowledge_base_id).first())
    request = AccessRequest.objects.select_for_update().get(pk=request_id)
    if not can_decide_request(actor, request):
        if request.action == 'export' and request.knowledge_base_id and _can_decide(actor, request.knowledge_base_id):
            raise PermissionDenied('Export approval requires a security administrator')
        raise PermissionError('Access request approval is not permitted')
    if workspace_workflows_enabled():
        from documents.workspace import _subjects
        from identity.models import UserDeletion
        if not workspace_access_request_supported(request):
            raise ValueError('Workspace requests cannot grant management or export capabilities')
        if not _subjects(request.user).exists() or UserDeletion.objects.filter(user_id=request.user_id).exists():
            raise PermissionError('Applicant is unavailable')
    if request.status in {AccessRequest.Status.APPROVED, AccessRequest.Status.EXPIRED}:
        return request
    if request.status != AccessRequest.Status.PENDING:
        raise ValueError('Request is not pending')
    if _expire_access_request(request):
        return request
    if request.knowledge_base_id is not None and (
            library is None or request.project_id != library.project_id):
        raise ValueError('Request scope mismatch')
    target_version = library.policy_version if library else project.policy_version
    if target_version != expected_version:
        raise Conflict('Policy version changed')
    if request.join_project:
        project_version = (expected_project_version if expected_project_version is not None
                           else request.project_policy_version)
        if project.policy_version != project_version:
            raise Conflict('Project policy version changed')
        if not _subject_can_join(request.user_id, project):
            raise PermissionError('Managed organization membership is required')
        _add_project_application_membership(request)
        _bump_project_policy(project, libraries, actor, request.user_id,
            'request_approve', {'request_id': request.pk, 'action': request.action,
                'knowledge_base_id': request.knowledge_base_id, 'clearance': request.clearance,
                'expires_at': request.expires_at.isoformat() if request.expires_at else None,
                'reason': reason}, exclude_library_id=request.knowledge_base_id)
    if library:
        _grant_requested_library_action(actor, request, library, reason)
    request.status = AccessRequest.Status.APPROVED
    request.decided_by = actor
    request.decided_at = timezone.now()
    request.decision_reason = reason if isinstance(reason, str) else ''
    request.save(update_fields=['status', 'decided_by', 'decided_at', 'decision_reason'])
    return request


@transaction.atomic
def reject_access_request(actor, request_id, expected_version, reason='', *,
                          expected_project_version=None):
    if workspace_workflows_enabled() and workflow_administrator(actor) is None:
        raise PermissionError('Current administrator required')
    if (not _positive_int(request_id) or not _positive_int(expected_version)
            or not isinstance(reason, str) or len(reason) > 500
            or expected_project_version is not None and not _positive_int(expected_project_version)):
        raise ValueError('Invalid access request')
    candidate = AccessRequest.objects.filter(pk=request_id).first()
    if candidate is None:
        raise AccessRequest.DoesNotExist
    _workspace_request_subjects(actor, candidate.user_id)
    project, libraries = (_lock_project_scope(candidate.project_id)
                          if candidate.join_project else (None, []))
    library = (next((item for item in libraries if item.pk == candidate.knowledge_base_id), None)
               if candidate.join_project else KnowledgeBase.objects.select_for_update().filter(
                   pk=candidate.knowledge_base_id).first())
    request = AccessRequest.objects.select_for_update().get(pk=request_id)
    # Authorize before inspecting the request state.  Returning a distinct
    # error for an already decided request would otherwise let an outsider
    # enumerate request IDs/statuses through this endpoint.
    if not can_decide_request(actor, request):
        raise PermissionError('Access request rejection is not permitted')
    if request.status == AccessRequest.Status.EXPIRED:
        return request
    if request.status != AccessRequest.Status.PENDING:
        raise ValueError('Request is not pending')
    if _expire_access_request(request):
        return request
    if request.knowledge_base_id is not None and (
            library is None or request.project_id != library.project_id):
        raise ValueError('Request scope mismatch')
    if (library.policy_version if library else project.policy_version) != expected_version:
        raise Conflict('Policy version changed')
    if project:
        project_version = (expected_project_version if expected_project_version is not None
                           else request.project_policy_version)
        if project.policy_version != project_version:
            raise Conflict('Project policy version changed')
        _bump_project_policy(project, libraries, actor, request.user_id,
            'request_reject', {'request_id': request.pk, 'reason': reason},
            exclude_library_id=request.knowledge_base_id)
    if library:
        library.policy_version = expected_version + 1
        library.save(update_fields=['policy_version'])
    request.status = AccessRequest.Status.REJECTED
    request.decided_by = actor
    request.decided_at = timezone.now()
    request.decision_reason = reason if isinstance(reason, str) else ''
    request.save(update_fields=['status', 'decided_by', 'decided_at', 'decision_reason'])
    if library:
        AccessChange.objects.create(
            knowledge_base=library, actor=actor,
            subject_id=request.user_id, policy_version=expected_version + 1,
            action='request_reject', details={'request_id': request.pk, 'reason': request.decision_reason},
        )
    return request


@transaction.atomic
def cancel_access_request(actor, request_id, reason=''):
    """Let only the applicant withdraw a pending request, fail-closed."""
    if (not getattr(actor, 'is_authenticated', False)
            or not getattr(actor, 'is_active', False)
            or not _positive_int(request_id)
            or not isinstance(reason, str) or len(reason) > 500):
        raise PermissionError('Access request cancellation is not permitted')
    request = AccessRequest.objects.select_for_update().filter(pk=request_id).first()
    if request is None:
        raise AccessRequest.DoesNotExist
    if request.user_id != getattr(actor, 'pk', None):
        raise PermissionError('Access request cancellation is not permitted')
    if request.status in {AccessRequest.Status.CANCELLED, AccessRequest.Status.EXPIRED}:
        return request
    if request.status != AccessRequest.Status.PENDING:
        raise ValueError('Request is not pending')
    if _expire_access_request(request):
        return request
    request.status = AccessRequest.Status.CANCELLED
    request.decided_by = actor
    request.decided_at = timezone.now()
    request.decision_reason = reason.strip() or 'Applicant withdrew request'
    request.save(update_fields=['status', 'decided_by', 'decided_at', 'decision_reason'])
    return request
