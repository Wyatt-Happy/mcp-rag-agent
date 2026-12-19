"""Managed organization membership and independently appointed project administrators."""
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone
from identity.mfa import guard_managed_identity
from identity.models import IdentityState
from .models import (AccessGrant, Organization, OrganizationAccessChange, OrganizationMembership,
                     Project, ProjectMembership, ProjectActionGrant, ProjectAccessChange)
from .services import _active_expiry, _bump_project_policy, _lock_project_scope, _positive_int, Conflict
from .library_governance import _valid_description


def visible_organizations(user, *, administrate=False, clearance=0):
    if not getattr(user, 'is_authenticated', False) or not getattr(user, 'is_active', False):
        return Organization.objects.none()
    members = OrganizationMembership.objects.filter(user_id=user.pk, user__is_active=True,
        organization_id=OuterRef('pk'), denied=False, clearance__gte=clearance).filter(_active_expiry())
    if administrate:
        members = members.filter(role='security')
    queryset = Organization.objects.filter(Exists(members))
    if hasattr(user, '_identity_revision'):
        queryset = queryset.filter(Exists(IdentityState.objects.filter(
            user_id=user.pk, user__is_active=True, revision=user._identity_revision)))
    return guard_managed_identity(queryset, user).order_by('pk')


def _bump_organization(organization, actor, subject_id, action, details):
    organization.policy_version += 1
    organization.save(update_fields=['policy_version'])
    OrganizationAccessChange.objects.create(organization=organization, actor=actor, subject_id=subject_id,
        policy_version=organization.policy_version, action=action, details=details)


@transaction.atomic
def provision_organization(actor, *, name, administrator_id, clearance, reason):
    from .provisioning import creation_binding
    if (not _valid_description(name, reason) or not _positive_int(administrator_id)
            or type(clearance) is not int or not 0 <= clearance <= 3):
        raise ValueError('Invalid organization provisioning')
    users = {user.pk: user for user in get_user_model().objects.select_for_update().filter(
        pk__in={actor.pk, administrator_id}).order_by('pk')}
    operator = users.get(actor.pk)
    administrator = users.get(administrator_id)
    if (operator is None or administrator is None or actor.pk == administrator_id
            or not operator.is_active or not administrator.is_active
            or not operator.has_perm('knowledge_bases.provision_organization')
            or not guard_managed_identity(get_user_model().objects.filter(pk=actor.pk), actor).exists()
            or not guard_managed_identity(get_user_model().objects.filter(pk=administrator_id), administrator).exists()
            or hasattr(actor, '_identity_revision') and not IdentityState.objects.filter(
                user_id=actor.pk, revision=actor._identity_revision).exists()):
        raise PermissionDenied('Organization provisioning is not permitted')
    resource_id, approval_details = creation_binding(actor, 'organization', None, {
        'name': name.strip(), 'administrator_id': administrator_id, 'clearance': clearance, 'reason': reason.strip()})
    organization = Organization.objects.create(pk=resource_id, name=name.strip())
    OrganizationMembership.objects.create(organization=organization, user=administrator,
                                          role='security', clearance=clearance)
    OrganizationAccessChange.objects.create(organization=organization, actor=operator,
        subject_id=administrator_id, policy_version=1, action='organization_create',
        details={'name': organization.name, 'clearance': clearance, 'reason': reason.strip(), **approval_details})
    return organization


