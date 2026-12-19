"""One installation-owned workspace, never a general scope/ACL repair entry."""
from contextvars import ContextVar
import hashlib
import json
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.db import connection, transaction

from identity.administration import current_administrator
from identity.installation import InstallationError, _schema_ready
from identity.models import AdministratorBinding, IdentityState, ManagedLocalIdentity, UserDeletion
from operations.recovery_gate import recovery_locked
from .audit_chain import verify_authorization_audit_chain
from .models import (AccessChange, AccessGrant, ActionGrant, InstallationWorkspace, KnowledgeBase,
                     Organization, OrganizationAccessChange, Project, ProjectAccessChange,
                     ScopeProvisionCandidate)


INSTALLATION_SCOPE_KEY = 'native-workspace-v1'
INSTALLATION_ORGANIZATION_NAME = 'MCP RAG Agent'
INSTALLATION_PROJECT_NAME = '我的工作区'
INSTALLATION_LIBRARY_NAME = '默认知识库'
_INITIAL_AUDIT = ContextVar('first_workspace_scope_audit', default=None)
_ADMIN_ACTIONS = ('read', 'upload', 'review', 'manage', 'manage_acl')


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


def _locked_administrator(user_id, identity_revision, managed_revision, binding_revision):
    if (not connection.in_atomic_block or recovery_locked()
            or any(type(value) is not int or not 1 <= value < 2**63 for value in (
                user_id, identity_revision, managed_revision, binding_revision))):
        raise InstallationError('workspace_administrator_unavailable')
    actor = get_user_model().objects.select_for_update().filter(pk=user_id, is_active=True).first()
    state = IdentityState.objects.select_for_update().filter(user_id=user_id).first()
    managed = ManagedLocalIdentity.objects.select_for_update().filter(user_id=user_id).first()
    binding = AdministratorBinding.objects.select_for_update().filter(pk=1, user_id=user_id).first()
    if (actor is None or state is None or managed is None or binding is None
            or state.revision != identity_revision or managed.revision != managed_revision
            or binding.revision != binding_revision or UserDeletion.objects.filter(user_id=user_id).exists()
            or current_administrator(actor) is None):
        raise InstallationError('workspace_administrator_unavailable')
    return actor


def _require_scopeless():
    from operations.models import QuotaBucket, QuotaReservation
    from documents.models import Document, UploadSession
    if (any(model.objects.exists() for model in (
            Organization, Project, KnowledgeBase, ScopeProvisionCandidate, InstallationWorkspace,
            QuotaBucket, QuotaReservation, Document, UploadSession))
            or AccessGrant.objects.exists() or ActionGrant.objects.exists()):
        raise InstallationError('workspace_requires_empty_business_scope')


def _manifest(actor, identity_revision, managed_revision, binding_revision, initialization_id,
              organization, project, library, resources):
    return {
        'format_version': 1, 'scope_key': INSTALLATION_SCOPE_KEY,
        'initialization_id': str(initialization_id), 'database_alias': connection.alias,
        'administrator_id': actor.pk, 'binding_id': 1, 'binding_revision': binding_revision,
        'identity_revision': identity_revision, 'managed_revision': managed_revision,
        'organization_id': organization.pk, 'project_id': project.pk, 'knowledge_base_id': library.pk,
        'organization_name': organization.name, 'project_name': project.name, 'knowledge_base_name': library.name,
        'security_level': 0, 'published': True, 'access_scope': 'project',
        'default_intake_knowledge_base_id': library.pk,
        'administrator_actions': list(_ADMIN_ACTIONS), 'resources': resources,
    }


def _emit_initial_audit(context, model, scope, resource, details):
    expected = {'scope': scope, 'scope_id': resource.pk, 'action': 'workspace_installation',
        'policy_version': 1, 'details_sha256': _digest(details)}
    context['pending'] = expected
    try:
        model.objects.create(**{scope: resource}, actor=context['actor'], subject_id=context['actor'].pk,
                             policy_version=1, action='workspace_installation', details=details)
        if context['pending'] is not None:
            raise InstallationError('workspace_initial_audit_not_verified')
    finally:
        context['pending'] = None


