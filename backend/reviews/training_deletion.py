"""退役来源训练副本并撤回数据集；实际执行/工件仍需独立清理证明。"""
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from documents.models import DocumentVersion
from knowledge_bases.models import KnowledgeBase
from .dataset import dataset_fingerprint
from .models import AdapterRelease, AdapterReleaseEvent, AdapterReleaseEventContent, TrainingDataset, TrainingExecution, TrainingRetirement, TrainingRun, TrainingSample, TrainingSampleContent
from .services import _record_adapter_release_event, revoke_training_dataset


def retire_version_training(version_id, actor):
    if not transaction.get_connection().in_atomic_block:
        raise ValueError('Training retirement requires a transaction')
    version = DocumentVersion.objects.select_related('document').get(pk=version_id)
    if version.status != 'withdrawn' or not hasattr(version, 'deletion_request'):
        raise ValueError('Source has not been withdrawn for deletion')
    library_id = version.document.knowledge_base_id
    KnowledgeBase.objects.select_for_update().get(pk=library_id)
    samples = list(TrainingSample.objects.filter(source_version_id=version_id).order_by('pk'))
    dataset_ids = {sample.dataset_id for sample in samples}
    # pilot-sized manifests; an explicit manifest-source relation can
    # replace this scan when measured dataset volume warrants it.
    for dataset in TrainingDataset.objects.filter(knowledge_base_id=library_id, content_retired_at__isnull=True):
        if not isinstance(dataset.manifest, dict) or any(not isinstance(rows, list) for rows in dataset.manifest.values()):
            raise ValueError('Training manifest lineage is unknown')
        if any(not isinstance(row, dict) for rows in dataset.manifest.values() for row in rows):
            raise ValueError('Training manifest lineage is unknown')
        if any(row.get('document_version_id') == version_id for rows in dataset.manifest.values() for row in rows):
            dataset_ids.add(dataset.pk)
    datasets = list(TrainingDataset.objects.select_for_update().filter(pk__in=dataset_ids).order_by('pk'))
    runs = list(TrainingRun.objects.select_for_update().filter(dataset_id__in=dataset_ids).order_by('pk'))
    if any(run.content_retired_at is not None and (run.status in {'queued', 'running'}
            or run.config or run.metrics or run.error_code != 'source_deleted') for run in runs):
        # Retrying retirement must not erase evidence of an unexpected restart
        # or late result and then reuse an earlier unstarted-run proof.
        raise ValueError('Retired training execution changed')
    contents = list(TrainingSampleContent.objects.select_for_update().filter(sample__in=samples).order_by('pk'))
    if (any(dataset.knowledge_base_id != library_id for dataset in datasets)
            or any(sample.source_sha256 != version.sha256 for sample in samples)
            or {content.sample_id for content in contents} != {sample.pk for sample in samples}):
        raise ValueError('Training source lineage is inconsistent')
    for dataset in datasets:
        if dataset.content_retired_at is None:
            if dataset_fingerprint(dataset.manifest) != dataset.dataset_fingerprint:
                raise ValueError('Training manifest integrity changed')
            manifest_rows = {(split, index) for split, rows in dataset.manifest.items() for index, row in enumerate(rows)
                             if row.get('document_version_id') == version_id}
            sample_rows = {(sample.split, sample.row_index) for sample in samples if sample.dataset_id == dataset.pk}
            if manifest_rows != sample_rows:
                raise ValueError('Training manifest source binding changed')
    digests = {sample.pk: sample.content_sha256 for sample in samples}
    for content in contents:
        if content.content_retired_at is None and dataset_fingerprint({name: getattr(content, name)
                for name in ('document_family', 'text', 'authorization_ref', 'metadata')}) != digests[content.sample_id]:
            raise ValueError('Training sample integrity changed')
    release_ids = set(AdapterRelease.objects.filter(
        Q(dataset_id__in=dataset_ids) | Q(training_run__dataset_id__in=dataset_ids)).values_list('pk', flat=True))
    # Older local releases can bind sources only in their gate report. The
    # retirement ledger retains that relationship after the report is erased.
    for release in AdapterRelease.objects.filter(knowledge_base_id=library_id, content_retired_at__isnull=True):
        report = release.gate_report
        if isinstance(report, dict) and isinstance(report.get('source_version_ids'), list) and version_id in report['source_version_ids']:
            release_ids.add(release.pk)
    for details in TrainingRetirement.objects.filter(version_id=version_id).values_list('details', flat=True):
        release_ids.update(int(key) for key in details.get('release_digests', {}))
    releases = list(AdapterRelease.objects.select_for_update().filter(pk__in=release_ids).order_by('pk'))
    if len(releases) != len(release_ids) or any(release.knowledge_base_id != library_id for release in releases):
        raise ValueError('Training release scope is inconsistent')
    now = timezone.now()
    needs_record = any(item.content_retired_at is None for item in datasets + contents + runs + releases)
    release_digests = {str(release.pk): release.retired_content_sha256 if release.content_retired_at is not None
                       else dataset_fingerprint({'metrics': release.metrics, 'gate_report': release.gate_report,
                                                 'rollback_reason': release.rollback_reason}) for release in releases}
    # Run configuration and result JSON can contain source excerpts. Hash the
    # observed body before revocation overwrites its free-form error field;
    # keep artifact identities for the separate execution/artifact cleanup.
    run_digests = {str(run.pk): run.retired_content_sha256 if run.content_retired_at is not None
                   else dataset_fingerprint({'config': run.config, 'metrics': run.metrics, 'error_code': run.error_code})
                   for run in runs}
    # Capture before cancellation changes the status. A later blank started_at
    # cannot manufacture proof for an already-retired or previously active run.
    managed_run_ids = set(TrainingExecution.objects.filter(run__in=runs).values_list('run_id', flat=True))
    unstarted_runs = {str(run.pk): run.dataset_id for run in runs
                      if run.content_retired_at is None and run.status == 'queued'
                      and run.pk not in managed_run_ids
                      and run.started_at is None and run.completed_at is None
                      and not run.artifact_ref and not run.artifact_sha256
                      and not run.metrics and not run.error_code}
    for dataset in datasets:
        revoke_training_dataset(dataset.pk, actor, reason='source_deleted')
        dataset.refresh_from_db()
        dataset.manifest = {}
        dataset.content_retired_at = dataset.content_retired_at or now
        dataset.save(update_fields=['manifest', 'content_retired_at'])
    for release in releases:
        release.refresh_from_db()
        if release.status in {'active', 'staged'}:
            release.status = 'rejected'
            _record_adapter_release_event(release.knowledge_base, release.adapter_name,
                AdapterReleaseEvent.Action.REJECTED, actor, {'reason': 'source_deleted'}, to_release=release)
        release.metrics, release.gate_report, release.rollback_reason = {}, {}, ''
        release.content_retired_at = release.content_retired_at or now
        release.retired_content_sha256 = release_digests[str(release.pk)]
        release.save(update_fields=['status', 'metrics', 'gate_report', 'rollback_reason',
                                    'content_retired_at', 'retired_content_sha256'])
    events = list(AdapterReleaseEvent.objects.filter(Q(from_release_id__in=release_ids) | Q(to_release_id__in=release_ids))
                  .select_related('from_release', 'to_release').order_by('pk'))
    event_contents = list(AdapterReleaseEventContent.objects.select_for_update().filter(event__in=events))
    if ({content.event_id for content in event_contents} != {event.pk for event in events}
            or any(event.knowledge_base_id != library_id
                   or any(endpoint is not None and endpoint.knowledge_base_id != library_id
                          for endpoint in (event.from_release, event.to_release)) for event in events)):
        raise ValueError('Adapter event lineage is inconsistent')
    event_digests = {str(event.pk): event.details_sha256 for event in events}
    for content in event_contents:
        if content.content_retired_at is None:
            if dataset_fingerprint(content.details) != event_digests[str(content.event_id)]:
                raise ValueError('Adapter event body integrity changed')
            needs_record = True
        content.details = {}
        content.content_retired_at = content.content_retired_at or now
        content.save(update_fields=['details', 'content_retired_at'])
    for run in runs:
        TrainingRun.objects.filter(pk=run.pk).update(config={}, metrics={}, error_code='source_deleted',
            content_retired_at=run.content_retired_at or now, retired_content_sha256=run_digests[str(run.pk)])
    for content in contents:
        content.text, content.document_family, content.authorization_ref, content.metadata = '', '', '', {}
        content.content_retired_at = content.content_retired_at or now
        content.save(update_fields=['text', 'document_family', 'authorization_ref', 'metadata', 'content_retired_at'])
    if needs_record:
        approval = version.deletion_request
        details = {'deletion_id': approval.pk, 'version_id': version_id, 'approval_revision': approval.requested_revision,
                   'dataset_digests': {str(dataset.pk): dataset.dataset_fingerprint for dataset in datasets},
                   'sample_digests': {str(key): value for key, value in digests.items()}, 'run_digests': run_digests,
                   'release_digests': release_digests, 'event_digests': event_digests,
                   'unstarted_runs': unstarted_runs}
        fingerprint = dataset_fingerprint(details)
        if not TrainingRetirement.objects.filter(version=version, asset_fingerprint=fingerprint).exists():
            TrainingRetirement.objects.create(version=version, deletion=approval, actor=actor,
                                               asset_fingerprint=fingerprint, details=details)


