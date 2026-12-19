"""Controlled standard revisions and project records, without automatic exemptions."""
import hashlib
import json
import re
from datetime import date, datetime, timezone as datetime_timezone

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from knowledge_bases.models import KnowledgeBase, Project
from knowledge_bases.services import visible_projects, visible_to
from .governance import GovernanceConflict
from .models import Document, DocumentEvent, DocumentVersion, ProjectStandardAdoption, StandardGovernanceRevision
from .verification import ObjectVerificationError, verify_private_object


CODE_RE = re.compile(r'[A-Z][A-Z0-9_-]{0,63}\Z')


def _positive(value):
    return type(value) is int and value > 0


def _reason(value):
    if not isinstance(value, str) or not 0 < len(value.strip()) <= 500:
        raise ValueError('A decision reason is required')
    return value.strip()


def _moment(value):
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError('A zoned timestamp is required')
    try:
        result = parse_datetime(value)
    except ValueError:
        result = None
    if result is None or not timezone.is_aware(result):
        raise ValueError('A zoned timestamp is required')
    return result.astimezone(datetime_timezone.utc)


def _code(value):
    if not isinstance(value, str) or CODE_RE.fullmatch(value) is None:
        raise ValueError('An explicit managed code is required')
    return value


def _codes(value):
    if not isinstance(value, list) or not 0 < len(value) <= 100:
        raise ValueError('An explicit managed scope is required')
    result = sorted({_code(item) for item in value})
    if len(result) != len(value):
        raise ValueError('Duplicate scope codes are not allowed')
    return result


def _standard(value):
    if not isinstance(value, dict) or set(value) != {
            'standard_number', 'effective_from', 'effective_to', 'region_codes', 'purpose_codes'}:
        raise ValueError('Invalid controlled standard fields')
    number = value['standard_number']
    if (not isinstance(number, str) or not 0 < len(number.strip()) <= 128
            or any(ord(item) < 32 for item in number)):
        raise ValueError('A standard number is required')
    start = _moment(value['effective_from'])
    end = _moment(value['effective_to']) if value['effective_to'] is not None else None
    if end is not None and end <= start:
        raise ValueError('Standard dates require a nonempty half-open interval')
    return {'standard_number': number.strip(), 'effective_from': start.isoformat(),
            'effective_to': end.isoformat() if end else None,
            'region_codes': _codes(value['region_codes']), 'purpose_codes': _codes(value['purpose_codes'])}


def _digest(value):
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    except (TypeError, ValueError, RecursionError):
        raise GovernanceConflict('Source metadata is not canonical') from None
    if len(encoded) > 128 * 1024:
        raise GovernanceConflict('Source metadata exceeds the controlled budget')
    return hashlib.sha256(encoded).hexdigest()


def _row_metadata(row, fields):
    # Only the frozen snapshot schema: later workspace columns on the same
    # tables must not change what an approval proves.
    result = {}
    for field in row._meta.concrete_fields:
        if field.attname not in fields:
            continue
        value = getattr(row, field.attname)
        result[field.attname] = value.astimezone(datetime_timezone.utc).isoformat() if isinstance(value, datetime) else value
    return result


def _project_snapshot(project):
    from .standard_projection import STANDARD_SNAPSHOT_FIELDS
    return _row_metadata(project, STANDARD_SNAPSHOT_FIELDS['project'])


def _source_snapshot(version):
    if not isinstance(version.metadata, dict):
        raise GovernanceConflict('Source metadata must be an object')
    from .standard_projection import STANDARD_SNAPSHOT_FIELDS
    library = version.document.knowledge_base
    return {'version': _row_metadata(version, STANDARD_SNAPSHOT_FIELDS['version']),
            'document': _row_metadata(version.document, STANDARD_SNAPSHOT_FIELDS['document']),
            'effective_standard_number': version.standard_number or version.document.standard_number,
            'library': {'id': library.pk, 'project_id': library.project_id,
                        'security_level': library.security_level, 'published': library.published,
                        'access_scope': library.access_scope, 'policy_version': library.policy_version,
                        'recovery_authorization_pending': library.recovery_authorization_pending,
                        'recovery_content_pending': library.recovery_content_pending},
            'project': _project_snapshot(library.project),
            'source_uploaders': sorted(set(version.completed_uploads.values_list('user_id', flat=True)))}


def _source_content(snapshot):
    """Keep audit snapshots complete; compare standard content apart from workflow."""
    if (not isinstance(snapshot, dict) or not isinstance(snapshot.get('version'), dict)
            or snapshot['version'].get('status') not in {'received', 'review', 'searchable'}):
        raise GovernanceConflict('Source is outside the normal parsing workflow')
    return {**snapshot, 'version': {**snapshot['version'], 'status': 'normal-workflow'}}


def _source_query():
    return DocumentVersion.objects.select_related('document__knowledge_base__project')