def consume_installation_audit(instance, *, scope):
    """Called only after ordinary digest generation AND stored-row verification.

    An absent/mismatched context has no authority: the caller must use the
    existing external anchor gate. This consumes one exact pending event.
    """
    context = _INITIAL_AUDIT.get()
    if context is None:
        return False
    blocks = connection.atomic_blocks
    expected = context['pending']
    if (not connection.in_atomic_block or transaction.get_connection() is not context['connection']
            or connection.alias != 'default' or instance._state.db != connection.alias
            or not blocks or blocks[0] is not context['outer_block']
            or not any(block is context['owner_block'] for block in blocks)
            or expected is None or scope != expected['scope']
            or getattr(instance, scope + '_id', None) != expected['scope_id']
            or instance.action != expected['action'] or instance.policy_version != expected['policy_version']
            or instance.actor_id != context['actor'].pk or instance.subject_id != context['actor'].pk
            or _digest(instance.details) != expected['details_sha256']):
        return False
    manifest = context['manifest']
    _locked_administrator(manifest['administrator_id'], manifest['identity_revision'],
        manifest['managed_revision'], manifest['binding_revision'])
    if (recovery_locked() or not InstallationWorkspace.objects.filter(
            pk=1, initialization_id=manifest['initialization_id'], created_by_id=manifest['administrator_id'],
            organization_id=manifest['organization_id'], project_id=manifest['project_id'],
            knowledge_base_id=manifest['knowledge_base_id'], manifest=manifest,
            manifest_sha256=_digest(manifest)).exists()
            or not Project.objects.filter(pk=manifest['project_id'], organization_id=manifest['organization_id'],
                security_level=0, default_intake_knowledge_base_id=manifest['knowledge_base_id']).exists()
            or not KnowledgeBase.objects.filter(pk=manifest['knowledge_base_id'], project_id=manifest['project_id'],
                security_level=0, access_scope='project', published=True,
                recovery_authorization_pending=False, recovery_content_pending=False).exists()):
        return False
    grants = list(AccessGrant.objects.filter(knowledge_base_id=manifest['knowledge_base_id']).values(
        'user_id', 'role', 'clearance', 'denied', 'scoped_actions', 'expires_at'))
    actions = list(ActionGrant.objects.filter(knowledge_base_id=manifest['knowledge_base_id']).order_by('action').values(
        'user_id', 'action', 'clearance', 'expires_at'))
    if (grants != [{'user_id': manifest['administrator_id'], 'role': 'manager', 'clearance': 0,
                   'denied': False, 'scoped_actions': True, 'expires_at': None}]
            or actions != [{'user_id': manifest['administrator_id'], 'action': action,
                            'clearance': 0, 'expires_at': None} for action in sorted(_ADMIN_ACTIONS)]):
        return False
    context['pending'] = None
    return True


def prepare_installation_workspace(*, user_id, identity_revision, managed_revision, binding_revision):
    """Caller owns the outer first-install/explicit deployment transaction."""
    if not connection.in_atomic_block or connection.alias != 'default' or _INITIAL_AUDIT.get() is not None:
        raise InstallationError('workspace_installation_transaction_required')
    _schema_ready()
    actor = _locked_administrator(user_id, identity_revision, managed_revision, binding_revision)
    _require_scopeless()
    from operations.workspace_resources import prepare_workspace_resources, workspace_resource_plan
    organization = Organization.objects.create(name=INSTALLATION_ORGANIZATION_NAME)
    project = Project.objects.create(organization=organization, name=INSTALLATION_PROJECT_NAME,
                                    security_level=0, allow_access_requests=False)
    library = KnowledgeBase.objects.create(project=project, name=INSTALLATION_LIBRARY_NAME,
        security_level=0, published=True, access_scope='project')
    project.default_intake_knowledge_base = library
    project.save(update_fields=['default_intake_knowledge_base'])
    resources = workspace_resource_plan(actor.pk, library.pk)
    initialization_id = uuid4()
    manifest = _manifest(actor, identity_revision, managed_revision, binding_revision, initialization_id,
                         organization, project, library, resources)
    receipt = InstallationWorkspace.objects.create(pk=1, initialization_id=initialization_id, created_by=actor,
        organization=organization, project=project, knowledge_base=library,
        manifest=manifest, manifest_sha256=_digest(manifest))
    context = {'connection': transaction.get_connection(), 'outer_block': connection.atomic_blocks[0],
        'owner_block': connection.atomic_blocks[-1], 'actor': actor, 'manifest': manifest, 'pending': None}
    token = _INITIAL_AUDIT.set(context)
    try:
        AccessGrant.objects.create(user=actor, knowledge_base=library, role='manager', clearance=0, scoped_actions=True)
        for action in _ADMIN_ACTIONS:
            ActionGrant.objects.create(user=actor, knowledge_base=library, action=action, clearance=0)
        if prepare_workspace_resources(actor, library) != resources:
            raise InstallationError('workspace_capacity_configuration_changed')
        details = {'scope_key': INSTALLATION_SCOPE_KEY, 'manifest': manifest, 'manifest_sha256': receipt.manifest_sha256}
        for model, scope, resource in (
                (OrganizationAccessChange, 'organization', organization),
                (ProjectAccessChange, 'project', project), (AccessChange, 'knowledge_base', library)):
            _emit_initial_audit(context, model, scope, resource, details)
        _locked_administrator(user_id, identity_revision, managed_revision, binding_revision)
    finally:
        _INITIAL_AUDIT.reset(token)
    return {'initialization_id': str(initialization_id), 'organization_id': organization.pk,
        'project_id': project.pk, 'knowledge_base_id': library.pk, 'manifest_sha256': receipt.manifest_sha256,
        'authorization_trust': 'pending', 'business_ready': False}


