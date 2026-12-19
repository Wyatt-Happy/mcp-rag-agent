"""Verify an empty local synthetic package scope; never unlink training bytes.

The intent and the receipt are separate transactions. Callers persist the intent
before consuming it. Every consumption/read rechecks DB truth and the exact
namespace; an old empty receipt is not a promise against later foreign writes.
Only the fixed local non-training driver qualifies. Unknown/legacy jobs, real
packages, descendants, GPU allocations and backup copies remain outside proof.
"""
import hashlib
import stat
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.utils import timezone

from documents.governance import RetentionBlocked, ensure_version_deletable
from documents.models import DocumentDeletion, DocumentVersion
from identity.models import IdentityState, ManagedLocalIdentity
from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import visible_to
from operations.recovery_gate import recovery_locked
from .dataset import dataset_fingerprint
from .models import (AdapterRelease, TrainingDataset, TrainingEmptyIntent, TrainingEmptyReceipt,
                     TrainingExecution, TrainingExitReceipt, TrainingRetirement, TrainingRun)
from .services import ReviewConflict
from .training_execution import _RUNNER_ID, _SYNTHETIC_PROGRAM, training_exit_proof


def _id(value):
    if type(value) is not int or value < 1:
        raise ValueError('Invalid training empty identity')
    return value


def _directory_status(path):
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)):
        raise ReviewConflict('Training artifact namespace has unknown type or links')
    return info


def _root():
    # Do not resolve first: resolve would conceal a configured root junction.
    try:
        root = Path(settings.MCP_RAG_OBJECT_ROOT).absolute()
        if root != root.resolve():
            raise ReviewConflict('Training object root has unknown scope or links')
        for path in reversed((root, *root.parents)):
            _directory_status(path)
        status = _directory_status(root)
    except (OSError, TypeError, ValueError):
        raise ReviewConflict('Training object root inspection unavailable') from None
    identity = dataset_fingerprint([str(root), status.st_dev, status.st_ino, status.st_mode])
    return root, identity


def _scan_empty(namespace, expected_root):
    """Inspect only fixed numeric path components; no recursive read/removal."""
    try:
        root, identity = _root()
        if identity != expected_root:
            raise ReviewConflict('Training object root identity changed')
        observed = []
        missing = None
        path = root
        for part in ('', *namespace.split('/')):
            if part:
                path = path / part
            try:
                info = _directory_status(path)
            except FileNotFoundError:
                missing = path
                break
            observed.append((path, info))
        if missing is None:
            # Even an empty subdirectory is unknown output. Do not traverse it.
            if next(path.iterdir(), None) is not None:
                raise ReviewConflict('Training artifact namespace is not empty')
        for path, before in observed:
            after = _directory_status(path)
            fields = ('st_dev', 'st_ino', 'st_mode', 'st_mtime_ns', 'st_ctime_ns')
            if any(getattr(before, name) != getattr(after, name) for name in fields):
                raise ReviewConflict('Training artifact namespace changed during inspection')
        if missing is not None:
            try:
                missing.lstat()
            except FileNotFoundError:
                pass
            else:
                raise ReviewConflict('Training artifact namespace changed during inspection')
    except OSError:
        raise ReviewConflict('Training artifact namespace inspection unavailable') from None


def _retirement(version, approval, run, samples):
    for record in TrainingRetirement.objects.select_for_update().filter(version=version, deletion=approval).order_by('pk'):
        details = record.details
        if not isinstance(details, dict) or dataset_fingerprint(details) != record.asset_fingerprint:
            raise ReviewConflict('Training retirement integrity changed')
        if (record.actor_id == approval.requested_by_id
                and details.get('version_id') == version.pk and details.get('deletion_id') == approval.pk
                and details.get('approval_revision') == approval.requested_revision
                and isinstance(details.get('dataset_digests'), dict)
                and isinstance(details.get('run_digests'), dict)
                and isinstance(details.get('sample_digests'), dict)
                and details['dataset_digests'].get(str(run.dataset_id)) == run.dataset.dataset_fingerprint
                and details['run_digests'].get(str(run.pk)) == run.retired_content_sha256
                and all(details['sample_digests'].get(str(sample.pk)) == sample.content_sha256 for sample in samples)):
            return record
    raise ReviewConflict('Training retirement source binding is missing')