def _can_read(actor, version, *, for_answer=False):
    if for_answer and getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        from .workspace import visible_file_versions
        return visible_file_versions(actor, purpose='qa').filter(pk=version.pk).exists()
    return visible_to(actor, 'read').filter(pk=version.document.knowledge_base_id).exists()


def _can_govern(actor, version):
    library_id = version.document.knowledge_base_id
    return _can_read(actor, version) and any(visible_to(actor, action).filter(pk=library_id).exists()
                                            for action in ('upload', 'review'))


def _require_source(version, *, verify_bytes=False):
    library = version.document.knowledge_base
    if (version.status not in {'received', 'review', 'searchable'}
            or hasattr(version, 'deletion_request') or not library.published
            or library.recovery_content_pending or library.recovery_authorization_pending):
        raise GovernanceConflict('Source is not available for standard governance')
    if verify_bytes:
        try:
            verify_private_object(version.object_key, version.sha256,
                                  expected_size=version.size, max_bytes=settings.MCP_RAG_MAX_UPLOAD_BYTES)
        except ObjectVerificationError:
            raise GovernanceConflict('Source integrity verification failed') from None


def _lock_scope(actor, version_id, *, project_id=None, requested_by_id=None):
    """Use identity → project → library → document/version order for mutations."""
    candidate = _source_query().filter(pk=version_id).first()
    if candidate is None:
        raise PermissionError('Not found')
    actor_ids = {actor.pk, candidate.document.created_by_id, requested_by_id}
    actor_ids.update(candidate.completed_uploads.values_list('user_id', flat=True))
    list(get_user_model().objects.select_for_update().filter(pk__in=actor_ids - {None}).order_by('pk'))
    project_ids = {candidate.document.knowledge_base.project_id}
    if project_id is not None:
        project_ids.add(project_id)
    projects = list(Project.objects.select_for_update().filter(pk__in=project_ids).order_by('pk'))
    if len(projects) != len(project_ids):
        raise PermissionError('Not found')
    list(KnowledgeBase.objects.select_for_update().filter(project_id__in=project_ids).order_by('project_id', 'pk'))
    Document.objects.select_for_update().get(pk=candidate.document_id)
    return _source_query().select_for_update(of=('self',)).get(pk=version_id)


def _independent_reviewer(actor, version, requested_by_id, project_id=None):
    if (actor.pk == requested_by_id or actor.pk == version.document.created_by_id
            or version.completed_uploads.filter(user_id=actor.pk).exists()
            or not _can_read(actor, version)
            or not visible_to(actor, 'review').filter(pk=version.document.knowledge_base_id).exists()
            or project_id is not None and not visible_projects(actor, 'review').filter(pk=project_id).exists()):
        raise PermissionError('Not found')


def _notify(version, actor, domain, record_id, record_revision, operation):
    # Existing durable notification never reapplies an old policy or approval.
    return DocumentEvent.objects.create(
        event_key=f'{domain}:{record_id}:{record_revision}', event_type='document_governance', version=version,
        payload={'revision': version.governance_revision, 'legal_hold': version.legal_hold,
                 'version_id': version.pk, 'actor_id': actor.pk, 'domain': domain,
                 'record_id': record_id, 'record_revision': record_revision, 'operation': operation,
                 'projection_invalidation_required': domain == 'standard-revision' and operation == 'approve'})


def _revision_current(record, version, *, integrity_cache=None, verify_bytes=True):
    if record.retired_at is not None:
        return False
    try:
        if integrity_cache is None or version.pk not in integrity_cache:
            _require_source(version, verify_bytes=verify_bytes)
            if integrity_cache is not None:
                integrity_cache.add(version.pk)
        return (record.status == 'approved' and record.source_sha256 == version.sha256
                and record.applied_revision == version.governance_revision
                and record.approved_snapshot is not None
                and record.approved_metadata_sha256 == _digest(record.approved_snapshot)
                and _digest(_source_content(record.approved_snapshot)) == _digest(_source_content(_source_snapshot(version)))
                and record.proposed_standard_sha256 == _digest(record.proposed_standard))
    except GovernanceConflict:
        return False


def _source_available(version, *, integrity_cache=None):
    try:
        if integrity_cache is None or version.pk not in integrity_cache:
            _require_source(version, verify_bytes=True)
            if integrity_cache is not None:
                integrity_cache.add(version.pk)
        return True
    except GovernanceConflict:
        return False


def _require_revision_approval(record, version, *, integrity_cache=None):
    if (record.retired_at is not None or not _source_available(version, integrity_cache=integrity_cache)
            or record.source_sha256 != version.sha256
            or record.expected_source_revision != version.governance_revision
            or _digest(record.source_snapshot) != record.source_metadata_sha256
            or _digest(_source_content(_source_snapshot(version))) != _digest(_source_content(record.source_snapshot))
            or _digest(record.proposed_standard) != record.proposed_standard_sha256):
        raise GovernanceConflict('Frozen standard source changed')
    _standard(record.proposed_standard)