def _unstarted_runs_retired(library_id):
    proven = {}
    for record in TrainingRetirement.objects.filter(version__document__knowledge_base_id=library_id):
        if dataset_fingerprint(record.details) != record.asset_fingerprint:
            raise ValueError('Training retirement integrity changed')
        proofs = record.details.get('unstarted_runs', {})
        if not isinstance(proofs, dict):
            raise ValueError('Training execution lineage is unknown')
        for key, dataset_id in proofs.items():
            if not isinstance(key, str) or not key.isdecimal() or type(dataset_id) is not int or dataset_id < 1:
                raise ValueError('Training execution lineage is unknown')
            digest = record.details.get('run_digests', {}).get(key)
            if not isinstance(digest, str) or len(digest) != 64:
                raise ValueError('Training execution lineage is unknown')
            proof = (dataset_id, digest)
            if key in proven and proven[key] != proof:
                raise ValueError('Training execution lineage is inconsistent')
            proven[key] = proof
    return {run.pk for run in TrainingRun.objects.filter(
        dataset__knowledge_base_id=library_id, pk__in=proven, status='cancelled',
        started_at__isnull=True, completed_at__isnull=False, content_retired_at__isnull=False,
        artifact_ref='', artifact_sha256='', config={}, metrics={}, error_code='source_deleted')
        if proven[str(run.pk)] == (run.dataset_id, run.retired_content_sha256)}


