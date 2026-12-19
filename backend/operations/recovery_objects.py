"""Actual original-file verification within a quarantined recovery execution."""
from time import monotonic

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Subquery

from documents.models import Document, DocumentDeletion, DocumentEvent, DocumentVersion
from documents.verification import ObjectVerificationError, verify_private_object
from knowledge_bases.models import KnowledgeBase, Organization, Project
from knowledge_bases.recovery import recovery_operator
from knowledge_bases.services import Conflict
from .models import RecoveryExecution, RecoveryObjectCheck
from .recovery import RecoveryManifest
from .recovery_execution import _offline, execution_observation, locked_execution
from .recovery_index_inventory import _Incomplete, _inventory_visibility
from .recovery_replay import _source


def _version_checks(execution):
    checks = RecoveryObjectCheck.objects.filter(execution=execution, version_id=OuterRef('pk')).order_by('-pk')
    deletion = DocumentEvent.objects.filter(version_id=OuterRef('pk'), event_key__startswith='recovery-withdraw:',
                                           payload__recovery_deletion_marker=True)
    return DocumentVersion.objects.filter(document__knowledge_base_id=execution.knowledge_base_id).annotate(
        last_check_id=Subquery(checks.values('pk')[:1]),
        last_check_identity=Subquery(checks.values('source_identity')[:1]),
        last_check_status=Subquery(checks.values('source_status')[:1]),
        last_check_outcome=Subquery(checks.values('outcome')[:1]),
        last_check_code=Subquery(checks.values('code')[:1]),
        last_checked_at=Subquery(checks.values('checked_at')[:1]),
        replayed_deletion=Exists(deletion),
    )


def _recorded_outcome(version):
    return (version.last_check_outcome if version.last_check_id and version.last_check_identity == _source(version)
            and version.last_check_status == version.status else 'unverified')


def _object_visibility():
    try:
        return _inventory_visibility(monotonic() + 5, models=(DocumentVersion, Document,
            DocumentDeletion, DocumentEvent, RecoveryObjectCheck, RecoveryExecution,
            KnowledgeBase, Project, Organization))
    except _Incomplete:
        raise Conflict('Recovery object inventory visibility is unverified') from None


def _recheck_object_scope(actor, library, execution, policy_version, observation, visibility):
    _offline()
    recovery_operator(actor)
    library.refresh_from_db()
    current = locked_execution(library, execution.pk)
    if library.policy_version != policy_version or execution_observation(current) != observation:
        raise Conflict('Recovery policy or execution changed during object inspection')
    if _object_visibility() != visibility:
        raise Conflict('Recovery object catalog changed during inspection')


@transaction.atomic
def verify_recovered_object(actor, library_id, execution_id, version_id):
    _offline()
    if any(type(value) is not int or value < 1 for value in (library_id, version_id)):
        raise ValueError('Invalid recovery object scope')
    actor = recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    execution = locked_execution(library, execution_id)
    observation, policy_version = execution_observation(execution), library.policy_version
    if execution.state != 'cursors_covered':
        raise Conflict('Apply the frozen restriction pages before object verification')
    visibility = _object_visibility()
    version = DocumentVersion.objects.select_for_update().filter(
        pk=version_id, document__knowledge_base=library).first()
    if version is None:
        raise ValueError('Recovered version not found in this execution scope')
    source_identity, source_status = _source(version), version.status
    manifest = RecoveryManifest.from_dict(execution.manifest)
    # The filesystem adapter's immutable object identity is its key together
    # with the decimal DocumentVersion primary key, not an inferred v1 label.
    identity = (version.object_key, str(version.pk))
    objects = {(item.key, item.version_id): item.sha256 for item in manifest.object_versions}
    deleted = identity in {(item.key, item.version_id) for item in manifest.deletion_markers}
    replayed_deletion = DocumentEvent.objects.filter(version=version,
        event_key__startswith='recovery-withdraw:', payload__recovery_deletion_marker=True).exists()
    code, outcome, observed = '', 'blocked', {}
    if version.status == 'withdrawn':
        code, outcome = 'withdrawn_not_verified', 'withdrawn'
    elif deleted or replayed_deletion or hasattr(version, 'deletion_request'):
        code = 'deletion_marker_requires_withdrawal'
    elif identity not in objects:
        code = 'version_missing_from_manifest'
    elif objects[identity] != version.sha256.lower():
        code = 'manifest_source_hash_mismatch'
    else:
        try:
            observed = verify_private_object(version.object_key, version.sha256,
                expected_size=version.size, max_bytes=settings.MCP_RAG_MAX_UPLOAD_BYTES)
            outcome = 'verified'
        except ObjectVerificationError as error:
            code = error.code
    # A long disk read must not preserve an operator grant or execution which
    # changed before its receipt was committed.
    _recheck_object_scope(actor, library, execution, policy_version, observation, visibility)
    version.refresh_from_db()
    if _source(version) != source_identity or version.status != source_status:
        raise Conflict('Recovered source changed during byte verification')
    return RecoveryObjectCheck.objects.create(execution=execution, version=version, checked_by=actor,
        source_identity=source_identity, expected_sha256=version.sha256.lower(), expected_size=version.size,
        source_status=version.status, outcome=outcome, code=code,
        observed_sha256=observed.get('sha256', ''), observed_size=observed.get('size'))