def _require_adoption_approval(record, version, *, integrity_cache=None):
    if (record.retired_at is not None
            or not _revision_current(record.standard_revision, version, integrity_cache=integrity_cache)
            or record.source_sha256 != version.sha256
            or record.standard_metadata_sha256 != record.standard_revision.approved_metadata_sha256
            or record.scope_sha256 != _digest(_adoption_scope(record))
            or record.project_snapshot != _project_snapshot(record.project)
            or record.valid_to <= timezone.now()):
        raise GovernanceConflict('Frozen adoption scope changed or expired')


def _adoptable(record, version, *, integrity_cache=None):
    return (version.effective_to is not None and version.effective_to <= timezone.now()
            and _revision_current(record, version, integrity_cache=integrity_cache))


def _record_capabilities(actor, record, version, *, adoption=False, integrity_cache=None):
    result = {'can_approve': False, 'can_reject': False, 'can_revoke': False}
    if not adoption:
        result['can_request_adoption'] = False
    if (actor is None or record.retired_at is not None
            or adoption and record.standard_revision.retired_at is not None):
        return result
    project_id = record.project_id if adoption else None
    review = (_can_read(actor, version)
              and visible_to(actor, 'review').filter(pk=version.document.knowledge_base_id).exists()
              and (project_id is None or visible_projects(actor, 'review').filter(pk=project_id).exists()))
    result['can_revoke'] = review and record.status == 'approved'
    if record.status == 'pending':
        try:
            _independent_reviewer(actor, version, record.requested_by_id, project_id)
            result['can_reject'] = True
            (_require_adoption_approval if adoption else _require_revision_approval)(
                record, version, integrity_cache=integrity_cache)
            result['can_approve'] = True
        except (PermissionError, GovernanceConflict, ValueError):
            pass
    if not adoption:
        result['can_request_adoption'] = (_can_read(actor, version)
            and visible_projects(actor, 'upload').exists()
            and _adoptable(record, version, integrity_cache=integrity_cache))
    return result


def _can_request_revision(actor, version, *, integrity_cache=None):
    return (_can_read(actor, version)
            and visible_to(actor, 'upload').filter(pk=version.document.knowledge_base_id).exists()
            and _source_available(version, integrity_cache=integrity_cache))


def _revision_data(record, version, *, actor=None, integrity_cache=None):
    return {'id': record.pk, 'version_id': record.version_id, 'status': record.status,
            'record_revision': record.record_revision, 'requested_by': record.requested_by_id,
            'source_sha256': record.source_sha256, 'source_metadata_sha256': record.source_metadata_sha256,
            'proposed_standard_sha256': record.proposed_standard_sha256,
            'approved_metadata_sha256': record.approved_metadata_sha256,
            'expected_source_revision': record.expected_source_revision, 'applied_revision': record.applied_revision,
            'standard': record.proposed_standard, 'reason': record.reason,
            'decided_by': record.decided_by_id, 'decided_at': record.decided_at.isoformat() if record.decided_at else None,
            'decision_reason': record.decision_reason, 'revoked_by': record.revoked_by_id,
            'revoked_at': record.revoked_at.isoformat() if record.revoked_at else None,
            'revocation_reason': record.revocation_reason,
            'current': _revision_current(record, version, integrity_cache=integrity_cache),
            **_record_capabilities(actor, record, version, integrity_cache=integrity_cache),
            'automatic_exemption_allowed': False, 'mandatory_rule_review_status': 'unverified'}


def _page(query, before):
    if before is not None:
        if not _positive(before):
            raise ValueError('Invalid history cursor')
        query = query.filter(pk__lt=before)
    rows = list(query.order_by('-pk')[:51])
    return rows[:50], rows[49].pk if len(rows) > 50 else None


def _require_read_freshness(version, records, model, *, project_snapshots=(), verify_bytes=False):
    """Reject a committed source/lifecycle mutation observed before HTTP return."""
    fresh = _source_query().get(pk=version.pk)
    if _digest(_source_snapshot(fresh)) != _digest(_source_snapshot(version)):
        raise GovernanceConflict('Source changed while serializing standard records')
    # The earlier per-request cache proves bytes before serialization only.
    # A current claim gets a fresh streaming check immediately before return.
    if verify_bytes:
        _require_source(fresh, verify_bytes=True)
    expected = {(row.pk, row.record_revision, row.status, row.retired_at) for row in records}
    actual = set(model.objects.filter(pk__in=[row.pk for row in records]).values_list(
        'pk', 'record_revision', 'status', 'retired_at'))
    if actual != expected:
        raise GovernanceConflict('Approval changed while serializing standard records')
    for project_id, snapshot in project_snapshots:
        project = Project.objects.filter(pk=project_id).first()
        if project is None or _project_snapshot(project) != snapshot:
            raise GovernanceConflict('Project changed while serializing standard records')
    return fresh


