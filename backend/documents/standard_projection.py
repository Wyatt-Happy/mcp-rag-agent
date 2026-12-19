"""Persist exact, sensitive digest inputs under the existing approval locks."""
from django.db import transaction

from .governance import GovernanceConflict
from .models import ProjectStandardAdoption, StandardGovernanceRevision, StandardProofProjection
from .standard_proof import STANDARD_PROOF_ENCODING, standard_proof_text, verify_standard_proof_text


STANDARD_SNAPSHOT_FIELDS = {
    'document': {'id', 'knowledge_base_id', 'name', 'standard_number', 'equipment_tag',
                 'discipline', 'content_category', 'created_by_id', 'created_at'},
    'version': {'id', 'document_id', 'version', 'sha256', 'size', 'object_key', 'status',
                'standard_number', 'equipment_tag', 'discipline', 'content_category', 'effective_from',
                'effective_to', 'metadata', 'retention_until', 'legal_hold', 'legal_hold_reason',
                'legal_hold_set_by_id', 'legal_hold_set_at', 'governance_revision', 'created_at'},
    'project': {'id', 'organization_id', 'name', 'security_level', 'allow_access_requests',
                'policy_version', 'audit_start_version'},
    'library': {'id', 'project_id', 'security_level', 'published', 'access_scope', 'policy_version',
                'recovery_authorization_pending', 'recovery_content_pending'},
}


def _snapshot_schema(snapshot):
    if not isinstance(snapshot, dict) or set(snapshot) != {
            'document', 'version', 'project', 'library', 'source_uploaders', 'effective_standard_number'}:
        raise GovernanceConflict('Unknown standard snapshot schema')
    for name, fields in STANDARD_SNAPSHOT_FIELDS.items():
        if not isinstance(snapshot[name], dict) or set(snapshot[name]) != fields:
            raise GovernanceConflict('Unknown standard snapshot fields')


def _persist_projection(actor, record, version, *, origin):
    from .standard_governance import (
        _adoption_scope, _digest, _independent_reviewer, _project_snapshot,
        _require_adoption_approval, _revision_current, _source_snapshot, _standard,
    )
    if not transaction.get_connection().in_atomic_block or origin not in {'approval', 'reconstructed'}:
        raise GovernanceConflict('Standard projection requires a controlled transaction')
    adoption = isinstance(record, ProjectStandardAdoption)
    if not adoption and not isinstance(record, StandardGovernanceRevision):
        raise GovernanceConflict('Unknown standard projection source')
    if record.retired_at is not None or adoption and record.standard_revision.retired_at is not None:
        raise GovernanceConflict('Standard proof has been retired')
    standard = record.standard_revision.proposed_standard if adoption else record.proposed_standard
    try:
        if _digest(_standard(standard)) != _digest(standard):
            raise GovernanceConflict('Standard proposal is not the controlled schema')
    except ValueError:
        raise GovernanceConflict('Standard proposal is not the controlled schema') from None
    _snapshot_schema(_source_snapshot(version))
    _independent_reviewer(actor, version, record.requested_by_id, record.project_id if adoption else None)
    if (record.status != 'approved' or record.decided_by_id is None or record.decided_at is None
            or record.decided_by_id == record.requested_by_id
            or origin == 'approval' and record.decided_by_id != actor.pk):
        raise GovernanceConflict('Standard projection source is not approved')
    if adoption:
        _snapshot_schema(record.standard_revision.approved_snapshot)
        _require_adoption_approval(record, version)
        if _project_snapshot(record.project) != record.project_snapshot:
            raise GovernanceConflict('Standard project snapshot changed')
        payloads = [('adoption_scope', _adoption_scope(record), record.scope_sha256),
                    ('project_snapshot', record.project_snapshot, _digest(record.project_snapshot))]
        target = {'adoption_id': record.pk, 'standard_revision_id': None}
    else:
        _snapshot_schema(record.approved_snapshot)
        if not _revision_current(record, version):
            raise GovernanceConflict('Standard approval is no longer current')
        payloads = [('approved_snapshot', record.approved_snapshot, record.approved_metadata_sha256),
                    ('proposed_standard', record.proposed_standard, record.proposed_standard_sha256)]
        target = {'standard_revision_id': record.pk, 'adoption_id': None}
    ids = []
    for kind, payload, digest in payloads:
        canonical = standard_proof_text(payload, digest)
        row = StandardProofProjection.objects.filter(
            **target, record_revision=record.record_revision, kind=kind).first()
        if row is not None:
            if (row.origin not in {'approval', 'reconstructed'} or row.retired_at is not None
                    or row.deletion_id is not None or row.deletion_revision is not None
                    or row.schema_version != 1 or row.sha256 != digest):
                raise GovernanceConflict('Standard projection changed')
            verify_standard_proof_text(row.canonical_text, payload, digest, encoding=row.encoding)
        else:
            row = StandardProofProjection.objects.create(
                **target, record_revision=record.record_revision, kind=kind,
                encoding=STANDARD_PROOF_ENCODING, schema_version=1,
                canonical_text=canonical, sha256=digest, origin=origin, generated_by=actor)
        ids.append(row.pk)
    return ids


@transaction.atomic
def reconstruct_standard_projection(actor, record_id, *, adoption=False, expected_revision):
    """Explicit conversion of current approval evidence; no ordinary-read backfill."""
    from .standard_governance import _lock_scope
    if (type(record_id) is not int or record_id<1 or type(adoption) is not bool
            or type(expected_revision) is not int or expected_revision<1):
        raise ValueError('Invalid standard projection source')
    model = ProjectStandardAdoption if adoption else StandardGovernanceRevision
    candidate = model.objects.filter(pk=record_id).first()
    if candidate is None:
        raise PermissionError('Not found')
    version_id = candidate.standard_revision.version_id if adoption else candidate.version_id
    version = _lock_scope(actor, version_id, requested_by_id=candidate.requested_by_id,
                          project_id=candidate.project_id if adoption else None)
    if adoption:
        StandardGovernanceRevision.objects.select_for_update().get(pk=candidate.standard_revision_id)
    record = model.objects.select_for_update().get(pk=record_id)
    if record.record_revision != expected_revision:
        raise GovernanceConflict('Standard projection source revision changed')
    return _persist_projection(actor, record, version, origin='reconstructed')