@transaction.atomic
def set_organization_member(actor, organization_id, subject_id, role, clearance, *,
                            expected_version, expires_at=None, denied=False, reason):
    if (not all(_positive_int(value) for value in (organization_id, subject_id, expected_version))
            or role not in AccessGrant.Role.values or type(clearance) is not int or not 0 <= clearance <= 3
            or type(denied) is not bool or not isinstance(reason, str) or not 0 < len(reason.strip()) <= 500
            or expires_at is not None and (not hasattr(expires_at, 'tzinfo')
                or not timezone.is_aware(expires_at) or expires_at <= timezone.now())):
        raise ValueError('Invalid organization membership')
    organization = Organization.objects.select_for_update().filter(pk=organization_id).first()
    if (organization is None or actor.pk == subject_id or not visible_organizations(
            actor, administrate=True, clearance=clearance).filter(pk=organization_id).exists()):
        raise PermissionDenied('Permission denied')
    if organization.policy_version != expected_version:
        raise Conflict('Organization policy version changed')
    existing = OrganizationMembership.objects.select_for_update().filter(
        organization=organization, user_id=subject_id).first()
    if existing and not visible_organizations(actor, administrate=True,
            clearance=max(clearance, existing.clearance)).filter(pk=organization_id).exists():
        raise PermissionDenied('Membership exceeds administrative clearance')
    subject = get_user_model().objects.select_for_update().filter(pk=subject_id).first()
    if subject is None or not denied and (not subject.is_active or not guard_managed_identity(
            get_user_model().objects.filter(pk=subject_id), subject).exists()):
        raise PermissionDenied('Managed identity is required')
    projects = list(Project.objects.select_for_update().filter(organization=organization).order_by('pk'))
    OrganizationMembership.objects.update_or_create(organization=organization, user=subject,
        defaults={'role': role, 'clearance': clearance, 'denied': denied,
                  'expires_at': None if denied else expires_at})
    details = {'role': role, 'clearance': clearance, 'denied': denied,
               'expires_at': None if denied or expires_at is None else expires_at.isoformat(), 'reason': reason.strip()}
    _bump_organization(organization, actor, subject_id, 'member_revoke' if denied else 'member_grant', details)
    for project in projects:
        project, libraries = _lock_project_scope(project.pk)
        _bump_project_policy(project, libraries, actor, subject_id, 'organization_membership',
            {'organization_policy_version': organization.policy_version, **details})
    return organization


@transaction.atomic
def create_project(actor, organization_id, *, name, security_level, manager_id, security_id,
                   expected_version, allow_access_requests=False, reason):
    from .provisioning import creation_binding
    if (not all(_positive_int(value) for value in (organization_id, manager_id, security_id, expected_version))
            or not _valid_description(name, reason) or type(security_level) is not int
            or not 0 <= security_level <= 3 or type(allow_access_requests) is not bool):
        raise ValueError('Invalid project creation')
    organization = Organization.objects.select_for_update().filter(pk=organization_id).first()
    if (organization is None or actor.pk in {manager_id, security_id} or manager_id == security_id
            or not visible_organizations(actor, administrate=True, clearance=security_level).filter(pk=organization_id).exists()):
        raise PermissionDenied('Independent organization approval is required')
    if organization.policy_version != expected_version:
        raise Conflict('Organization policy version changed')
    for subject_id in sorted({manager_id, security_id}):
        subject = get_user_model().objects.select_for_update().filter(pk=subject_id).first()
        if subject is None or not visible_organizations(subject, clearance=security_level).filter(pk=organization_id).exists():
            raise PermissionDenied('Managed organization membership is required')
    resource_id, approval_details = creation_binding(actor, 'project', organization_id, {
        'name': name.strip(), 'security_level': security_level, 'manager_id': manager_id,
        'security_id': security_id, 'allow_access_requests': allow_access_requests, 'reason': reason.strip()})
    project = Project.objects.create(pk=resource_id, organization=organization, name=name.strip(), security_level=security_level,
                                     allow_access_requests=allow_access_requests)
    for subject_id, role, action in ((manager_id, 'manager', 'manage'), (security_id, 'security', 'manage_acl')):
        ProjectMembership.objects.create(project=project, user_id=subject_id, role=role,
                                         clearance=security_level, scoped_actions=True)
        ProjectActionGrant.objects.create(project=project, user_id=subject_id, action=action, clearance=security_level)
    details = {'project_id': project.pk, 'name': project.name, 'security_level': security_level,
               'allow_access_requests': allow_access_requests, 'manager_id': manager_id, 'security_id': security_id,
               'initial_actions': {'manager': ['manage'], 'security': ['manage_acl']}, 'reason': reason.strip(), **approval_details}
    _bump_organization(organization, actor, manager_id, 'project_create', details)
    ProjectAccessChange.objects.create(project=project, actor=actor, subject_id=manager_id,
        policy_version=1, action='project_create', details={
            'organization_policy_version': organization.policy_version, **details})
    return project