def revision_history(actor, version_id, *, before=None):
    version = _source_query().filter(pk=version_id).first()
    if version is None or not _can_govern(actor, version):
        raise PermissionError('Not found')
    rows, cursor = _page(StandardGovernanceRevision.objects.filter(version=version), before)
    integrity_cache = set()
    result = {'version_id': version.pk, 'knowledge_base_id': version.document.knowledge_base_id,
              'source_sha256': version.sha256, 'governance_revision': version.governance_revision,
              'can_request': _can_request_revision(actor, version, integrity_cache=integrity_cache),
              'source_metadata_sha256': _digest(_source_snapshot(version)),
              'results': [_revision_data(row, version, actor=actor, integrity_cache=integrity_cache) for row in rows], 'next_before': cursor}
    fresh = _require_read_freshness(version, rows, StandardGovernanceRevision,
                                   verify_bytes=result['can_request'] or any(
                                       row['current'] or row['can_approve'] or row['can_request_adoption']
                                       for row in result['results']))
    if not _can_govern(actor, fresh):
        raise PermissionError('Not found')
    result['can_request'] = _can_request_revision(actor, fresh, integrity_cache=integrity_cache)
    for row, data in zip(rows, result['results']):
        data.update(_record_capabilities(actor, row, fresh, integrity_cache=integrity_cache))
    return result


@transaction.atomic
def request_standard_revision(actor, version_id, expected_revision, standard, reason):
    if not _positive(version_id) or not _positive(expected_revision):
        raise ValueError('Invalid source revision')
    standard, reason = _standard(standard), _reason(reason)
    version = _lock_scope(actor, version_id)
    if not _can_read(actor, version) or not visible_to(actor, 'upload').filter(pk=version.document.knowledge_base_id).exists():
        raise PermissionError('Not found')
    _require_source(version, verify_bytes=True)
    if version.governance_revision != expected_revision:
        raise GovernanceConflict('Source revision changed')
    snapshot = _source_snapshot(version)
    record = StandardGovernanceRevision.objects.create(
        version=version, requested_by=actor, source_sha256=version.sha256,
        source_snapshot=snapshot, source_metadata_sha256=_digest(snapshot),
        proposed_standard=standard, proposed_standard_sha256=_digest(standard),
        expected_source_revision=expected_revision, reason=reason)
    _notify(version, actor, 'standard-revision', record.pk, record.record_revision, 'request')
    return record.pk


@transaction.atomic
def decide_standard_revision(actor, record_id, decision, expected_revision, reason):
    if decision not in {'approve', 'reject', 'revoke'} or not _positive(record_id) or not _positive(expected_revision):
        raise ValueError('Invalid standard decision')
    reason = _reason(reason)
    candidate = StandardGovernanceRevision.objects.filter(pk=record_id).first()
    if candidate is None:
        raise PermissionError('Not found')
    version = _lock_scope(actor, candidate.version_id, requested_by_id=candidate.requested_by_id)
    record = StandardGovernanceRevision.objects.select_for_update().get(pk=record_id)
    if record.retired_at is not None:
        raise GovernanceConflict('Standard proof has been retired')
    if decision == 'revoke':
        if not _can_read(actor, version) or not visible_to(actor, 'review').filter(pk=version.document.knowledge_base_id).exists():
            raise PermissionError('Not found')
    else:
        _independent_reviewer(actor, version, record.requested_by_id)
    required = 'approved' if decision == 'revoke' else 'pending'
    if record.record_revision != expected_revision or record.status != required:
        raise GovernanceConflict('Approval record changed')
    updates = {'status': {'approve': 'approved', 'reject': 'rejected', 'revoke': 'revoked'}[decision],
               'record_revision': record.record_revision + 1}
    if decision != 'revoke':
        updates.update(decided_by=actor, decided_at=timezone.now(), decision_reason=reason)
    else:
        updates.update(revoked_by=actor, revoked_at=timezone.now(), revocation_reason=reason)
    if decision == 'approve':
        _require_revision_approval(record, version)
        standard = _standard(record.proposed_standard)
        version.standard_number = standard['standard_number']
        version.effective_from = _moment(standard['effective_from'])
        version.effective_to = _moment(standard['effective_to']) if standard['effective_to'] else None
        version.metadata = {**version.metadata, 'standard_governance': {
            'region_codes': standard['region_codes'], 'purpose_codes': standard['purpose_codes'],
            'mandatory_rule_review_status': 'unverified'}}
        version.governance_revision += 1
        version.save(update_fields=['standard_number', 'effective_from', 'effective_to', 'metadata', 'governance_revision'])
        snapshot = _source_snapshot(version)
        updates.update(approved_snapshot=snapshot, approved_metadata_sha256=_digest(snapshot),
                       applied_revision=version.governance_revision)
    StandardGovernanceRevision.objects.filter(pk=record.pk, record_revision=record.record_revision).update(**updates)
    if decision == 'approve':
        from .standard_projection import _persist_projection
        record.refresh_from_db()
        _persist_projection(actor, record, version, origin='approval')
        _reindex_after_approval(version)
    _notify(version, actor, 'standard-revision', record.pk, updates['record_revision'], decision)
    return record.pk


