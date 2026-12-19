"""Authenticated, transaction-owned entry for the isolated standard cleanup pilot."""
from datetime import datetime, timedelta, timezone as datetime_timezone

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.utils import timezone

from operations.database_roles import _identifier
from .governance import GovernanceConflict
from .models import (
    DocumentDeletion, DocumentEvent, ProjectStandardAdoption,
    StandardGovernanceRevision, StandardProofProjection, StandardProofRetirement,
)
from .services import UploadRejected, _validated_process_overrides
from .deletion_approval_binding import deletion_notification_approval
from .standard_cleanup_approval import (
    cleanup_receipt_binding, verify_cleanup_approval, verify_cleanup_projection_approval,
)
from .standard_cleanup_policy import STANDARD_CLEANUP_CONTEXT_KEYS
from .standard_governance import _adoption_scope, _digest
from .standard_proof import verify_standard_proof_text
from .standard_retirement import (
    STANDARD_RETIREMENT_KINDS, STANDARD_RETIREMENT_ORIGIN, _adoption_inputs,
    _lock_retirement_scope, _persist_retirement_input, _revision_inputs, _verify_retirement_source,
)


def _notice_payload(event, operation, version):
    payload = event.payload
    if not isinstance(payload, dict):
        raise GovernanceConflict('Unknown standard cleanup notification')
    if 'reason' in payload and payload['reason'] is not None and (
            not isinstance(payload['reason'], str) or len(payload['reason']) > 500):
        raise GovernanceConflict('Unknown standard cleanup notification reason')
    controls = payload.keys() - {'reason'}
    if event.event_type == 'document.version.received':
        required = {'version_id', 'knowledge_base_id', 'sha256', 'object_key'}
        if (not required <= controls or controls - required - {'process_overrides'}
                or payload.get('version_id') != version.pk
                or payload.get('knowledge_base_id') != version.document.knowledge_base_id
                or payload.get('sha256') != version.sha256 or payload.get('object_key') != version.object_key):
            raise GovernanceConflict('Standard cleanup upload notification changed')
        if 'process_overrides' in payload:
            if not isinstance(payload['process_overrides'], dict):
                raise GovernanceConflict('Unknown standard cleanup processing controls')
            try:
                _validated_process_overrides(payload['process_overrides'])
            except UploadRejected:
                raise GovernanceConflict('Unknown standard cleanup processing controls') from None
    elif event.event_type == 'document.version.delete_core':
        approval = deletion_notification_approval(event, operation)
        if (approval.source_key != version.object_key or approval.source_sha256 != version.sha256
                or approval.source_size != version.size):
            raise GovernanceConflict('Standard cleanup deletion notification changed')
    elif event.event_type == 'document_governance':
        if 'domain' in payload:
            if (controls != {'revision', 'legal_hold', 'version_id', 'actor_id', 'domain',
                             'record_id', 'record_revision', 'operation', 'projection_invalidation_required'}
                    or payload.get('version_id') != version.pk
                    or not isinstance(payload.get('domain'), str)
                    or payload['domain'] not in {'standard-revision', 'standard-adoption'}
                    or not isinstance(payload.get('operation'), str)
                    or payload['operation'] not in {'request', 'approve', 'reject', 'revoke'}
                    or type(payload.get('projection_invalidation_required')) is not bool):
                raise GovernanceConflict('Standard cleanup proof notification changed')
            model = StandardGovernanceRevision if payload['domain'] == 'standard-revision' else ProjectStandardAdoption
            if type(payload.get('record_id')) is not int or not 0 < payload['record_id'] < 2**63:
                raise GovernanceConflict('Unknown standard cleanup notification record')
            ownership = {'version_id': version.pk} if model is StandardGovernanceRevision else {
                'standard_revision__version_id': version.pk}
            if not model.objects.filter(pk=payload.get('record_id'), **ownership).exists():
                raise GovernanceConflict('Standard cleanup notification ownership changed')
        elif controls != {'actor_id', 'revision', 'retention_until', 'legal_hold'}:
            raise GovernanceConflict('Unknown standard cleanup governance notification')
        if type(payload.get('legal_hold')) is not bool:
            raise GovernanceConflict('Unknown standard cleanup governance controls')
        if 'retention_until' in payload and payload['retention_until'] is not None:
            try:
                if not isinstance(payload['retention_until'], str):
                    raise ValueError
                stamp = datetime.fromisoformat(payload['retention_until'])
                if not timezone.is_aware(stamp):
                    raise ValueError
            except ValueError:
                raise GovernanceConflict('Unknown standard cleanup retention control') from None
    else:
        raise GovernanceConflict('Unknown standard cleanup notification')
    for field in controls & {'version_id', 'knowledge_base_id', 'request_revision', 'actor_id',
                             'policy_version', 'revision', 'record_id', 'record_revision'}:
        if type(payload[field]) is not int or not 0 < payload[field] < 2**63:
            raise GovernanceConflict('Unknown standard cleanup integer control')


