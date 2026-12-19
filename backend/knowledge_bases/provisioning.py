"""Inert scope candidates and independently signed, one-time creation approval."""
import base64
import hashlib
import json
from contextvars import ContextVar
from datetime import timedelta
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.db.models import Max
from django.utils import timezone

from identity.mfa import guard_managed_identity
from identity.models import IdentityState
from operations.authorization_anchor import AnchorVerificationError, _read_envelope, _unique_pairs, _utc
from operations.authorization_gate import (
    anchor_gate_enabled, _read_bounded, _trust_entries, require_authorization_anchor, latch_anchor_fault,
)
from .models import (Organization, Project, KnowledgeBase, ScopeProvisionCandidate,
                     OrganizationAccessChange, ProjectAccessChange, AccessChange)


_MODELS = {'organization': Organization, 'project': Project, 'knowledge_base': KnowledgeBase}
_CONTEXT = ContextVar('approved_scope_creation', default=None)
_FIELDS = {
    'organization': {'name', 'administrator_id', 'clearance', 'reason'},
    'project': {'name', 'security_level', 'manager_id', 'security_id', 'allow_access_requests', 'reason'},
    'knowledge_base': {'name', 'security_level', 'published', 'access_scope', 'reason'},
}


class ScopeProvisionError(RuntimeError):
    """Candidate or independent approval cannot authorize scope creation."""


def _canonical(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(',', ':'), allow_nan=False).encode('utf-8')
    except (ValueError, TypeError, RecursionError):
        raise ScopeProvisionError('scope_candidate_invalid') from None


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _positive(value):
    return type(value) is int and 1 <= value <= 2**63 - 1


def _deployment():
    config = getattr(settings, 'MCP_RAG_SCOPE_PROVISIONING', {})
    if not isinstance(config, dict) or set(config) != {
            'deployment_id', 'dataset_id', 'bootstrap_requester_ids',
            'bootstrap_approver_ids', 'bootstrap_organization_ids'}:
        raise ScopeProvisionError('scope_deployment_configuration_missing')
    for key in ('deployment_id', 'dataset_id'):
        if (not isinstance(config[key], str) or not config[key].strip() or len(config[key]) > 128
                or any(ord(char) < 32 or ord(char) == 127 for char in config[key])):
            raise ScopeProvisionError('scope_deployment_configuration_invalid')
    for key in ('bootstrap_requester_ids', 'bootstrap_approver_ids', 'bootstrap_organization_ids'):
        if (not isinstance(config[key], list) or len(config[key]) > 32
                or any(not _positive(value) for value in config[key])
                or len(set(config[key])) != len(config[key])):
            raise ScopeProvisionError('scope_deployment_configuration_invalid')
    if len(config['bootstrap_organization_ids']) > 1:
        raise ScopeProvisionError('scope_bootstrap_allows_only_first_organization')
    if set(config['bootstrap_requester_ids']) & set(config['bootstrap_approver_ids']):
        raise ScopeProvisionError('scope_bootstrap_roles_must_be_independent')
    return json.loads(_canonical(config))


def _human(actor):
    if not isinstance(actor, get_user_model()):
        raise PermissionDenied('Current managed human identity required')
    current = guard_managed_identity(get_user_model().objects.select_for_update(nowait=True).filter(
        pk=actor.pk, is_active=True), actor).first()
    if (current is None or hasattr(actor, '_identity_revision') and not IdentityState.objects.filter(
            user=current, revision=actor._identity_revision).exists()):
        raise PermissionDenied('Current managed human identity required')
    return current


def _metadata(scope, metadata):
    from .library_governance import _valid_description
    if (not isinstance(scope, str) or scope not in _FIELDS or not isinstance(metadata, dict) or set(metadata) != _FIELDS[scope]
            or not _valid_description(metadata['name'], metadata['reason'])
            or metadata['name'] != metadata['name'].strip()
            or metadata['reason'] != metadata['reason'].strip()):
        raise ScopeProvisionError('scope_metadata_invalid')
    level = metadata['clearance'] if scope == 'organization' else metadata['security_level']
    if type(level) is not int or not 0 <= level <= 3:
        raise ScopeProvisionError('scope_metadata_invalid')
    if scope == 'organization' and not _positive(metadata['administrator_id']):
        raise ScopeProvisionError('scope_metadata_invalid')
    if scope == 'project' and (
            not _positive(metadata['manager_id']) or not _positive(metadata['security_id'])
            or metadata['manager_id'] == metadata['security_id']
            or type(metadata['allow_access_requests']) is not bool):
        raise ScopeProvisionError('scope_metadata_invalid')
    if scope == 'knowledge_base' and (metadata['published'] is not False or metadata['access_scope'] != 'project'):
        raise ScopeProvisionError('scope_metadata_invalid')
    return json.loads(_canonical(metadata))