def _reindex_after_approval(version):
    """Approved dates and scope are part of every indexed source fingerprint.

    Like publication, switch the library index inside the approval transaction,
    so an approved searchable standard never drops out of retrieval; a failed
    build rolls the approval back.
    """
    from time import monotonic
    from operations.resource_pressure import require_resource_capacity
    from retrieval.embedding_pipeline import EmbeddingPipelineError
    from retrieval.models import IndexGeneration
    from retrieval.services import build_generation, publish_generation, start_generation
    library_id = version.document.knowledge_base_id
    if (version.status != DocumentVersion.Status.SEARCHABLE or not IndexGeneration.objects.filter(
            knowledge_base_id=library_id, status=IndexGeneration.Status.ACTIVE).exists()):
        return
    def guard():
        require_resource_capacity('publish')
    try:
        guard()
        generation = start_generation(library_id)
        build_generation(generation.pk, deadline=monotonic() + 120, execution_guard=guard)
        guard()
        published = publish_generation(generation.pk)
    except EmbeddingPipelineError:
        published = False
    if not published:
        raise GovernanceConflict('Index publication failed')


def revision_detail(actor, record_id):
    record = StandardGovernanceRevision.objects.filter(pk=record_id).first()
    if record is None:
        raise PermissionError('Not found')
    version = _source_query().get(pk=record.version_id)
    if not _can_govern(actor, version):
        raise PermissionError('Not found')
    integrity_cache = set()
    result = _revision_data(record, version, actor=actor, integrity_cache=integrity_cache)
    fresh = _require_read_freshness(version, [record], StandardGovernanceRevision,
                                   verify_bytes=result['current'] or result['can_approve'] or result['can_request_adoption'])
    if not _can_govern(actor, fresh):
        raise PermissionError('Not found')
    result.update(_record_capabilities(actor, record, fresh, integrity_cache=integrity_cache))
    return result


def _adoption_scope(record):
    return {'standard_revision_id': record.standard_revision_id, 'project_id': record.project_id,
            'requested_by_id': record.requested_by_id, 'source_sha256': record.source_sha256,
            'standard_metadata_sha256': record.standard_metadata_sha256, 'project': record.project_snapshot,
            'purpose_code': record.purpose_code, 'region_code': record.region_code,
            'valid_from': record.valid_from.astimezone(datetime_timezone.utc).isoformat(),
            'valid_to': record.valid_to.astimezone(datetime_timezone.utc).isoformat(), 'reason': record.reason}


def _adoption_data(record, version, *, actor=None, integrity_cache=None):
    current = (record.retired_at is None and record.status == 'approved'
               and record.valid_from <= timezone.now() < record.valid_to
               and _revision_current(record.standard_revision, version, integrity_cache=integrity_cache)
               and record.source_sha256 == version.sha256
               and record.standard_metadata_sha256 == record.standard_revision.approved_metadata_sha256
               and _digest(_adoption_scope(record)) == record.scope_sha256
               and _project_snapshot(record.project) == record.project_snapshot)
    return {'id': record.pk, 'version_id': version.pk, 'standard_revision_id': record.standard_revision_id,
            'project_id': record.project_id, 'status': record.status, 'record_revision': record.record_revision,
            'requested_by': record.requested_by_id, 'source_sha256': record.source_sha256,
            'standard_metadata_sha256': record.standard_metadata_sha256, 'scope_sha256': record.scope_sha256,
            'purpose_code': record.purpose_code, 'region_code': record.region_code,
            'valid_from': record.valid_from.isoformat(), 'valid_to': record.valid_to.isoformat(), 'reason': record.reason,
            'decided_by': record.decided_by_id, 'decided_at': record.decided_at.isoformat() if record.decided_at else None,
            'decision_reason': record.decision_reason, 'revoked_by': record.revoked_by_id,
            'revoked_at': record.revoked_at.isoformat() if record.revoked_at else None,
            'revocation_reason': record.revocation_reason, 'current': current,
            **_record_capabilities(actor, record, version, adoption=True, integrity_cache=integrity_cache),
            'automatic_exemption_allowed': False, 'mandatory_rule_review_status': 'unverified'}