def _validate_and_stage(actor, operation, version):
    revisions = list(StandardGovernanceRevision.objects.select_for_update().filter(version=version).order_by('pk'))
    adoptions = list(ProjectStandardAdoption.objects.select_for_update(of=('self',)).select_related(
        'standard_revision', 'project').filter(standard_revision__version=version).order_by('pk'))
    revision_by_id = {record.pk: record for record in revisions}
    adoption_by_id = {record.pk: record for record in adoptions}
    inputs = [(record, kind, payload, digest) for record in revisions
              for kind, payload, digest in _revision_inputs(record, version)]
    inputs.extend((record, kind, payload, digest) for record in adoptions
                  for kind, payload, digest in _adoption_inputs(record, version))
    proofs = StandardProofProjection.objects.filter(
        standard_revision__version=version) | StandardProofProjection.objects.filter(adoption__standard_revision__version=version)
    for proof in proofs.order_by('pk'):
        record = adoption_by_id.get(proof.adoption_id) if proof.adoption_id else revision_by_id.get(proof.standard_revision_id)
        if (record is None or proof.retired_at is not None or proof.schema_version != 1
                or not 0 < proof.record_revision <= record.record_revision):
            raise GovernanceConflict('Standard cleanup projection source changed')
        if proof.kind in STANDARD_RETIREMENT_KINDS:
            if proof.origin != STANDARD_RETIREMENT_ORIGIN:
                raise GovernanceConflict('Standard cleanup projection operation changed')
            verify_cleanup_projection_approval(proof, operation, version)
        elif proof.origin not in {'approval', 'reconstructed'} or proof.deletion_id is not None or proof.deletion_revision is not None:
            raise GovernanceConflict('Standard cleanup ordinary projection changed')
        if proof.adoption_id:
            if proof.kind in {'adoption_scope', 'cleanup_adoption_scope'}:
                payload, digest = _adoption_scope(record), record.scope_sha256
            elif proof.kind == 'project_snapshot':
                payload, digest = record.project_snapshot, _digest(record.project_snapshot)
            else:
                raise GovernanceConflict('Unknown standard cleanup adoption projection')
        else:
            fields = {'cleanup_source_snapshot': ('source_snapshot', 'source_metadata_sha256'),
                      'proposed_standard': ('proposed_standard', 'proposed_standard_sha256'),
                      'cleanup_proposed_standard': ('proposed_standard', 'proposed_standard_sha256'),
                      'approved_snapshot': ('approved_snapshot', 'approved_metadata_sha256'),
                      'cleanup_approved_snapshot': ('approved_snapshot', 'approved_metadata_sha256')}
            if proof.kind not in fields:
                raise GovernanceConflict('Unknown standard cleanup revision projection')
            content, fingerprint = fields[proof.kind]
            payload, digest = getattr(record, content), getattr(record, fingerprint)
        if proof.sha256 != digest:
            raise GovernanceConflict('Standard cleanup original projection digest changed')
        verify_standard_proof_text(proof.canonical_text, payload, digest, encoding=proof.encoding)
    for record, kind, payload, digest in inputs:
        _persist_retirement_input(actor, operation, record, kind, payload, digest)
    for event in DocumentEvent.objects.select_for_update().filter(version=version).order_by('pk'):
        _notice_payload(event, operation, version)