def _authority(actor, scope, parent_id, metadata, config, *, approve=False):
    from .organization_governance import visible_organizations
    from .services import _project_decider
    actor = _human(actor)
    if scope == 'organization':
        ids = config['bootstrap_approver_ids' if approve else 'bootstrap_requester_ids']
        if parent_id is not None or actor.pk not in ids or not actor.has_perm('knowledge_bases.provision_organization'):
            raise PermissionDenied('Independent deployment bootstrap authority required')
        return {}
    if not _positive(parent_id):
        raise ScopeProvisionError('scope_parent_invalid')
    if scope == 'project':
        parent = Organization.objects.select_for_update(nowait=True).get(pk=parent_id)
        if not visible_organizations(actor, administrate=True, clearance=metadata['security_level']).filter(pk=parent_id).exists():
            raise PermissionDenied('Current organization creation authority required')
        return {'organization': parent.policy_version}
    parent = Project.objects.select_for_update(nowait=True).get(pk=parent_id)
    organization = Organization.objects.select_for_update(nowait=True).get(pk=parent.organization_id)
    if (metadata['security_level'] < parent.security_level
            or not _project_decider(actor, parent_id, high_risk=approve, clearance=metadata['security_level'])):
        raise PermissionDenied('Current project creation authority required')
    return {'organization': organization.policy_version, 'project': parent.policy_version}


def _reserve_id(scope):
    model = _MODELS[scope]
    table = model._meta.db_table
    with connection.cursor() as cursor:
        if connection.vendor == 'postgresql':
            cursor.execute("SELECT nextval(pg_get_serial_sequence(%s, 'id'))", [table])
            return cursor.fetchone()[0]
        if connection.vendor == 'sqlite' and settings.LOCAL_MODE:
            # SQLite's own allocator is advanced in the same write transaction;
            # ordinary auto-ID creation therefore skips this reserved number.
            cursor.execute('SELECT seq FROM sqlite_sequence WHERE name = %s', [table])
            row = cursor.fetchone()
            reserved = ScopeProvisionCandidate.objects.filter(scope=scope).aggregate(value=Max('resource_id'))['value'] or 0
            current = model.objects.aggregate(value=Max('pk'))['value'] or 0
            value = max(row[0] if row else 0, reserved, current) + 1
            if not _positive(value):
                raise ScopeProvisionError('scope_id_exhausted')
            if row:
                cursor.execute('UPDATE sqlite_sequence SET seq = %s WHERE name = %s', [value, table])
            else:
                cursor.execute('INSERT INTO sqlite_sequence(name, seq) VALUES (%s, %s)', [table, value])
            return value
    raise ScopeProvisionError('scope_id_allocator_unavailable')


def _snapshot(candidate):
    initial_grants = []
    if candidate.scope == 'organization':
        initial_grants = [{'user_id': candidate.metadata['administrator_id'], 'role': 'security',
            'clearance': candidate.metadata['clearance'], 'scoped_actions': False, 'expires_at': None}]
    elif candidate.scope == 'project':
        initial_grants = [{'user_id': candidate.metadata[key], 'role': role,
            'clearance': candidate.metadata['security_level'], 'scoped_actions': True,
            'actions': [action], 'expires_at': None}
            for key, role, action in (('manager_id', 'manager', 'manage'), ('security_id', 'security', 'manage_acl'))]
    return {'schema_version': 1, 'candidate_id': str(candidate.pk), 'revision': candidate.revision,
        'scope': candidate.scope, 'resource_id': candidate.resource_id,
        'deployment_id': candidate.deployment_id, 'dataset_id': candidate.dataset_id,
        'parent_id': candidate.parent_id, 'parent_versions': candidate.parent_versions,
        'requester_id': candidate.requested_by_id, 'owner_id': candidate.owner_id,
        'metadata': candidate.metadata, 'initial_grants': initial_grants, 'initial_policy_version': 1,
        'created_at': candidate.created_at.isoformat(), 'expires_at': candidate.expires_at.isoformat()}


