"""Shared, lazy authorization truth for ORM reads and generated RLS predicates."""
from django.db.models import Exists, F, OuterRef, Q
from django.db.models.functions import Now

from identity.models import IdentityState, ManagedLocalIdentity
from .models import (AccessGrant, ActionGrant, KnowledgeBase, OrganizationMembership,
                     ProjectActionGrant, ProjectMembership)


_ACTION_ROLES = {
    'discover': list(AccessGrant.Role.values),
    'read': ['reader', 'uploader', 'reviewer', 'manager'],
    'upload': ['uploader', 'manager'],
    'review': ['reviewer'],
    'manage': ['manager'],
    'manage_acl': ['security'],
    'operate': ['operations'],
    'download': ['reader', 'uploader', 'reviewer', 'manager'],
    'export': ['reader', 'uploader', 'reviewer', 'manager'],
}


def _active_expiry(field='expires_at'):
    # Now() is evaluated by the database at query execution, not when a lazy
    # QuerySet is constructed.
    return Q(**{f'{field}__isnull': True}) | Q(**{f'{field}__gt': Now()})


def authorized_libraries(user_id, action, *, identity_revision=None, mfa_revision=None,
                         require_managed=False, allow_break_glass=False):
    """Build only SQL expressions; never precompute or cache authorized IDs."""
    if action not in _ACTION_ROLES:
        return KnowledgeBase.objects.none()
    identity_guard = (IdentityState.objects.filter(user_id=user_id, user__is_active=True,
                                                  revision=identity_revision)
                      if identity_revision is not None else None)
    if action in {'download', 'export'}:
        grants = ActionGrant.objects.filter(
            user_id=user_id, action=action,
            clearance__gte=F('knowledge_base__security_level')).filter(_active_expiry())
        project_actions = ProjectActionGrant.objects.filter(
            user_id=user_id, project_id=OuterRef('project_id'), action=action,
            clearance__gte=OuterRef('security_level')).filter(_active_expiry())
        members = ProjectMembership.objects.filter(
            user_id=user_id, project_id=OuterRef('project_id'),
            denied=False, clearance__gte=OuterRef('security_level')).filter(_active_expiry())
        return authorized_libraries(user_id, 'read', identity_revision=identity_revision,
                                    mfa_revision=mfa_revision, require_managed=require_managed,
                                    allow_break_glass=allow_break_glass).filter(
            Q(pk__in=grants.values('knowledge_base_id'))
            | (Q(access_scope=KnowledgeBase.AccessScope.PROJECT)
               & Exists(members) & Exists(project_actions)))

    direct = AccessGrant.objects.filter(
        user_id=user_id, user__is_active=True,
        denied=False, clearance__gte=F('knowledge_base__security_level'),
    ).filter(_active_expiry())
    if action != 'discover':
        specific_actions = ActionGrant.objects.filter(
            user_id=user_id, knowledge_base_id=OuterRef('knowledge_base_id'),
            action=action,
            clearance__gte=OuterRef('knowledge_base__security_level')).filter(_active_expiry())
        direct = direct.filter(
            Q(scoped_actions=False, role__in=_ACTION_ROLES[action])
            | (Q(scoped_actions=True) & Exists(specific_actions)))
    project = ProjectMembership.objects.filter(
        user_id=user_id, user__is_active=True, project_id=OuterRef('project_id'),
        scoped_actions=False, role__in=_ACTION_ROLES[action], denied=False,
        clearance__gte=OuterRef('security_level'),
    ).filter(_active_expiry())
    scoped_project = ProjectMembership.objects.filter(
        user_id=user_id, user__is_active=True, project_id=OuterRef('project_id'),
        scoped_actions=True, denied=False,
        clearance__gte=OuterRef('security_level')).filter(_active_expiry())
    project_actions = ProjectActionGrant.objects.filter(
        user_id=user_id, project_id=OuterRef('project_id'), action=action,
        clearance__gte=OuterRef('security_level')).filter(_active_expiry())
    project_scope = Exists(project) | (
        Exists(scoped_project) if action == 'discover'
        else Exists(scoped_project) & Exists(project_actions))
    organization = OrganizationMembership.objects.filter(
        user_id=user_id, user__is_active=True, organization_id=OuterRef('project__organization_id'),
        role__in=_ACTION_ROLES[action], denied=False,
        clearance__gte=OuterRef('security_level'),
    ).filter(_active_expiry())
    # An expired explicit grant cannot regain access through membership.
    # A temporary denial expires as requested; revocations have no expiry.
    explicit_deny = AccessGrant.objects.filter(
        user_id=user_id, user__is_active=True, knowledge_base_id=OuterRef('pk'),
    ).filter((Q(denied=True) & _active_expiry())
             | Q(denied=False, expires_at__lte=Now()))
    project_deny = ProjectMembership.objects.filter(
        user_id=user_id, user__is_active=True, project_id=OuterRef('project_id'),
    ).filter((Q(denied=True) & _active_expiry())
             | Q(denied=False, expires_at__lte=Now()))
    organization_deny = OrganizationMembership.objects.filter(
        user_id=user_id, user__is_active=True,
        organization_id=OuterRef('project__organization_id'), denied=True,
    ).filter(_active_expiry())
    queryset = KnowledgeBase.objects.filter(
        Q(pk__in=direct.values('knowledge_base_id'))
        | (Q() if action == 'discover' else Q(access_scope=KnowledgeBase.AccessScope.PROJECT)) & project_scope
        | Q(access_scope=KnowledgeBase.AccessScope.ORGANIZATION) & Exists(organization)
    ).filter(~Exists(explicit_deny), ~Exists(project_deny), ~Exists(organization_deny))
    # Keep the fence in SQL so a queryset prepared before quarantine cannot
    # later evaluate using old permissions. Unknown identity/revocation truth
    # closes all libraries; content quarantine is independent of regranting.
    queryset = queryset.filter(~Exists(KnowledgeBase.objects.filter(recovery_authorization_pending=True)))
    if action not in {'manage_acl', 'operate'}:
        queryset = queryset.filter(recovery_content_pending=False)
    if identity_guard is not None:
        # Keep the bound session revision in the SQL, rather than checking it
        # only while constructing this lazy queryset.
        queryset = queryset.filter(Exists(identity_guard))
    membership = ProjectMembership.objects.filter(
        user_id=user_id, user__is_active=True, project_id=OuterRef('project_id'),
        denied=False, clearance__gte=OuterRef('security_level')).filter(_active_expiry())
    queryset = queryset.filter(~Q(access_scope=KnowledgeBase.AccessScope.RESTRICTED) | Exists(membership))
    if action == 'read':
        queryset = queryset.filter(published=True)
    identity = ManagedLocalIdentity.objects.filter(user_id=user_id)
    valid = identity.filter(active=True, user__is_active=True, responsible__is_active=True,
                            expires_at__gt=Now(), review_due_at__gt=Now())
    if mfa_revision is not None:
        valid = valid.filter(revision=mfa_revision)
    queryset = queryset.filter(Exists(valid) if require_managed else ~Exists(identity) | Exists(valid))
    if not allow_break_glass:
        from identity.break_glass import break_glass_subject_accounts
        queryset = queryset.filter(~Exists(break_glass_subject_accounts(user_id)))
    return queryset.order_by('pk')