def adoption_history(actor, version_id, *, before=None):
    version = _source_query().filter(pk=version_id).first()
    if version is None or not _can_read(actor, version):
        raise PermissionError('Not found')
    query = ProjectStandardAdoption.objects.filter(standard_revision__version=version,
        project_id__in=visible_projects(actor, 'read').values('pk')).select_related('standard_revision', 'project')
    rows, cursor = _page(query, before)
    integrity_cache = set()
    projects = list(visible_projects(actor, 'upload').order_by('pk'))
    revisions = [record for record in StandardGovernanceRevision.objects.filter(version=version, status='approved')
                 if projects and _adoptable(record, version, integrity_cache=integrity_cache)]
    if not revisions:
        projects = []
    result = {'version_id': version.pk, 'knowledge_base_id': version.document.knowledge_base_id,
              'source_sha256': version.sha256,
              'results': [_adoption_data(row, version, actor=actor, integrity_cache=integrity_cache) for row in rows], 'next_before': cursor}
    fresh = _require_read_freshness(version, rows, ProjectStandardAdoption,
                                   project_snapshots=[(row.project_id, _project_snapshot(row.project)) for row in rows]
                                       + [(project.pk, _project_snapshot(project)) for project in projects],
                                   verify_bytes=bool(revisions) or any(row['current'] or row['can_approve'] for row in result['results']))
    _require_read_freshness(version, [row.standard_revision for row in rows] + revisions, StandardGovernanceRevision)
    if not _can_read(actor, fresh):
        raise PermissionError('Not found')
    allowed = set(visible_projects(actor, 'read').filter(pk__in=[row.project_id for row in rows]).values_list('pk', flat=True))
    for row, data in zip(rows, result['results']):
        if row.project_id in allowed:
            data.update(_record_capabilities(actor, row, fresh, adoption=True, integrity_cache=integrity_cache))
    result['results'] = [row for row in result['results'] if row['project_id'] in allowed]
    allowed_upload = set(visible_projects(actor, 'upload').filter(pk__in=[project.pk for project in projects])
                         .values_list('pk', flat=True))
    projects = [project for project in projects if project.pk in allowed_upload]
    result['can_request'] = bool(projects and revisions)
    result['request_projects'] = [{'id': project.pk, 'name': project.name} for project in projects] if result['can_request'] else []
    result['available_standard_revisions'] = [{
        'id': record.pk, 'standard': record.proposed_standard,
        'approved_metadata_sha256': record.approved_metadata_sha256, 'source_sha256': record.source_sha256,
    } for record in revisions] if result['can_request'] else []
    return result


@transaction.atomic
def request_standard_adoption(actor, version_id, payload):
    if not isinstance(payload, dict) or set(payload) != {
            'standard_revision_id', 'project_id', 'purpose_code', 'region_code', 'valid_from', 'valid_to', 'reason'}:
        raise ValueError('Invalid adoption fields')
    if not all(_positive(value) for value in (version_id, payload['standard_revision_id'], payload['project_id'])):
        raise ValueError('Invalid adoption scope')
    start, end = _moment(payload['valid_from']), _moment(payload['valid_to'])
    if end <= start:
        raise ValueError('Adoption dates require a nonempty half-open interval')
    purpose, region, reason = _code(payload['purpose_code']), _code(payload['region_code']), _reason(payload['reason'])
    version = _lock_scope(actor, version_id, project_id=payload['project_id'])
    if not _can_read(actor, version) or not visible_projects(actor, 'upload').filter(pk=payload['project_id']).exists():
        raise PermissionError('Not found')
    _require_source(version, verify_bytes=True)
    revision = StandardGovernanceRevision.objects.select_for_update().filter(
        pk=payload['standard_revision_id'], version=version).first()
    if revision is None or not _revision_current(revision, version) or version.effective_to is None:
        raise GovernanceConflict('A current approved obsolete-standard revision is required')
    if (version.effective_to > timezone.now() or end <= timezone.now()
            or purpose not in revision.proposed_standard['purpose_codes']
            or region not in revision.proposed_standard['region_codes']):
        raise GovernanceConflict('Adoption scope or dates do not match the approved standard')
    record = ProjectStandardAdoption(
        standard_revision=revision, project_id=payload['project_id'], requested_by=actor,
        source_sha256=version.sha256, standard_metadata_sha256=revision.approved_metadata_sha256,
        project_snapshot=_project_snapshot(Project.objects.get(pk=payload['project_id'])),
        purpose_code=purpose, region_code=region, valid_from=start, valid_to=end, reason=reason)
    record.scope_sha256 = _digest(_adoption_scope(record))
    record.save()
    _notify(version, actor, 'standard-adoption', record.pk, record.record_revision, 'request')
    return record.pk