def _validate_candidate(candidate, config):
    if (candidate.snapshot != _snapshot(candidate) or _digest(candidate.snapshot) != candidate.snapshot_sha256
            or candidate.deployment_id != config['deployment_id'] or candidate.dataset_id != config['dataset_id']):
        raise ScopeProvisionError('scope_candidate_binding_changed')
    _metadata(candidate.scope, candidate.metadata)
    _human(candidate.owner)


@transaction.atomic
def request_scope_candidate(actor, *, scope, parent_id, owner_id, metadata, expires_at):
    config = _deployment()
    metadata = _metadata(scope, metadata)
    if not _positive(owner_id):
        raise ScopeProvisionError('scope_owner_invalid')
    now = timezone.now()
    if (not hasattr(expires_at, 'utcoffset') or expires_at.utcoffset() != timedelta(0)
            or not now < expires_at <= now + timedelta(hours=24)):
        raise ScopeProvisionError('scope_expiry_invalid')
    parent_versions = _authority(actor, scope, parent_id, metadata, config)
    if scope == 'organization' and Organization.objects.exists():
        raise ScopeProvisionError('scope_bootstrap_already_initialized')
    owner = get_user_model().objects.get(pk=owner_id)
    _human(owner)
    if scope != 'organization':
        require_authorization_anchor('organization' if scope == 'project' else 'project', parent_id)
    candidate = ScopeProvisionCandidate(id=uuid4(), scope=scope, resource_id=_reserve_id(scope),
        deployment_id=config['deployment_id'], dataset_id=config['dataset_id'],
        parent_id=parent_id, parent_versions=parent_versions, requested_by=actor, owner=owner,
        metadata=metadata, created_at=now, expires_at=expires_at)
    candidate.snapshot = _snapshot(candidate)
    candidate.snapshot_sha256 = _digest(candidate.snapshot)
    candidate.save(force_insert=True)
    return candidate


def _locked_candidate(candidate_id):
    try:
        identifier = UUID(str(candidate_id))
    except (ValueError, TypeError, AttributeError):
        raise ScopeProvisionError('scope_candidate_unavailable') from None
    return ScopeProvisionCandidate.objects.select_for_update().get(pk=identifier)


@transaction.atomic
def export_scope_candidate(actor, candidate_id):
    candidate = _locked_candidate(candidate_id)
    config = _deployment()
    _validate_candidate(candidate, config)
    try:
        _authority(actor, candidate.scope, candidate.parent_id, candidate.metadata, config)
    except PermissionDenied:
        _authority(actor, candidate.scope, candidate.parent_id, candidate.metadata, config, approve=True)
    if candidate.status != 'pending' or timezone.now() >= candidate.expires_at:
        raise ScopeProvisionError('scope_candidate_not_pending')
    return {'candidate': candidate.snapshot, 'candidate_sha256': candidate.snapshot_sha256,
            'resource_created': False, 'approval_required': True}


@transaction.atomic
def cancel_scope_candidate(actor, candidate_id):
    candidate = _locked_candidate(candidate_id)
    config = _deployment()
    _validate_candidate(candidate, config)
    _authority(actor, candidate.scope, candidate.parent_id, candidate.metadata, config)
    if candidate.status not in {'pending', 'cancelled', 'expired'}:
        raise ScopeProvisionError('scope_candidate_already_consumed')
    if candidate.status == 'pending':
        candidate.status = 'expired' if timezone.now() >= candidate.expires_at else 'cancelled'
        candidate.closed_by, candidate.closed_at = actor, timezone.now()
        candidate.save(update_fields=['status', 'closed_by', 'closed_at'])
    return candidate


