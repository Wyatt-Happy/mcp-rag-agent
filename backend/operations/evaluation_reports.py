"""Current, manager-authorized managed dataset adapter for statistical reports."""
from django.contrib.auth import get_user_model
from django.db import transaction

from documents.models import DocumentVersion
from knowledge_bases.services import visible_to
from reviews.dataset import KNOWN_SPLITS, audit_training_splits, dataset_fingerprint
from reviews.models import TrainingDataset, TrainingSampleContent
from reviews.services import ReviewConflict, _authorized_training_dataset, _check_training_dataset_current

from .evaluation_statistics import compare_paired


@transaction.atomic
def build_dataset_comparison(actor, dataset_id, baseline, candidate, plan):
    """Resolve sources from current ORM truth; caller scores cannot assert ACL."""
    actor_id = getattr(actor, 'pk', None)
    if not isinstance(actor, get_user_model()) or type(actor_id) is not int or actor_id < 1:
        raise TrainingDataset.DoesNotExist
    current_actor = get_user_model().objects.select_for_update().filter(pk=actor_id, is_active=True).first()
    if current_actor is None:
        raise TrainingDataset.DoesNotExist
    for marker in ('_identity_revision', '_mfa_revision'):
        if hasattr(actor, marker):
            setattr(current_actor, marker, getattr(actor, marker))
    dataset = _authorized_training_dataset(dataset_id, current_actor)
    if not visible_to(current_actor, 'read').filter(pk=dataset.knowledge_base_id).exists():
        raise TrainingDataset.DoesNotExist
    library = _check_training_dataset_current(dataset)
    if dataset_fingerprint(dataset.manifest) != dataset.dataset_fingerprint:
        raise ReviewConflict('Evaluation manifest fingerprint changed')
    if (not isinstance(dataset.manifest, dict) or not dataset.manifest
            or set(dataset.manifest) - set(KNOWN_SPLITS)
            or any(not isinstance(rows, list) or not rows for rows in dataset.manifest.values())):
        raise ReviewConflict('Evaluation manifest is invalid')
    if not audit_training_splits(dataset.manifest, knowledge_base_id=library.pk)['valid']:
        raise ReviewConflict('Evaluation manifest source or split validation failed')
    if (not isinstance(baseline, dict) or not isinstance(candidate, dict)
            or any(run.get('dataset_fingerprint') != dataset.dataset_fingerprint for run in (baseline, candidate))):
        raise ReviewConflict('Evaluation outcomes belong to another dataset')
    samples = list(dataset.samples.select_for_update().order_by('pk'))
    if not samples or len(samples) > 10000:
        raise ReviewConflict('Evaluation sample count is invalid')
    versions = {version.pk: version for version in DocumentVersion.objects.select_for_update(of=('self',)).select_related(
        'document').filter(pk__in={sample.source_version_id for sample in samples}).order_by('pk')}
    contents = {content.sample_id: content for content in TrainingSampleContent.objects.select_for_update().filter(
        sample__in=samples).order_by('pk')}
    sources, seen = [], set()
    for sample in samples:
        content, version = contents.get(sample.pk), versions.get(sample.source_version_id)
        key = (sample.split, sample.row_index)
        split_rows = dataset.manifest.get(sample.split, [])
        if key in seen or sample.row_index >= len(split_rows):
            raise ReviewConflict('Evaluation sample manifest identity changed')
        seen.add(key)
        row = split_rows[sample.row_index]
        if (not isinstance(row, dict) or content is None or content.content_retired_at is not None
                or version is None or version.status not in (DocumentVersion.Status.REVIEW, DocumentVersion.Status.SEARCHABLE)
                or hasattr(version, 'deletion_request') or version.document.knowledge_base_id != library.pk
                or sample.source_sha256.lower() != version.sha256.lower()
                or sample.authorization_policy_version != library.policy_version):
            raise ReviewConflict('Evaluation source is unavailable or changed')
        payload = {name: getattr(content, name) for name in ('document_family', 'text', 'authorization_ref', 'metadata')}
        expected = {'document_family': row.get('document_family', '').strip(), 'text': row.get('text'),
                    'authorization_ref': row.get('authorization_ref', '').strip(), 'metadata': row.get('metadata', {})}
        if (row.get('document_version_id') != version.pk or row.get('version') != version.version
                or row.get('project_id') != library.project_id or row.get('source_sha256', '').lower() != version.sha256.lower()
                or row.get('authorized') is not True
                or row.get('authorization_policy_version', dataset.policy_version) != sample.authorization_policy_version
                or payload != expected or dataset_fingerprint(payload) != sample.content_sha256
                or not isinstance(content.metadata, dict) or 'evaluation_subsets' not in content.metadata):
            raise ReviewConflict('Evaluation sample content or manifest binding changed')
        sources.append({'sample_id': sample.pk, 'document_id': version.document_id,
                        'document_version_id': version.pk, 'source_sha256': version.sha256,
                        'document_family': content.document_family, 'split': sample.split,
                        'policy_version': library.policy_version, 'authorized': True,
                        'subsets': content.metadata['evaluation_subsets']})
    if len(seen) != sum(len(rows) for rows in dataset.manifest.values()):
        raise ReviewConflict('Evaluation manifest has missing persisted samples')
    report = compare_paired(sources, baseline, candidate, plan)
    # Keep the authority locks through calculation and recheck time-based
    # expiration before any report can escape the managed boundary.
    _check_training_dataset_current(dataset)
    if (not visible_to(current_actor, 'manage').filter(pk=library.pk).exists()
            or not visible_to(current_actor, 'read').filter(pk=library.pk).exists()):
        raise TrainingDataset.DoesNotExist
    report['provenance'].update({'dataset_id': dataset.pk, 'dataset_version': dataset.version,
                                 'policy_version': library.policy_version, 'knowledge_base_id': library.pk})
    report.pop('report_fingerprint')
    report['report_fingerprint'] = dataset_fingerprint(report)
    return report