def _execution(run):
    execution = TrainingExecution.objects.select_for_update().filter(run=run).first()
    if execution is None or not isinstance(execution.snapshot, dict):
        raise ReviewConflict('Training synthetic execution identity is unknown')
    proof = training_exit_proof(run.pk)
    if proof is None or proof.get('real_training') is not False:
        raise ReviewConflict('Training synthetic exit is not verified')
    receipt = TrainingExitReceipt.objects.select_for_update().get(execution=execution)
    runner = execution.snapshot.get('runner')
    if (not isinstance(runner, dict)
            or set(runner) != {'id', 'sha256', 'python_version', 'timeout_seconds', 'delay_seconds'}
            or execution.runner_id != _RUNNER_ID or runner['id'] != _RUNNER_ID
            or runner['sha256'] != hashlib.sha256(_SYNTHETIC_PROGRAM.encode()).hexdigest()
            or type(runner['timeout_seconds']) is not int or not 1 <= runner['timeout_seconds'] <= 60
            or type(runner['delay_seconds']) is not int or not 0 <= runner['delay_seconds'] <= 30
            or not isinstance(runner['python_version'], list) or len(runner['python_version']) != 3
            or any(type(part) is not int or part < 0 for part in runner['python_version'])):
        raise ReviewConflict('Training runner is not the reviewed synthetic program')
    events = {event.action: event for event in execution.events.select_for_update()
              .filter(action__in=['claimed', 'started', 'exited'])}
    if (set(events) != {'claimed', 'started', 'exited'}
            or any(event.actor_id != execution.actor_id or event.snapshot_sha256 != execution.snapshot_sha256
                   for event in events.values())
            or not execution.created_at <= events['claimed'].created_at <= execution.started_at
            or not execution.started_at <= events['started'].created_at <= receipt.exited_at
            or receipt.exited_at > events['exited'].created_at):
        raise ReviewConflict('Training execution audit is not verified')
    return execution, proof