def _approval(raw, candidate, entry, baseline_sha256):
    fields = {'schema_version', 'purpose', 'deployment_id', 'dataset_id', 'candidate_id', 'revision',
              'scope', 'resource_id', 'candidate_sha256', 'baseline_sha256', 'approver_id',
              'issuer', 'key_id', 'approved_at', 'expires_at'}
    try:
        if not isinstance(raw, bytes) or not 1 <= len(raw) <= 65536:
            raise ValueError
        envelope = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs)
        if not isinstance(envelope, dict) or set(envelope) != {'payload', 'signature'}:
            raise ValueError
        payload = envelope['payload']
        if not isinstance(payload, dict) or set(payload) != fields:
            raise ValueError
        key = load_pem_public_key(_read_bounded(entry['public_key_file'], 8192))
        if not isinstance(key, Ed25519PublicKey):
            raise ValueError
        canonical = _canonical(payload)
        key.verify(base64.b64decode(envelope['signature'], validate=True), canonical)
    except (ValueError, TypeError, UnicodeError, RecursionError, InvalidSignature):
        raise ScopeProvisionError('scope_approval_signature_invalid') from None
    expected = {'schema_version': 1, 'purpose': 'scope-provision-v1',
        'deployment_id': candidate.deployment_id, 'dataset_id': candidate.dataset_id,
        'candidate_id': str(candidate.pk), 'revision': candidate.revision, 'scope': candidate.scope,
        'resource_id': candidate.resource_id, 'candidate_sha256': candidate.snapshot_sha256,
        'baseline_sha256': baseline_sha256, 'key_id': entry['expected']['key_id']}
    if (any(type(payload[key]) is not type(value) or payload[key] != value for key, value in expected.items())
            or not _positive(payload['approver_id']) or payload['approver_id'] == candidate.requested_by_id
            or not isinstance(payload['issuer'], str) or not payload['issuer'].strip() or len(payload['issuer']) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in payload['issuer'])):
        raise ScopeProvisionError('scope_approval_binding_invalid')
    now = timezone.now()
    approved, expiry = _utc(payload['approved_at']), _utc(payload['expires_at'])
    if not candidate.created_at <= approved <= now + timedelta(seconds=5) or not now < expiry <= candidate.expires_at:
        raise ScopeProvisionError('scope_approval_expired')
    return payload, hashlib.sha256(canonical).hexdigest()


def _signed_creation_material(candidate, approval_raw):
    trust_path = getattr(settings, 'MCP_RAG_AUTHORIZATION_ANCHOR_TRUST_FILE', '')
    trust_raw = _read_bounded(trust_path, 1024 * 1024)
    try:
        entry = _trust_entries(trust_raw).get((candidate.scope, candidate.resource_id))
        if entry is None:
            raise ScopeProvisionError('scope_empty_baseline_missing')
        baseline_raw = _read_bounded(entry['anchor_file'], 65536)
        baseline, baseline_sha256 = _read_envelope(baseline_raw,
            _read_bounded(entry['public_key_file'], 8192), entry['expected'], entry['minimum_sequence'])
    except AnchorVerificationError:
        latch_anchor_fault()
        raise ScopeProvisionError('scope_empty_baseline_invalid') from None
    if (baseline['event_count'] != 0 or baseline['scope_policy_version'] != 1
            or baseline['deployment_id'] != candidate.deployment_id or baseline['dataset_id'] != candidate.dataset_id):
        raise ScopeProvisionError('scope_empty_baseline_invalid')
    approval, approval_sha256 = _approval(approval_raw, candidate, entry, baseline_sha256)
    return approval, approval_sha256, baseline_sha256, (trust_path, trust_raw, entry['anchor_file'], baseline_raw)