def installation_workspace():
    receipt = InstallationWorkspace.objects.select_related('knowledge_base', 'project').filter(pk=1).first()
    if (receipt is None or _digest(receipt.manifest) != receipt.manifest_sha256
            or receipt.manifest.get('scope_key') != INSTALLATION_SCOPE_KEY
            or receipt.manifest.get('initialization_id') != str(receipt.initialization_id)
            or receipt.manifest.get('administrator_id') != receipt.created_by_id
            or receipt.manifest.get('organization_id') != receipt.organization_id
            or receipt.manifest.get('project_id') != receipt.project_id
            or receipt.manifest.get('knowledge_base_id') != receipt.knowledge_base_id
            or receipt.project.organization_id != receipt.organization_id
            or receipt.knowledge_base.project_id != receipt.project_id
            or receipt.project.default_intake_knowledge_base_id != receipt.knowledge_base_id):
        raise InstallationError('workspace_scope_unavailable')
    for model, scope, resource_id in (
            (OrganizationAccessChange, 'organization', receipt.organization_id),
            (ProjectAccessChange, 'project', receipt.project_id),
            (AccessChange, 'knowledge_base', receipt.knowledge_base_id)):
        first = model.objects.filter(**{scope + '_id': resource_id}, policy_version=1,
            action='workspace_installation', actor_id=receipt.created_by_id, subject_id=receipt.created_by_id).first()
        if (first is None or first.details != {'scope_key': INSTALLATION_SCOPE_KEY,
                'manifest': receipt.manifest, 'manifest_sha256': receipt.manifest_sha256}
                or not verify_authorization_audit_chain(scope, resource_id)):
            raise InstallationError('workspace_scope_audit_unavailable')
    return receipt


def prepare_new_user_intake(actor, subject):
    """New-user call path only; never rewrites an existing person's grants."""
    from operations.workspace_resources import prepare_user_upload_resources
    if not connection.in_atomic_block or recovery_locked() or current_administrator(actor) is None:
        raise PermissionError('Current administrator transaction required')
    receipt = installation_workspace()
    # Identity rows have already been locked by create_local_user. Keep scope
    # order organization -> project -> library -> direct grant -> budget.
    Organization.objects.select_for_update().get(pk=receipt.organization_id)
    project = Project.objects.select_for_update().get(pk=receipt.project_id)
    library = KnowledgeBase.objects.select_for_update().get(pk=receipt.knowledge_base_id)
    if (subject.pk == actor.pk or not subject.is_active
            or library.recovery_authorization_pending or library.recovery_content_pending
            or project.default_intake_knowledge_base_id != library.pk
            or library.access_scope != 'project' or library.security_level < project.security_level
            or AccessGrant.objects.filter(user=subject, knowledge_base=library).exists()
            or ActionGrant.objects.filter(user=subject, knowledge_base=library).exists()):
        raise InstallationError('workspace_new_user_intake_unavailable')
    from operations.authorization_gate import require_authorization_anchor
    require_authorization_anchor('knowledge_base', library.pk)
    AccessGrant.objects.create(user=subject, knowledge_base=library,
        role='uploader', clearance=library.security_level, scoped_actions=True)
    ActionGrant.objects.create(user=subject, knowledge_base=library,
                              action='upload', clearance=library.security_level)
    prepare_user_upload_resources(actor, subject, library)
    library.policy_version += 1
    library.save(update_fields=['policy_version'])
    AccessChange.objects.create(knowledge_base=library, actor=actor, subject_id=subject.pk,
        policy_version=library.policy_version, action='workspace_intake_user', details={
            'initialization_id': str(receipt.initialization_id), 'role': 'uploader',
            'scoped_actions': True, 'actions': ['upload'], 'clearance': library.security_level,
            'reason': 'Administrator created an ordinary upload-only workspace user'})