@transaction.atomic
def recovery_object_page(actor, library_id, execution_id, *, after=0, limit=25):
    _offline()
    if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('Invalid recovery object page')
    recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    execution = locked_execution(library, execution_id)
    observation, policy_version = execution_observation(execution), library.policy_version
    visibility = _object_visibility()
    versions = list(_version_checks(execution).filter(pk__gt=after).order_by('pk')[:limit + 1])
    has_next = len(versions) > limit
    versions = versions[:limit]
    results = []
    for version in versions:
        outcome = _recorded_outcome(version)
        results.append({'version_id': version.pk, 'status': version.status,
            'recorded_outcome': outcome, 'code': version.last_check_code if outcome != 'unverified' else '',
            'check_id': version.last_check_id,
            'checked_at': version.last_checked_at.isoformat() if version.last_checked_at else None})
    _recheck_object_scope(actor, library, execution, policy_version, observation, visibility)
    return {'results': results, 'next_after': versions[-1].pk if has_next else None,
            'traffic_permitted': False, 'byte_checks_are_point_in_time': True}


@transaction.atomic
def recovery_object_inventory(actor, library_id, execution_id):
    _offline()
    recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    execution = locked_execution(library, execution_id)
    observation, policy_version = execution_observation(execution), library.policy_version
    visibility = _object_visibility()
    manifest = RecoveryManifest.from_dict(execution.manifest)
    expected = {(item.key, item.version_id): item.sha256 for item in manifest.object_versions}
    deletions = {(item.key, item.version_id) for item in manifest.deletion_markers}
    missing = set(expected)
    counts = {'database_versions': 0, 'manifest_objects': len(expected), 'unlisted_versions': 0,
              'manifest_hash_mismatches': 0, 'deleted_versions_still_visible': 0}
    outcomes = {'verified': 0, 'blocked': 0, 'withdrawn': 0, 'unverified': 0}
    # The manifest is bounded by the execution command; stream DB rows rather
    # than accumulating the entire restored library in memory.
    for version in _version_checks(execution).iterator(chunk_size=200):
        counts['database_versions'] += 1
        identity = (version.object_key, str(version.pk))
        missing.discard(identity)
        if identity not in expected:
            counts['unlisted_versions'] += 1
        elif expected[identity] != version.sha256.lower():
            counts['manifest_hash_mismatches'] += 1
        if (identity in deletions or version.replayed_deletion) and version.status != 'withdrawn':
            counts['deleted_versions_still_visible'] += 1
        outcomes[_recorded_outcome(version)] += 1
    counts['manifest_objects_without_database_version'] = len(missing)
    _recheck_object_scope(actor, library, execution, policy_version, observation, visibility)
    return {'execution_id': str(execution.pk), 'counts': counts, 'recorded_outcomes': outcomes,
            'byte_checks_are_point_in_time': True, 'traffic_permitted': False}