def _scope(actor, version_id, run_id, revision):
    _id(version_id), _id(run_id), _id(revision)
    if not settings.LOCAL_MODE:
        raise ReviewConflict('Synthetic empty verification is local only')
    # Reading old proof must never recreate missing identity truth with a
    # default revision that happens to match a historical approval.
    user = get_user_model().objects.select_for_update().filter(pk=getattr(actor, 'pk', None), is_active=True).first()
    identity = IdentityState.objects.select_for_update().filter(user=user).first() if user is not None else None
    expected_identity = getattr(actor, '_identity_revision', identity.revision if identity is not None else None)
    if identity is None or type(expected_identity) is not int or expected_identity != identity.revision:
        raise PermissionError('Training deletion identity truth is unavailable')
    user._identity_revision = expected_identity
    if hasattr(actor, '_mfa_revision'):
        user._mfa_revision = actor._mfa_revision
    library_id = DocumentVersion.objects.filter(pk=version_id).values_list('document__knowledge_base_id', flat=True).first()
    if library_id is None:
        raise ReviewConflict('Training empty source is unavailable')
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    version = DocumentVersion.objects.select_for_update().select_related('document').get(pk=version_id)
    approval = DocumentDeletion.objects.select_for_update().filter(version=version).first()
    if (recovery_locked() or library.recovery_authorization_pending or library.recovery_content_pending
            or not visible_to(user, 'manage').filter(pk=library.pk).exists()):
        raise PermissionError('Training empty verification is not permitted')
    if (approval is None or approval.requested_by_id != user.pk or approval.identity_revision != identity.revision
            or approval.requested_revision != revision or approval.policy_version != library.policy_version
            or approval.status not in {'pending', 'blocked', 'core_purged'} or version.status != 'withdrawn'
            or (approval.source_key, approval.source_sha256, approval.source_size)
                != (version.object_key, version.sha256, version.size)):
        raise ReviewConflict('Training empty deletion approval changed')
    try:
        ensure_version_deletable(version.pk)
    except RetentionBlocked:
        raise ReviewConflict('Training empty source is not deletable') from None
    run = TrainingRun.objects.select_for_update().filter(pk=run_id).first()
    if run is None:
        raise ReviewConflict('Training empty run is unavailable')
    dataset = TrainingDataset.objects.select_for_update().get(pk=run.dataset_id)
    run.dataset = dataset
    if (dataset.knowledge_base_id != library.pk or dataset.status != 'revoked'
            or dataset.manifest or dataset.content_retired_at is None
            or run.status not in {'failed', 'cancelled'} or run.content_retired_at is None
            or run.config or run.metrics or run.error_code != 'source_deleted'
            or run.artifact_ref or run.artifact_sha256 or run.completed_at is None
            or len(run.retired_content_sha256) != 64
            or AdapterRelease.objects.filter(Q(dataset=dataset) | Q(training_run=run)).exists()):
        raise ReviewConflict('Training synthetic assets are not retired or have a release')
    all_samples = list(dataset.samples.select_related('source_version', 'content').order_by('pk')[:1001])
    samples = [sample for sample in all_samples if sample.source_version_id == version.pk]
    if not samples or len(all_samples) > 1000:
        raise ReviewConflict('Training empty source lineage is unknown')
    if any(sample.source_sha256 != sample.source_version.sha256 for sample in all_samples):
        raise ReviewConflict('Training empty source identity changed')
    for sample in samples:
        if not hasattr(sample, 'content') or sample.content.content_retired_at is None or any(
                getattr(sample.content, name) for name in ('document_family', 'text', 'authorization_ref', 'metadata')):
            raise ReviewConflict('Training source sample is not retired')
    record = _retirement(version, approval, run, samples)
    execution, exit_proof = _execution(run)
    sources_sha = dataset_fingerprint([[sample.pk, sample.source_version_id, sample.source_sha256,
        sample.content_sha256, sample.authorization_policy_version] for sample in all_samples])
    if execution.snapshot.get('sources_sha256') != sources_sha:
        raise ReviewConflict('Training synthetic source snapshot changed')
    _, root_sha = _root()
    factor = ManagedLocalIdentity.objects.filter(user=user).values_list('revision', flat=True).first()
    namespace = f'training-artifacts/{library.pk}/{run.pk}'
    binding = {'deletion_id': approval.pk, 'version_id': version.pk, 'approval_revision': revision,
        'governance_revision': version.governance_revision, 'policy_version': library.policy_version,
        'actor_id': user.pk, 'identity_revision': identity.revision, 'mfa_revision': factor,
        'knowledge_base_id': library.pk, 'run_id': run.pk, 'dataset_id': dataset.pk,
        'source_sha256': version.sha256, 'source_size': version.size,
        'source_key_sha256': hashlib.sha256(version.object_key.encode()).hexdigest(),
        'retirement_id': record.pk, 'retirement_sha256': record.asset_fingerprint,
        'run_retired_content_sha256': run.retired_content_sha256, 'sources_sha256': sources_sha,
        'execution_id': str(execution.pk), 'snapshot_sha256': execution.snapshot_sha256,
        'run_identity_sha256': execution.snapshot['run_identity_sha256'],
        'exit_receipt_id': exit_proof['receipt_id'], 'exit_receipt_sha256': exit_proof['receipt_sha256'],
        'runner_sha256': execution.snapshot['runner']['sha256'], 'storage_root_sha256': root_sha,
        'namespace': namespace, 'real_training': False}
    return approval, run, execution, user, binding