@transaction.atomic
def decide_standard_adoption(actor, record_id, decision, expected_revision, reason):
    if decision not in {'approve', 'reject', 'revoke'} or not _positive(record_id) or not _positive(expected_revision):
        raise ValueError('Invalid adoption decision')
    reason = _reason(reason)
    candidate = ProjectStandardAdoption.objects.select_related('standard_revision').filter(pk=record_id).first()
    if candidate is None:
        raise PermissionError('Not found')
    version = _lock_scope(actor, candidate.standard_revision.version_id,
                          project_id=candidate.project_id, requested_by_id=candidate.requested_by_id)
    record = ProjectStandardAdoption.objects.select_for_update(of=('self',)).select_related(
        'standard_revision', 'project').get(pk=record_id)
    if record.retired_at is not None or record.standard_revision.retired_at is not None:
        raise GovernanceConflict('Standard proof has been retired')
    if decision == 'revoke':
        if (not _can_read(actor, version)
                or not visible_to(actor, 'review').filter(pk=version.document.knowledge_base_id).exists()
                or not visible_projects(actor, 'review').filter(pk=record.project_id).exists()):
            raise PermissionError('Not found')
    else:
        _independent_reviewer(actor, version, record.requested_by_id, record.project_id)
    if record.record_revision != expected_revision or record.status != ('approved' if decision == 'revoke' else 'pending'):
        raise GovernanceConflict('Adoption record changed')
    if decision == 'approve':
        _require_adoption_approval(record, version)
    updates = {'status': {'approve': 'approved', 'reject': 'rejected', 'revoke': 'revoked'}[decision],
               'record_revision': record.record_revision + 1}
    if decision == 'revoke':
        updates.update(revoked_by=actor, revoked_at=timezone.now(), revocation_reason=reason)
    else:
        updates.update(decided_by=actor, decided_at=timezone.now(), decision_reason=reason)
    ProjectStandardAdoption.objects.filter(pk=record.pk, record_revision=record.record_revision).update(**updates)
    if decision == 'approve':
        from .standard_projection import _persist_projection
        record.refresh_from_db()
        _persist_projection(actor, record, version, origin='approval')
    _notify(version, actor, 'standard-adoption', record.pk, updates['record_revision'], decision)
    return record.pk


def adoption_detail(actor, record_id):
    record = ProjectStandardAdoption.objects.select_related('standard_revision', 'project').filter(pk=record_id).first()
    if record is None:
        raise PermissionError('Not found')
    version = _source_query().get(pk=record.standard_revision.version_id)
    if not _can_read(actor, version) or not visible_projects(actor, 'read').filter(pk=record.project_id).exists():
        raise PermissionError('Not found')
    integrity_cache = set()
    result = _adoption_data(record, version, actor=actor, integrity_cache=integrity_cache)
    fresh = _require_read_freshness(version, [record], ProjectStandardAdoption,
                                   project_snapshots=[(record.project_id, _project_snapshot(record.project))],
                                   verify_bytes=result['current'] or result['can_approve'])
    _require_read_freshness(version, [record.standard_revision], StandardGovernanceRevision)
    if not _can_read(actor, fresh) or not visible_projects(actor, 'read').filter(pk=record.project_id).exists():
        raise PermissionError('Not found')
    result.update(_record_capabilities(actor, record, fresh, adoption=True, integrity_cache=integrity_cache))
    return result


def _query_moment(value):
    if value is None:
        value = timezone.localdate()
    if isinstance(value, datetime):
        if not timezone.is_aware(value):
            raise ValueError('Query timestamps require a timezone')
        return value.astimezone(datetime_timezone.utc)
    if isinstance(value, date):
        return timezone.make_aware(datetime.combine(value, datetime.min.time()),
                                   timezone.get_default_timezone()).astimezone(datetime_timezone.utc)
    raise ValueError('Query dates must be explicit calendar dates or zoned timestamps')


def _applicable_projects(actor, version, project_id, *, for_answer=False):
    configured = version.metadata.get('applicable_project_ids') if isinstance(version.metadata, dict) else None
    if configured is None:
        allowed = {version.document.knowledge_base.project_id}
    elif isinstance(configured, list) and all(_positive(item) for item in configured):
        allowed = set(configured)
    else:
        return []
    if project_id is not None:
        allowed.intersection_update({project_id})
    readable = visible_projects(actor, 'read')
    if (for_answer and getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False)
            and _can_read(actor, version, for_answer=True)):
        # The evidence's owning project supplies its context; this grants no
        # other project's access or governance write capability.
        readable_ids = set(readable.values_list('pk', flat=True))
        readable_ids.add(version.document.knowledge_base.project_id)
        return list(Project.objects.filter(pk__in=allowed).filter(pk__in=readable_ids).order_by('pk'))
    return list(Project.objects.filter(pk__in=allowed).filter(pk__in=readable.values('pk')).order_by('pk'))


def _standard_context(status, *, binding=None, adoption_id=None, reason=''):
    return {'status': status, 'eligible_for_answer': status in {'normal', 'legacy_unreviewed', 'current', 'historical'},
            'project_basis_only': status == 'project_basis_only', 'reason': reason,
            'binding': binding, 'adoption_id': adoption_id, 'mandatory_rule_review_status': 'unverified',
            'automatic_exemption_allowed': False}