def version_training_pending(version_id):
    from .training_empty_cleanup import training_empty_proof
    from .models import TrainingEmptyIntent
    samples = TrainingSample.objects.filter(source_version_id=version_id)
    dataset_ids = samples.values('dataset_id')
    library_id = DocumentVersion.objects.values_list('document__knowledge_base_id', flat=True).get(pk=version_id)
    empty_runs = {run_id for run_id in TrainingEmptyIntent.objects.filter(deletion__version_id=version_id)
                  .values_list('run_id', flat=True).distinct() if training_empty_proof(version_id, run_id) is not None}
    return (samples.filter(Q(content__isnull=True) | Q(content__content_retired_at__isnull=True)).exists()
            or TrainingDataset.objects.filter(pk__in=dataset_ids, content_retired_at__isnull=True).exists()
            or TrainingRun.objects.filter(dataset_id__in=dataset_ids).exclude(
                pk__in=_unstarted_runs_retired(library_id) | empty_runs).exists()
            or AdapterRelease.objects.filter(Q(dataset_id__in=dataset_ids) | Q(training_run__dataset_id__in=dataset_ids)).exists()
            or AdapterRelease.objects.filter(knowledge_base_id=library_id, dataset__isnull=True, training_run__isnull=True).exists()
            or AdapterReleaseEvent.objects.filter(knowledge_base_id=library_id, from_release__isnull=True, to_release__isnull=True).exists())