@transaction.atomic
def begin_training_empty_cleanup(actor, version_id, run_id, *, expected_revision):
    """Persist an empty-verification intent; it neither scans nor deletes bytes."""
    approval, run, execution, user, binding = _scope(actor, version_id, run_id, expected_revision)
    digest = dataset_fingerprint(binding)
    prior = TrainingEmptyIntent.objects.select_for_update().filter(
        deletion=approval, run=run, approval_revision=expected_revision).first()
    if prior is not None:
        _check_intent(prior, approval, run, execution, user, binding)
        return prior
    return TrainingEmptyIntent.objects.create(deletion=approval, run=run, execution=execution, actor=user,
        approval_revision=expected_revision, binding=binding, binding_sha256=digest)


def _check_intent(intent, approval, run, execution, actor, binding):
    if (intent.deletion_id != approval.pk or intent.run_id != run.pk or intent.execution_id != execution.pk
            or intent.actor_id != actor.pk or intent.approval_revision != approval.requested_revision
            or intent.binding != binding or intent.binding_sha256 != dataset_fingerprint(binding)):
        raise ReviewConflict('Training empty intent identity changed')


def _receipt_payload(intent, verified_at):
    return {'intent_id': intent.pk, 'binding_sha256': intent.binding_sha256, 'action': 'verified_empty',
            'object_count': 0, 'byte_count': 0, 'verified_at': verified_at.isoformat()}


def _checked_receipt(intent):
    receipt = TrainingEmptyReceipt.objects.select_for_update().filter(intent=intent).first()
    if receipt is not None and (receipt.action != 'verified_empty' or receipt.object_count != 0 or receipt.byte_count != 0
            or receipt.binding_sha256 != intent.binding_sha256 or receipt.verified_at < intent.created_at
            or receipt.receipt_sha256 != dataset_fingerprint(_receipt_payload(intent, receipt.verified_at))):
        raise ReviewConflict('Training empty receipt identity changed')
    return receipt


@transaction.atomic
def complete_training_empty_cleanup(actor, intent_id):
    """Rescan even on retry; any object or link blocks without deleting it."""
    candidate = TrainingEmptyIntent.objects.select_related('deletion').get(pk=_id(intent_id))
    scope = _scope(actor, candidate.deletion.version_id, candidate.run_id, candidate.approval_revision)
    approval, run, execution, user, binding = scope
    intent = TrainingEmptyIntent.objects.select_for_update().get(pk=candidate.pk)
    _check_intent(intent, approval, run, execution, user, binding)
    _scan_empty(binding['namespace'], binding['storage_root_sha256'])
    receipt = _checked_receipt(intent)
    if receipt is None:
        verified_at = timezone.now()
        receipt = TrainingEmptyReceipt.objects.create(intent=intent, binding_sha256=intent.binding_sha256,
            verified_at=verified_at, receipt_sha256=dataset_fingerprint(_receipt_payload(intent, verified_at)))
    # A receipt/audit backend can fail or coincide with a foreign filesystem
    # write. Inspect again before committing this empty observation.
    _scan_empty(binding['namespace'], binding['storage_root_sha256'])
    return receipt


def training_empty_proof(version_id, run_id):
    """Checked transient emptiness for this source only; no deletion permission."""
    try:
        with transaction.atomic():
            candidates = TrainingEmptyIntent.objects.select_related('deletion', 'actor').filter(
                deletion__version_id=_id(version_id), run_id=_id(run_id)).order_by('-pk')
            candidate = candidates.first()
            if candidate is None:
                return None
            scope = _scope(candidate.actor, version_id, run_id, candidate.approval_revision)
            approval, run, execution, actor, binding = scope
            intent = TrainingEmptyIntent.objects.select_for_update().get(pk=candidate.pk)
            _check_intent(intent, approval, run, execution, actor, binding)
            receipt = _checked_receipt(intent)
            if receipt is None:
                return None
            _scan_empty(binding['namespace'], binding['storage_root_sha256'])
            return {'intent_id': intent.pk, 'receipt_id': receipt.pk, 'receipt_sha256': receipt.receipt_sha256,
                    'binding_sha256': intent.binding_sha256, 'real_training': False, 'deleted_objects': False}
    except (ReviewConflict, PermissionError, ValueError, ObjectDoesNotExist, DatabaseError, OSError):
        return None