def creation_binding(actor, scope, parent_id, metadata):
    """Existing creation services call this before allocating any usable scope."""
    context = _CONTEXT.get()
    if context is None:
        if anchor_gate_enabled():
            raise ScopeProvisionError('scope_signed_candidate_required')
        return None, {}
    if (not isinstance(context, dict) or set(context) != {'candidate_id', 'approval_raw'}
            or not isinstance(context['approval_raw'], bytes)
            or not transaction.get_connection().in_atomic_block or not anchor_gate_enabled()):
        raise ScopeProvisionError('scope_signed_candidate_required')
    candidate = _locked_candidate(context['candidate_id'])
    if candidate.scope != scope or candidate.parent_id != parent_id or candidate.metadata != metadata:
        raise ScopeProvisionError('scope_creation_parameters_changed')
    config = _deployment()
    _validate_candidate(candidate, config)
    parent_versions = _authority(actor, scope, parent_id, metadata, config)
    _authority(candidate.requested_by, scope, parent_id, metadata, config)
    if candidate.status != 'pending' or timezone.now() >= candidate.expires_at:
        raise ScopeProvisionError('scope_candidate_not_pending')
    if parent_versions != candidate.parent_versions:
        raise ScopeProvisionError('scope_parent_policy_changed')
    if scope == 'organization' and (candidate.resource_id not in config['bootstrap_organization_ids']
                                    or Organization.objects.exists()):
        raise ScopeProvisionError('scope_bootstrap_not_available')
    if _MODELS[scope].objects.filter(pk=candidate.resource_id).exists():
        raise ScopeProvisionError('scope_reserved_id_occupied')
    approval, approval_sha256, baseline_sha256, material = _signed_creation_material(candidate, context['approval_raw'])
    approver = get_user_model().objects.get(pk=approval['approver_id'])
    _authority(approver, scope, parent_id, metadata, config, approve=True)
    if scope != 'organization':
        require_authorization_anchor('organization' if scope == 'project' else 'project', parent_id)
    # Consuming in the common service transaction prevents a caller with valid
    # raw approval from creating through a legacy entry without consuming it.
    candidate.status = 'consumed'
    candidate.approved_by, candidate.executed_by = approver, actor
    candidate.approval_sha256, candidate.baseline_sha256 = approval_sha256, baseline_sha256
    candidate.consumed_at = timezone.now()
    candidate.save(update_fields=['status', 'approved_by', 'executed_by', 'approval_sha256', 'baseline_sha256', 'consumed_at'])
    if (_read_bounded(material[0], 1024 * 1024) != material[1]
            or _read_bounded(material[2], 65536) != material[3]):
        raise ScopeProvisionError('scope_trust_changed_during_creation')
    return candidate.resource_id, {'candidate_id': str(candidate.pk), 'candidate_revision': candidate.revision,
        'candidate_sha256': candidate.snapshot_sha256, 'approval_sha256': approval_sha256,
        'baseline_sha256': baseline_sha256, 'owner_id': candidate.owner_id,
        'approver_id': candidate.approved_by_id, 'requester_id': candidate.requested_by_id}


def finalize_scope_creation(instance, scope):
    """Reverify raw approval at the actual first-event boundary, for every entry."""
    if instance.policy_version != 1 or instance.action != {
            'organization': 'organization_create', 'project': 'project_create',
            'knowledge_base': 'library_create'}[scope]:
        return
    if not anchor_gate_enabled() and 'candidate_id' not in instance.details:
        return
    context = _CONTEXT.get()
    if (not isinstance(context, dict) or set(context) != {'candidate_id', 'approval_raw'}
            or str(context['candidate_id']) != instance.details.get('candidate_id')):
        raise ScopeProvisionError('scope_signed_candidate_required')
    candidate = _locked_candidate(context['candidate_id'])
    config = _deployment()
    _validate_candidate(candidate, config)
    approval, approval_sha256, baseline_sha256, material = _signed_creation_material(candidate, context['approval_raw'])
    if (candidate.status != 'consumed' or candidate.scope != scope
            or candidate.resource_id != getattr(instance, scope + '_id')
            or candidate.executed_by_id != instance.actor_id
            or candidate.approved_by_id != approval['approver_id']
            or candidate.approval_sha256 != approval_sha256 or candidate.baseline_sha256 != baseline_sha256
            or instance.details.get('candidate_sha256') != candidate.snapshot_sha256
            or instance.details.get('approval_sha256') != approval_sha256
            or instance.details.get('baseline_sha256') != baseline_sha256):
        raise ScopeProvisionError('scope_consumption_receipt_invalid')
    for actor, approve in ((instance.actor, False), (candidate.requested_by, False), (candidate.approved_by, True)):
        _authority(actor, scope, candidate.parent_id, candidate.metadata, config, approve=approve)
    if (_read_bounded(material[0], 1024 * 1024) != material[1]
            or _read_bounded(material[2], 65536) != material[3]):
        raise ScopeProvisionError('scope_trust_changed_during_creation')