def _standard_binding(version, revision, project, region_code, purpose_code, moment, adoption=None):
    return {'version_id': version.pk, 'source_sha256': version.sha256,
            'governance_revision': version.governance_revision,
            'governance_sha256': _digest(_source_content(_source_snapshot(version))),
            'standard_revision_id': revision.pk, 'standard_record_revision': revision.record_revision,
            'standard_metadata_sha256': revision.approved_metadata_sha256,
            'adoption_id': adoption.pk if adoption else None,
            'adoption_revision': adoption.record_revision if adoption else None,
            'adoption_scope_sha256': adoption.scope_sha256 if adoption else None,
            'project_id': project.pk, 'project_snapshot_sha256': _digest(_project_snapshot(project)),
            'region_code': region_code, 'purpose_code': purpose_code, 'as_of': moment.isoformat()}


def standard_applicability(actor, version_id, *, applicable_project_id=None,
                           region_code=None, purpose_code=None, as_of=None):
    """Resolve one controlled proof from current truth; never certify rule conflicts."""
    if not _positive(version_id) or applicable_project_id is not None and not _positive(applicable_project_id):
        raise ValueError('Invalid applicability scope')
    moment = _query_moment(as_of)
    if region_code is not None:
        _code(region_code)
    if purpose_code is not None:
        _code(purpose_code)
    version = _source_query().filter(pk=version_id).first()
    if (version is None or not _can_read(actor, version, for_answer=True) or version.status != 'searchable'
            or hasattr(version, 'deletion_request')):
        return _standard_context('unavailable', reason='source_unavailable')
    number = version.standard_number or version.document.standard_number
    records = StandardGovernanceRevision.objects.filter(version=version).order_by('-pk')
    if not number:
        # Clearing the classification cannot erase an existing governance
        # decision; keep the source unavailable until it is explicitly
        # retired/reconciled.
        if records.exists():
            return _standard_context('unavailable', reason='standard_classification_cleared')
        return _standard_context('normal')
    projects = _applicable_projects(actor, version, applicable_project_id, for_answer=True)
    if not projects:
        return _standard_context('unavailable', reason='project_scope_unavailable')
    if not records.exists():
        # Compatibility only: this legacy path has no approved metadata proof.
        effective = (version.effective_from is not None and version.effective_from <= moment
                     and (version.effective_to is None or moment < version.effective_to))
        return _standard_context('legacy_unreviewed' if effective else 'unavailable', reason='legacy_metadata_unreviewed')
    revision = records.filter(status='approved', applied_revision=version.governance_revision).first()
    if revision is None or not _revision_current(revision, version, verify_bytes=False):
        return _standard_context('unavailable', reason='standard_approval_unavailable')
    if (region_code is None or purpose_code is None
            or region_code not in revision.proposed_standard['region_codes']
            or purpose_code not in revision.proposed_standard['purpose_codes']):
        return _standard_context('unavailable', reason='explicit_approved_scope_required')
    if version.effective_from is None or moment < version.effective_from:
        return _standard_context('unavailable', reason='standard_not_effective')
    native = version.effective_to is None or moment < version.effective_to
    project = projects[0]
    adoption = None
    if native:
        status = 'historical' if version.effective_to is not None else 'current'
    else:
        if applicable_project_id is None:
            return _standard_context('unavailable', reason='explicit_project_basis_required')
        adoptions = ProjectStandardAdoption.objects.filter(standard_revision=revision,
            project_id=applicable_project_id, status='approved', retired_at__isnull=True,
            purpose_code=purpose_code, region_code=region_code,
            valid_from__lte=moment, valid_to__gt=moment).select_related('project').order_by('-pk')
        for record in adoptions:
            if (record.valid_to > timezone.now() and record.source_sha256 == version.sha256
                    and record.standard_metadata_sha256 == revision.approved_metadata_sha256
                    and record.scope_sha256 == _digest(_adoption_scope(record))
                    and record.project_snapshot == _project_snapshot(record.project)):
                adoption, project = record, record.project
                break
        if adoption is None:
            return _standard_context('unavailable', reason='project_basis_unavailable')
        status = 'project_basis_only'
    binding = _standard_binding(version, revision, project, region_code, purpose_code, moment, adoption)
    try:
        _require_read_freshness(version, [revision], StandardGovernanceRevision,
                               project_snapshots=[(project.pk, _project_snapshot(project))], verify_bytes=True)
        if adoption is not None:
            _require_read_freshness(version, [adoption], ProjectStandardAdoption)
    except GovernanceConflict:
        return _standard_context('unavailable', reason='source_or_approval_changed')
    current_version = _source_query().get(pk=version.pk)
    if (not _can_read(actor, current_version, for_answer=True)
            or not any(row.pk == project.pk for row in _applicable_projects(
                actor, current_version, project.pk, for_answer=True))):
        return _standard_context('unavailable', reason='source_unavailable')
    return _standard_context(status, binding=binding, adoption_id=adoption.pk if adoption else None,
                             reason='mandatory_rules_unverified' if adoption else 'approved_native_interval')