def execute_standard_proof_retirement(actor, deletion_id, expected_revision, *, schema='public'):
    """Erase DB proof payloads inside an existing transaction; never delete files."""
    if any(type(value) is not int or not 0 < value < 2**63 for value in (deletion_id, expected_revision)):
        raise ValueError('Invalid standard cleanup operation')
    namespace = _identifier(schema)
    if (not isinstance(actor, get_user_model()) or not actor.is_active
            or any(type(value) is not int or not 0 < value < 2**63 for value in (
                actor.pk, getattr(actor, '_identity_revision', None), getattr(actor, '_mfa_revision', None)))
            or settings.MCP_RAG_RECOVERY_LOCK):
        raise PermissionDenied('Standard cleanup requires current authenticated identity and MFA')
    if connection.vendor != 'postgresql' or not connection.in_atomic_block:
        raise GovernanceConflict('Standard cleanup requires an enclosing PostgreSQL transaction')
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_catalog.current_setting(key,true) FROM pg_catalog.unnest(%s::text[]) AS key',
                           [list(STANDARD_CLEANUP_CONTEXT_KEYS)])
            previous = [row[0] or '' for row in cursor.fetchall()]
            if any(previous):
                raise GovernanceConflict('Standard cleanup connection has an existing context')
        approval = DocumentDeletion.objects.filter(pk=deletion_id, requested_by_id=actor.pk).values(
            'version_id', 'requested_revision', 'identity_revision', 'mfa_revision').first()
        if approval is None:
            raise PermissionDenied('Standard cleanup is not permitted')
        if approval['requested_revision'] != expected_revision:
            raise GovernanceConflict('Standard cleanup deletion revision changed')
        if (approval['identity_revision'] != actor._identity_revision
                or approval['mfa_revision'] != actor._mfa_revision):
            raise PermissionDenied('Standard cleanup approval identity changed')
        candidate = approval['version_id']
        deadline = timezone.now() + timedelta(seconds=60)
        values = [str(actor.pk), str(actor._identity_revision), str(actor._mfa_revision),
                  str(deletion_id), str(expected_revision), str(candidate), '0', deadline.isoformat()]
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_catalog.set_config(key,value,true) FROM ROWS FROM '
                '(pg_catalog.unnest(%s::text[]),pg_catalog.unnest(%s::text[])) AS binding(key,value)',
                [list(STANDARD_CLEANUP_CONTEXT_KEYS), values])
        # A trustworthy installed receipt permits retry after file deletion.
        # The fixed SQL still rechecks its manifest and every retired skeleton.
        operation, version = _lock_retirement_scope(actor, deletion_id, expected_revision,
                                                     verify_bytes=False, schema=schema)
        approval = verify_cleanup_approval(operation, actor)
        prior_receipt = cleanup_receipt_binding(operation, approval)
        if prior_receipt is None:
            _verify_retirement_source(version)
            _validate_and_stage(actor, operation, version)
        with connection.cursor() as cursor:
            cursor.execute(f'SELECT {namespace}.mra_standard_proof_retire(%s,%s)', [deletion_id, expected_revision])
            receipt_id = cursor.fetchone()[0]
        receipt = StandardProofRetirement.objects.filter(pk=receipt_id, deletion_id=deletion_id,
            version_id=version.pk, result='retired').values(
                'id', 'deletion_id', 'deletion_revision', 'version_id', 'actor_id', 'retired_at', 'result').first()
        if (receipt is None or not timezone.is_aware(receipt['retired_at'])
                or prior_receipt is not None and receipt != prior_receipt
                or approval.continue_retirement_id is not None
                    and receipt_id != approval.continue_retirement_id
                or approval.continue_retirement_id is None and (
                    receipt['deletion_revision'] != expected_revision or receipt['actor_id'] != actor.pk)):
            raise GovernanceConflict('Standard cleanup result changed')
        receipt['retired_at'] = receipt['retired_at'].astimezone(datetime_timezone.utc).isoformat()
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_catalog.set_config(key,value,true) FROM ROWS FROM '
                '(pg_catalog.unnest(%s::text[]),pg_catalog.unnest(%s::text[])) AS binding(key,value)',
                [list(STANDARD_CLEANUP_CONTEXT_KEYS), previous])
        return receipt