@transaction.atomic
def provision_scope_candidate(actor, candidate_id, approval_raw):
    from .organization_governance import provision_organization, create_project
    from .library_governance import create_project_library
    if not anchor_gate_enabled():
        raise ScopeProvisionError('scope_anchor_gate_required')
    candidate = _locked_candidate(candidate_id)
    config = _deployment()
    _validate_candidate(candidate, config)
    parent_versions = _authority(actor, candidate.scope, candidate.parent_id, candidate.metadata, config)
    _authority(candidate.requested_by, candidate.scope, candidate.parent_id, candidate.metadata, config)
    if candidate.status == 'consumed':
        if not candidate.approved_by_id:
            raise ScopeProvisionError('scope_consumption_receipt_invalid')
        _authority(candidate.approved_by, candidate.scope, candidate.parent_id, candidate.metadata, config, approve=True)
        require_authorization_anchor(candidate.scope, candidate.resource_id)
        model = {'organization': OrganizationAccessChange, 'project': ProjectAccessChange,
                 'knowledge_base': AccessChange}[candidate.scope]
        first = model.objects.filter(**{candidate.scope + '_id': candidate.resource_id}, policy_version=1).first()
        if (first is None or first.actor_id != candidate.executed_by_id
                or first.details.get('candidate_id') != str(candidate.pk)
                or first.details.get('candidate_sha256') != candidate.snapshot_sha256
                or first.details.get('approval_sha256') != candidate.approval_sha256
                or first.details.get('baseline_sha256') != candidate.baseline_sha256
                or first.details.get('approver_id') != candidate.approved_by_id):
            raise ScopeProvisionError('scope_consumption_receipt_invalid')
        return _MODELS[candidate.scope].objects.get(pk=candidate.resource_id)
    if candidate.status != 'pending' or timezone.now() >= candidate.expires_at:
        raise ScopeProvisionError('scope_candidate_not_pending')
    if parent_versions != candidate.parent_versions:
        raise ScopeProvisionError('scope_parent_policy_changed')
    if candidate.scope == 'organization' and candidate.resource_id not in config['bootstrap_organization_ids']:
        raise PermissionDenied('This organization ID is not approved for deployment bootstrap')
    if candidate.scope == 'organization' and Organization.objects.exists():
        raise ScopeProvisionError('scope_bootstrap_already_initialized')
    if _MODELS[candidate.scope].objects.filter(pk=candidate.resource_id).exists():
        raise ScopeProvisionError('scope_reserved_id_occupied')
    approval, approval_sha256, baseline_sha256, material = _signed_creation_material(candidate, approval_raw)
    approver = get_user_model().objects.get(pk=approval['approver_id'])
    _authority(approver, candidate.scope, candidate.parent_id, candidate.metadata, config, approve=True)
    candidate.approved_by = approver
    if candidate.scope != 'organization':
        require_authorization_anchor('organization' if candidate.scope == 'project' else 'project', candidate.parent_id)
    token = _CONTEXT.set({'candidate_id': str(candidate.pk), 'approval_raw': approval_raw})
    try:
        if candidate.scope == 'organization':
            resource = provision_organization(actor, **candidate.metadata)
        elif candidate.scope == 'project':
            resource = create_project(actor, candidate.parent_id,
                expected_version=candidate.parent_versions['organization'], **candidate.metadata)
        else:
            resource = create_project_library(actor, candidate.parent_id,
                expected_project_version=candidate.parent_versions['project'],
                **{key: value for key, value in candidate.metadata.items() if key not in {'published', 'access_scope'}})
    finally:
        _CONTEXT.reset(token)
    if (_read_bounded(material[0], 1024 * 1024) != material[1]
            or _read_bounded(material[2], 65536) != material[3]):
        raise ScopeProvisionError('scope_trust_changed_during_creation')
    require_authorization_anchor(candidate.scope, resource.pk)
    if timezone.now() >= min(candidate.expires_at, _utc(approval['expires_at'])):
        raise ScopeProvisionError('scope_approval_expired')
    candidate.refresh_from_db()
    if candidate.status != 'consumed' or candidate.executed_by_id != actor.pk:
        raise ScopeProvisionError('scope_consumption_receipt_invalid')
    return resource
