import hashlib
import json
import math
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, Sum
from django.db.models.functions import Greatest
from django.utils import timezone

from documents.models import DocumentVersion
from ingestion.models import ParseArtifact
from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import visible_to
from knowledge_bases.workspace_administration import (workflow_administrator,
    workflow_libraries, workspace_workflows_enabled)

from .dataset import KNOWN_SPLITS, audit_training_splits, dataset_fingerprint
from .artifacts import ArtifactVerificationError, verify_training_artifact
from .models import (
    AdapterRelease,
    AdapterReleaseEvent,
    AdapterReleaseEventContent,
    EgressAttempt,
    EgressPolicy,
    EvidenceFeedback,
    ReviewTask,
    ReviewAttempt,
    ReviewAttemptContent,
    ReviewScanReceipt,
    ReviewScanState,
    TrainingDataset,
    TrainingExecution,
    TrainingRun,
    TrainingSample,
    TrainingSampleContent,
)


class ReviewConflict(Exception):
    pass


class TrainingPermissionDenied(PermissionError):
    pass


class TrainingImportRejected(ValueError):
    def __init__(self, report):
        self.report = report
        super().__init__('Training dataset was rejected')


class EgressDenied(PermissionError):
    pass


def _nonnegative_int(value):
    return type(value) is int and value >= 0


def _authorized_task(task_id, actor, *, workspace_workflow=False):
    if type(task_id) is not int or task_id < 1:
        raise ReviewTask.DoesNotExist
    if workspace_workflow and workspace_workflows_enabled():
        from django.contrib.auth import get_user_model
        from identity.models import IdentityState
        if workflow_administrator(actor) is None:
            raise ReviewTask.DoesNotExist
        # Lifecycle changes use this same user-before-library lock boundary.
        get_user_model().objects.select_for_update().filter(pk=actor.pk).first()
        IdentityState.objects.select_for_update().filter(user_id=actor.pk).first()
        if workflow_administrator(actor) is None:
            raise ReviewTask.DoesNotExist
    library_id = ReviewTask.objects.filter(pk=task_id).values_list('version__document__knowledge_base_id', flat=True).first()
    if library_id is None:
        raise ReviewTask.DoesNotExist
    KnowledgeBase.objects.select_for_update().get(pk=library_id)
    libraries = (workflow_libraries(actor, 'review') if workspace_workflow
                 else visible_to(actor, 'review'))
    return ReviewTask.objects.select_for_update(of=('self',)).select_related(
        'version__document__knowledge_base').get(
        pk=task_id,
        version__document__knowledge_base_id__in=libraries.values('pk'))


def _ensure_current(task):
    if (task.content_retired_at is not None or task.version.status == DocumentVersion.Status.WITHDRAWN
            or DocumentVersion.objects.filter(pk=task.version_id, deletion_request__isnull=False).exists()):
        raise ReviewConflict('Review input is withdrawn')
    if task.input_sha256 != task.version.sha256:
        raise ReviewConflict('Review input changed')
    if task.input_policy_version != task.version.document.knowledge_base.policy_version:
        raise ReviewConflict('Review authorization policy changed')
    if DocumentVersion.objects.filter(
            document_id=task.version.document_id,
            version__gt=task.version.version).exists():
        raise ReviewConflict('A newer document version exists')

    # Daily graph review tasks carry an immutable candidate snapshot in their
    # decision details.  Keep the check here, immediately before both local
    # decisions and external calls, so a late result cannot overwrite a newer
    # candidate revision or a fact that has already been independently
    # reviewed.  The row lock also serializes this check with candidate review.
    details = task.decision_details if isinstance(task.decision_details, dict) else {}
    candidate_id = details.get('graph_candidate_id')
    if candidate_id is None:
        return
    if not settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED:
        raise ReviewConflict('Graph review requires the knowledge graph module')
    from knowledge_graph.models import GraphCandidate, ReviewStatus
    candidate_revision = details.get('graph_candidate_revision')
    candidate_evidence_sha256 = details.get('graph_candidate_evidence_sha256')
    if (type(candidate_id) is not int or candidate_id < 1
            or type(candidate_revision) is not int or candidate_revision < 1
            or not isinstance(candidate_evidence_sha256, str)
            or len(candidate_evidence_sha256) != 64):
        raise ReviewConflict('Graph review binding is invalid')
    candidate = (GraphCandidate.objects.select_for_update()
                 .select_related('chunk__version__document')
                 .filter(pk=candidate_id).first())
    if (candidate is None
            or candidate.revision != candidate_revision
            or candidate.evidence_sha256 != candidate_evidence_sha256
            or candidate.status not in (ReviewStatus.CANDIDATE, ReviewStatus.PENDING)
            or candidate.source_sha256 != task.input_sha256
            or candidate.policy_version != task.input_policy_version
            or not candidate.chunk.is_current
            or candidate.chunk.version.status not in (
                DocumentVersion.Status.REVIEW, DocumentVersion.Status.SEARCHABLE)
            or candidate.chunk.version.sha256 != candidate.source_sha256
            or candidate.chunk.version.document.knowledge_base_id
            != task.version.document.knowledge_base_id):
        raise ReviewConflict('Graph candidate changed')


@transaction.atomic
def enqueue_review(version_id, kind, model_name, prompt_version, *,
                   external_allowed=False, estimated_cost_microunits=0):
    if (type(version_id) is not int or version_id < 1
            or not all(isinstance(value, str) and value.strip()
                       for value in (kind, model_name, prompt_version))
            or len(kind) > 32 or len(model_name.strip()) > 128
            or len(prompt_version.strip()) > 64
            # A review model is a local label, never a URL or endpoint.  Keep
            # URI-shaped values out of the durable queue even when an operator
            # varies casing or adds surrounding whitespace.
            or '://' in model_name.strip()
            or not _nonnegative_int(estimated_cost_microunits)):
        raise ValueError('Invalid review input')
    model_name = model_name.strip()
    prompt_version = prompt_version.strip()
    if external_allowed:
        raise PermissionError(
            'External review requires an approved data egress policy at execution time')
    library_id = DocumentVersion.objects.filter(pk=version_id).values_list('document__knowledge_base_id', flat=True).first()
    if library_id is None:
        raise DocumentVersion.DoesNotExist
    KnowledgeBase.objects.select_for_update().get(pk=library_id)
    version = DocumentVersion.objects.select_for_update(of=('self',)).select_related(
        'document__knowledge_base').get(pk=version_id)
    if version.status == DocumentVersion.Status.WITHDRAWN or hasattr(version, 'deletion_request'):
        raise ReviewConflict('Withdrawn versions cannot be reviewed')
    defaults = {
        'input_sha256': version.sha256,
        'input_policy_version': version.document.knowledge_base.policy_version,
        'estimated_cost_microunits': estimated_cost_microunits,
        'external_allowed': False,
    }
    task, created = ReviewTask.objects.get_or_create(
        version=version, kind=kind, model_name=model_name,
        prompt_version=prompt_version,
        input_policy_version=defaults['input_policy_version'], defaults=defaults)
    if not created and (
            task.content_retired_at is not None
            or task.input_sha256 != defaults['input_sha256']
            or task.estimated_cost_microunits != estimated_cost_microunits
            or task.input_policy_version != defaults['input_policy_version']):
        raise ReviewConflict('Idempotency key conflicts with existing review input')
    return task


@transaction.atomic
def schedule_daily_reviews(candidates, *, model_name, prompt_version):
    if isinstance(candidates, (str, bytes)):
        raise ValueError('Invalid candidates')
    try:
        candidates = list(candidates)
    except TypeError as exc:
        raise ValueError('Invalid candidates') from exc
    tasks = []
    seen = set()
    allowed_kinds = {'new', 'changed', 'low_confidence', 'conflict', 'sample'}
    for candidate in candidates:
        if (not isinstance(candidate, (tuple, list)) or len(candidate) != 2
                or type(candidate[0]) is not int or candidate[0] < 1
                or candidate[1] not in allowed_kinds):
            raise ValueError('Invalid daily review candidate')
        key = (candidate[0], candidate[1])
        if key in seen:
            continue
        seen.add(key)
        tasks.append(enqueue_review(
            candidate[0], candidate[1], model_name, prompt_version))
    return tasks


def _scan_kind(candidate, source, source_id):
    if source == 'document':
        return 'new' if candidate.version == 1 else 'changed'
    if source == 'graph':
        return f'graph_low_{source_id}'
    if source == 'feedback':
        return f'feedback_{source_id}'
    return f'parse_quality_{source_id}'


def _scan_task(version, kind, model_name, prompt_version):
    return enqueue_review(version.pk, kind, model_name, prompt_version)


def _bind_graph_candidate_snapshot(task, candidate):
    """Bind a graph review task to the candidate revision it scanned."""
    details = dict(task.decision_details or {})
    binding = {
        'graph_candidate_id': candidate.pk,
        'graph_candidate_revision': candidate.revision,
        'graph_candidate_evidence_sha256': candidate.evidence_sha256,
    }
    existing = {key: details.get(key) for key in binding}
    if any(key in details and existing[key] != value for key, value in binding.items()):
        raise ReviewConflict('Graph review binding changed')
    if existing == binding:
        return task
    details.update(binding)
    task.decision_details = details
    task.save(update_fields=['decision_details'])
    return task


@transaction.atomic
def scan_daily_reviews(*, model_name, prompt_version, limit=100,
                       knowledge_base_ids=None, now=None):
    """Queue a bounded local review pass and record source receipts.

    The scanner never calls an external provider. A receipt is written only
    after the task snapshot is durably present, so a crash before commit leaves
    the source eligible for the next pass. Eligibility queries exclude newer
    document versions and only inspect reviewable graph/feedback sources.
    """
    if (not isinstance(model_name, str) or not model_name.strip()
            or len(model_name) > 128 or model_name.startswith(('http://', 'https://'))
            or not isinstance(prompt_version, str) or not prompt_version.strip()
            or len(prompt_version) > 64 or type(limit) is not int or not 1 <= limit <= 1000):
        raise ValueError('Invalid daily review scan')
    if knowledge_base_ids is None:
        libraries = list(KnowledgeBase.objects.select_for_update().filter(
            published=True).order_by('pk'))
    else:
        if (not isinstance(knowledge_base_ids, (list, tuple, set))
                or any(type(item) is not int or item < 1 for item in knowledge_base_ids)):
            raise ValueError('Invalid knowledge base scope')
        libraries = list(KnowledgeBase.objects.select_for_update().filter(
            pk__in=sorted(set(knowledge_base_ids)), published=True).order_by('pk'))
    now = now or timezone.now()
    if timezone.is_naive(now):
        raise ValueError('Scan time must be timezone-aware')

    queued = []
    for library in libraries:
        if len(queued) >= limit:
            break
        state, _ = ReviewScanState.objects.select_for_update().get_or_create(
            knowledge_base=library, model_name=model_name.strip(),
            prompt_version=prompt_version.strip(), policy_version=library.policy_version)
        state.last_started_at = now
        state.save(update_fields=['last_started_at', 'updated_at'])
        remaining = limit - len(queued)
        source_counts = {'document': 0, 'graph': 0, 'feedback': 0, 'artifact': 0}

        newer = DocumentVersion.objects.filter(
            document_id=OuterRef('document_id'), version__gt=OuterRef('version'))
        versions = (DocumentVersion.objects.filter(
            document__knowledge_base=library,
            deletion_request__isnull=True,
            status__in=[DocumentVersion.Status.REVIEW, DocumentVersion.Status.SEARCHABLE])
            .annotate(has_newer=Exists(newer)).filter(has_newer=False)
            .exclude(pk__in=ReviewScanReceipt.objects.filter(
                state=state, source='document').values('source_id'))
            .order_by('pk')[:remaining])
        for version in versions:
            task = _scan_task(version, _scan_kind(version, 'document', version.pk),
                              model_name.strip(), prompt_version.strip())
            ReviewScanReceipt.objects.create(
                state=state, source='document', source_id=version.pk, task=task,
                source_sha256=version.sha256)
            queued.append(task); source_counts['document'] += 1; remaining -= 1
            state.document_cursor = max(state.document_cursor, version.pk)
            if not remaining: break

        if remaining and settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED:
            from knowledge_graph.models import GraphCandidate, ReviewStatus
            graph_newer = DocumentVersion.objects.filter(
                document_id=OuterRef('chunk__version__document_id'),
                version__gt=OuterRef('chunk__version__version'))
            candidates = (GraphCandidate.objects.filter(
                knowledge_base=library, status__in=[ReviewStatus.CANDIDATE, ReviewStatus.PENDING],
                content_retired_at__isnull=True, chunk__version__deletion_request__isnull=True,
                source_sha256=F('chunk__version__sha256'),
                policy_version=library.policy_version,
                chunk__is_current=True,
                chunk__version__status__in=[DocumentVersion.Status.REVIEW,
                                             DocumentVersion.Status.SEARCHABLE])
                .filter(Q(confidence__isnull=True) | Q(confidence__lt=0.7))
                .annotate(has_newer=Exists(graph_newer)).filter(has_newer=False)
                .exclude(pk__in=ReviewScanReceipt.objects.filter(
                    state=state, source='graph').values('source_id'))
                .select_related('chunk__version').order_by('pk')[:remaining])
            for candidate in candidates:
                task = _scan_task(
                    candidate.chunk.version,
                    _scan_kind(candidate, 'graph', candidate.pk),
                    model_name.strip(), prompt_version.strip())
                _bind_graph_candidate_snapshot(task, candidate)
                ReviewScanReceipt.objects.create(
                    state=state, source='graph', source_id=candidate.pk, task=task,
                    source_sha256=candidate.source_sha256)
                queued.append(task); source_counts['graph'] += 1; remaining -= 1
                state.graph_cursor = max(state.graph_cursor, candidate.pk)
                if not remaining: break

        if remaining:
            feedback_newer = DocumentVersion.objects.filter(
                document_id=OuterRef('chunk__version__document_id'),
                version__gt=OuterRef('chunk__version__version'))
            feedback = (EvidenceFeedback.objects.filter(
                chunk__version__document__knowledge_base=library,
                chunk__version__deletion_request__isnull=True,
                content_retired_at__isnull=True,
                status=EvidenceFeedback.Status.PENDING,
                source_sha256=F('chunk__version__sha256'),
                policy_version=library.policy_version,
                chunk__is_current=True,
                chunk__version__status__in=[DocumentVersion.Status.REVIEW,
                                             DocumentVersion.Status.SEARCHABLE])
                .annotate(has_newer=Exists(feedback_newer)).filter(has_newer=False)
                .exclude(pk__in=ReviewScanReceipt.objects.filter(
                    state=state, source='feedback').values('source_id'))
                .select_related('chunk__version').order_by('pk')[:remaining])
            for item in feedback:
                task = _scan_task(
                    item.chunk.version, _scan_kind(item, 'feedback', item.pk),
                    model_name.strip(), prompt_version.strip())
                ReviewScanReceipt.objects.create(
                    state=state, source='feedback', source_id=item.pk, task=task,
                    source_sha256=item.source_sha256)
                queued.append(task); source_counts['feedback'] += 1; remaining -= 1
                state.feedback_cursor = max(state.feedback_cursor, item.pk)
                if not remaining: break

        if remaining:
            artifact_newer = DocumentVersion.objects.filter(
                document_id=OuterRef('task__version__document_id'),
                version__gt=OuterRef('task__version__version'))
            artifacts = (ParseArtifact.objects.filter(
                task__version__document__knowledge_base=library,
                task__version__deletion_request__isnull=True,
                quality_status=ParseArtifact.QualityStatus.REVIEW,
                source_sha256=F('task__version__sha256'),
                task__version__status__in=[DocumentVersion.Status.REVIEW,
                                           DocumentVersion.Status.SEARCHABLE])
                .annotate(has_newer=Exists(artifact_newer)).filter(has_newer=False)
                .exclude(pk__in=ReviewScanReceipt.objects.filter(
                    state=state, source='artifact').values('source_id'))
                .select_related('task__version').order_by('pk')[:remaining])
            for artifact in artifacts:
                task = _scan_task(
                    artifact.task.version,
                    _scan_kind(artifact, 'artifact', artifact.pk),
                    model_name.strip(), prompt_version.strip())
                ReviewScanReceipt.objects.create(
                    state=state, source='artifact', source_id=artifact.pk, task=task,
                    source_sha256=artifact.source_sha256)
                queued.append(task); source_counts['artifact'] += 1; remaining -= 1
                state.artifact_cursor = max(state.artifact_cursor, artifact.pk)
                if not remaining: break

        state.last_batch_count = sum(source_counts.values())
        state.last_completed_at = now
        state.save(update_fields=[
            'document_cursor', 'graph_cursor', 'feedback_cursor', 'artifact_cursor',
            'last_completed_at', 'last_batch_count', 'updated_at'])
    return queued


def retry_review(task_id, actor, *, expected_revision):
    """Re-open a deferred task using an optimistic, revision-checked command."""
    if type(expected_revision) is not int or expected_revision < 1:
        raise ValueError('Expected revision is required')
    with transaction.atomic():
        task = _authorized_task(task_id, actor, workspace_workflow=True)
        _ensure_current(task)
        if task.revision != expected_revision:
            raise ReviewConflict('Review revision changed')
        if task.decision != ReviewTask.Decision.DEFERRED:
            raise ReviewConflict('Only deferred reviews can be retried')
        task.decision = ReviewTask.Decision.PENDING
        task.review_path = ReviewTask.Path.MANUAL
        task.retry_count += 1
        task.retry_at = None
        task.revision += 1
        details = dict(task.decision_details or {})
        details['retry_requested_at'] = timezone.now().isoformat()
        details['fallback'] = 'manual'
        task.decision_details = details
        task.decided_by = None
        task.decided_at = None
        task.save(update_fields=[
            'decision', 'review_path', 'retry_count', 'retry_at', 'revision',
            'decision_details', 'decided_by', 'decided_at'])
        return task


@transaction.atomic
def complete_review(task_id, decision, actor, *, actual_cost_microunits=None,
                    details=None, expected_revision=None):
    task = _authorized_task(task_id, actor, workspace_workflow=True)
    if decision not in {
            ReviewTask.Decision.ACCEPTED,
            ReviewTask.Decision.REJECTED,
            ReviewTask.Decision.DEFERRED}:
        raise ValueError('Invalid decision')
    if actual_cost_microunits is not None and not _nonnegative_int(actual_cost_microunits):
        raise ValueError('Invalid cost')
    if details is None:
        details = {}
    if not isinstance(details, dict):
        raise ValueError('Invalid decision details')
    if expected_revision is not None and (
            type(expected_revision) is not int or expected_revision < 1):
        raise ValueError('Invalid expected revision')
    _ensure_current(task)
    if expected_revision is not None and task.revision != expected_revision:
        raise ReviewConflict('Review revision changed')
    if task.decision != ReviewTask.Decision.PENDING:
        if task.decision != decision:
            raise ReviewConflict('Review already decided')
        return task
    if task.revision > 1 and expected_revision is None:
        raise ReviewConflict('Expected revision is required after a prior decision')
    try:
        json.dumps(details, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError('Invalid decision details') from exc
    if decision == ReviewTask.Decision.DEFERRED:
        retry_after = details.get('retry_after_seconds', 86400)
        if type(retry_after) is not int or not 60 <= retry_after <= 2_592_000:
            raise ValueError('Invalid retry delay')
        details = {**details, 'fallback': 'manual'}
        task.retry_at = timezone.now() + timedelta(seconds=retry_after)
        task.review_path = ReviewTask.Path.MANUAL
    task.decision = decision
    task.decided_by = actor
    task.decided_at = timezone.now()
    if actual_cost_microunits is not None:
        task.actual_cost_microunits = actual_cost_microunits
    task.decision_details = details
    task.revision += 1
    attempt_number = task.retry_count + 1
    attempt = ReviewAttempt.objects.create(
        task=task, attempt_number=attempt_number,
        input_sha256=task.input_sha256,
        input_policy_version=task.input_policy_version,
        review_path=task.review_path, decision=decision,
        status=(ReviewAttempt.Status.DEFERRED if decision == ReviewTask.Decision.DEFERRED
                else ReviewAttempt.Status.COMPLETED),
        details_sha256=hashlib.sha256(json.dumps(details, sort_keys=True, ensure_ascii=False,
            separators=(',', ':'), allow_nan=False).encode()).hexdigest(), decided_by=actor)
    ReviewAttemptContent.objects.create(attempt=attempt, details=details)
    task.save(update_fields=[
        'decision', 'decided_by', 'decided_at', 'actual_cost_microunits',
        'decision_details', 'retry_at', 'review_path', 'revision'])
    return task


def _approved_policy(provider, task, purpose, payload, estimated_cost_microunits,
                     redaction_evidence):
    if (not isinstance(provider, str) or not provider.strip()
            or not isinstance(purpose, str) or not purpose.strip()
            or not isinstance(payload, dict) or not payload
            or not all(isinstance(field, str) and field for field in payload)
            or not _nonnegative_int(estimated_cost_microunits)
            or estimated_cost_microunits == 0
            or not isinstance(redaction_evidence, str)):
        raise EgressDenied('Data egress denied')
    policy = EgressPolicy.objects.select_for_update(of=('self',)).select_related(
        'approved_by').filter(provider=provider, enabled=True).first()
    if (policy is None or policy.approved_by_id is None or policy.approved_at is None
            or not policy.approved_by.is_active
            or policy.approved_at > timezone.now()
            or not visible_to(policy.approved_by, 'manage_acl').filter(
                pk=task.version.document.knowledge_base_id).exists()
            or not isinstance(policy.allowed_purposes, list)
            or not all(isinstance(value, str) and value for value in policy.allowed_purposes)
            or purpose not in policy.allowed_purposes
            or not isinstance(policy.allowed_fields, list)
            or not all(isinstance(value, str) and value for value in policy.allowed_fields)
            or not set(payload).issubset(set(policy.allowed_fields))
            or task.version.document.knowledge_base.security_level > policy.max_security_level
            or not policy.retention_policy.strip() or not policy.credential_ref.strip()
            or policy.requires_redaction and not redaction_evidence.strip()):
        raise EgressDenied('Data egress denied')
    spent = EgressAttempt.objects.filter(
        policy=policy, created_at__date=timezone.localdate()).aggregate(
        total=Sum(Greatest(
            'estimated_cost_microunits', 'actual_cost_microunits')))['total'] or 0
    if spent + estimated_cost_microunits > policy.daily_budget_microunits:
        raise EgressDenied('Data egress denied')
    return policy


def execute_external_review(task_id, actor, *, provider, purpose, payload,
                            estimated_cost_microunits, redaction_evidence, client):
    if not callable(client):
        raise ValueError('External client must be callable')
    with transaction.atomic():
        task = _authorized_task(task_id, actor)
        _ensure_current(task)
        if task.decision != ReviewTask.Decision.PENDING:
            raise ReviewConflict('Review already decided')
        policy = _approved_policy(
            provider, task, purpose, payload, estimated_cost_microunits,
            redaction_evidence)
        attempt = EgressAttempt.objects.create(
            task=task, policy=policy, policy_version=policy.policy_version,
            provider=provider, purpose=purpose, payload_fields=sorted(payload),
            redaction_evidence=redaction_evidence,
            estimated_cost_microunits=estimated_cost_microunits)

    try:
        response = client(payload)
    except Exception:
        EgressAttempt.objects.filter(pk=attempt.pk).update(
            status=EgressAttempt.Status.FAILED, error_code='client_error',
            completed_at=timezone.now())
        raise

    if (not isinstance(response, dict)
            or not isinstance(response.get('candidate'), dict)
            or not _nonnegative_int(response.get('cost_microunits'))):
        EgressAttempt.objects.filter(pk=attempt.pk).update(
            status=EgressAttempt.Status.FAILED, error_code='invalid_response',
            completed_at=timezone.now())
        raise ValueError('Invalid external review response')
    try:
        json.dumps(response['candidate'])
    except (TypeError, ValueError) as exc:
        EgressAttempt.objects.filter(pk=attempt.pk).update(
            status=EgressAttempt.Status.FAILED, error_code='invalid_response',
            completed_at=timezone.now())
        raise ValueError('Invalid external review response') from exc

    actual_cost = response['cost_microunits']
    if actual_cost > estimated_cost_microunits:
        EgressAttempt.objects.filter(pk=attempt.pk).update(
            status=EgressAttempt.Status.FAILED,
            actual_cost_microunits=actual_cost,
            error_code='cost_exceeded_reservation', completed_at=timezone.now())
        raise EgressDenied('External response exceeded reserved budget')
    with transaction.atomic():
        KnowledgeBase.objects.select_for_update().get(pk=task.version.document.knowledge_base_id)
        attempt = EgressAttempt.objects.select_for_update().get(pk=attempt.pk)
        policy = EgressPolicy.objects.select_for_update().get(pk=attempt.policy_id)
        task = ReviewTask.objects.select_for_update().select_related(
            'version__document__knowledge_base').get(pk=task_id)
        still_authorized = visible_to(actor, 'review').filter(
            pk=task.version.document.knowledge_base_id).exists()
        try:
            _ensure_current(task)
            current = (task.decision == ReviewTask.Decision.PENDING
                       and policy.enabled
                       and policy.policy_version == attempt.policy_version)
        except ReviewConflict:
            current = False
        if not still_authorized or not current:
            attempt.status = EgressAttempt.Status.STALE
            attempt.actual_cost_microunits = actual_cost
            attempt.error_code = 'stale_result'
            attempt.completed_at = timezone.now()
            attempt.save(update_fields=[
                'status', 'actual_cost_microunits', 'error_code', 'completed_at'])
            stale = True
        else:
            attempt.status = EgressAttempt.Status.SUCCEEDED
            attempt.actual_cost_microunits = actual_cost
            attempt.completed_at = timezone.now()
            attempt.save(update_fields=[
                'status', 'actual_cost_microunits', 'completed_at'])
            task.external_allowed = True
            task.egress_policy = attempt.policy
            task.review_path = ReviewTask.Path.EXTERNAL
            task.external_result = response['candidate']
            task.estimated_cost_microunits = estimated_cost_microunits
            task.actual_cost_microunits = actual_cost
            task.save(update_fields=[
                'external_allowed', 'egress_policy', 'review_path',
                'external_result', 'estimated_cost_microunits',
                'actual_cost_microunits'])
            stale = False
    if stale:
        raise ReviewConflict('External review result is stale')
    return task


def _valid_sha256(value):
    return (isinstance(value, str) and len(value) == 64
            and all(character in '0123456789abcdef' for character in value.lower()))


def _valid_artifact_ref(value, *, required=False):
    """Accept only an opaque, local artifact reference at the training boundary."""
    if not isinstance(value, str) or len(value) > 500 or any(
            ord(character) < 32 for character in value):
        return False
    value = value.strip()
    if required and not value:
        return False
    if not value:
        return True
    normalized = value.replace('\\', '/')
    return (not normalized.startswith('/') and '://' not in normalized
            and '..' not in normalized.split('/'))


def _json_object(value, message):
    if not isinstance(value, dict):
        raise ValueError(message)
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(message) from exc
    return value


def _authorized_training_dataset(dataset_id, actor):
    if type(dataset_id) is not int or dataset_id < 1:
        raise TrainingDataset.DoesNotExist
    library_id = TrainingDataset.objects.filter(pk=dataset_id).values_list('knowledge_base_id', flat=True).first()
    if library_id is None:
        raise TrainingDataset.DoesNotExist
    KnowledgeBase.objects.select_for_update().get(pk=library_id)
    dataset = TrainingDataset.objects.select_for_update(of=('self',)).select_related(
        'knowledge_base').get(pk=dataset_id)
    if not visible_to(actor, 'manage').filter(pk=dataset.knowledge_base_id).exists():
        raise TrainingDataset.DoesNotExist
    return dataset


def _ensure_training_sources_available(dataset):
    if dataset.content_retired_at is not None:
        raise ReviewConflict('Training dataset content is retired')
    if dataset.samples.filter(Q(source_version__deletion_request__isnull=False)
            | Q(source_version__status=DocumentVersion.Status.WITHDRAWN)).exists():
        raise ReviewConflict('Training source is withdrawn')


def _check_training_dataset_current(dataset):
    if dataset.status != TrainingDataset.Status.READY:
        raise ReviewConflict('Training dataset is not ready')
    library = KnowledgeBase.objects.select_for_update().get(pk=dataset.knowledge_base_id)
    if not library.published:
        raise ReviewConflict('Training knowledge base is unpublished')
    if library.policy_version != dataset.policy_version:
        raise ReviewConflict('Training dataset authorization policy changed')
    _ensure_training_sources_available(dataset)
    return library


@transaction.atomic
def import_training_dataset(actor, knowledge_base_id, name, version, splits, *, source_ref):
    """Persist a manager-authorized, immutable training manifest and its rows."""
    if (type(knowledge_base_id) is not int or knowledge_base_id < 1
            or not isinstance(name, str) or not name.strip() or len(name) > 128
            or type(version) is not int or version < 1
            or not isinstance(source_ref, str) or not source_ref.strip() or len(source_ref) > 256):
        raise ValueError('Invalid training dataset')

    library = KnowledgeBase.objects.select_for_update().filter(pk=knowledge_base_id).first()
    if (library is None
            or not visible_to(actor, 'manage').filter(pk=library.pk).exists()
            or not visible_to(actor, 'read').filter(pk=library.pk).exists()):
        raise TrainingPermissionDenied('Training data access is not permitted')

    report = audit_training_splits(splits, knowledge_base_id=library.pk)
    report = {**report, 'reasons': list(report.get('reasons', []))}
    if not report['valid']:
        raise TrainingImportRejected(report)
    try:
        fingerprint = dataset_fingerprint(splits)
        manifest = json.loads(json.dumps(
            splits, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        report['valid'] = False
        report['reasons'].append({'code': 'invalid_manifest'})
        raise TrainingImportRejected(report) from exc

    if TrainingDataset.objects.filter(
            knowledge_base=library, name=name.strip(), version=version).exists():
        report['valid'] = False
        report['reasons'].append({'code': 'dataset_version_exists'})
        raise TrainingImportRejected(report)

    rows = []
    source_ids = set(report['source_version_ids'])
    versions = {
        item.pk: item for item in DocumentVersion.objects.filter(
            pk__in=source_ids, document__knowledge_base=library).select_related('document')
    }
    source_visible = bool(visible_to(actor, 'read').filter(pk=library.pk).exists())
    family_by_document = {}
    for split_name in KNOWN_SPLITS:
        for index, row in enumerate(splits.get(split_name, ())):
            if not isinstance(row, dict):
                continue
            version_id = row.get('document_version_id')
            source = versions.get(version_id)
            row_policy = row.get('authorization_policy_version', library.policy_version)
            metadata = row.get('metadata', {})
            if (source is None or not source_visible
                    or source.status == DocumentVersion.Status.WITHDRAWN
                    or hasattr(source, 'deletion_request')
                    or source.document.knowledge_base_id != library.pk):
                report['reasons'].append({
                    'code': 'source_not_authorized', 'split': split_name, 'index': index})
            elif source.status not in {
                    DocumentVersion.Status.REVIEW,
                    DocumentVersion.Status.SEARCHABLE,
            }:
                report['reasons'].append({
                    'code': 'source_not_reviewable', 'split': split_name, 'index': index})
            if not isinstance(metadata, dict):
                report['reasons'].append({
                    'code': 'invalid_sample_metadata', 'split': split_name, 'index': index})
            if source is not None:
                normalized_family = row.get('document_family', '').strip().casefold()
                previous_family = family_by_document.setdefault(
                    source.document_id, normalized_family)
                if previous_family != normalized_family:
                    report['reasons'].append({
                        'code': 'document_family_mismatch',
                        'split': split_name, 'index': index})
                rows.append((split_name, index, row, source, row_policy, metadata))

    if report['reasons']:
        report['valid'] = False
        raise TrainingImportRejected(report)

    dataset = TrainingDataset.objects.create(
        knowledge_base=library, name=name.strip(), version=version,
        source_ref=source_ref.strip(), dataset_fingerprint=fingerprint,
        policy_version=library.policy_version, manifest=manifest, created_by=actor)
    for split_name, index, row, source, row_policy, metadata in rows:
        content = {'document_family': row['document_family'].strip(), 'text': row['text'],
                   'authorization_ref': row['authorization_ref'].strip(), 'metadata': metadata}
        sample = TrainingSample.objects.create(
            dataset=dataset, split=split_name, row_index=index,
            source_version=source, source_sha256=row['source_sha256'],
            authorization_policy_version=row_policy, content_sha256=dataset_fingerprint(content))
        TrainingSampleContent.objects.create(sample=sample, **content)
    return dataset


@transaction.atomic
def revoke_training_dataset(dataset_id, actor, *, reason):
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        raise ValueError('Invalid dataset revocation')
    dataset = _authorized_training_dataset(dataset_id, actor)
    now = timezone.now()
    if dataset.status != TrainingDataset.Status.REVOKED:
        dataset.status = TrainingDataset.Status.REVOKED
        dataset.revoked_at = now
        dataset.revoke_reason = reason.strip()
        dataset.save(update_fields=['status', 'revoked_at', 'revoke_reason'])

    # A revoked snapshot can no longer be used by a queued/running job or an
    # adapter release.  Leaving either active would let a later caller use
    # data whose authorization has explicitly been withdrawn.  The transition
    # is serialized with the dataset row and each affected release/run, and
    # every release change gets an audit event.
    TrainingRun.objects.select_for_update().filter(
        dataset=dataset,
        status__in=[TrainingRun.Status.QUEUED, TrainingRun.Status.RUNNING],
    ).update(
        status=TrainingRun.Status.CANCELLED,
        error_code='dataset_revoked',
        completed_at=now,
    )
    releases = list(AdapterRelease.objects.select_for_update(of=('self',)).filter(
        Q(dataset=dataset) | Q(training_run__dataset=dataset),
        status__in=[AdapterRelease.Status.STAGED, AdapterRelease.Status.ACTIVE],
    ).select_related('knowledge_base'))
    for release in releases:
        release.status = AdapterRelease.Status.REJECTED
        report = dict(release.gate_report or {})
        report['valid'] = False
        reasons = list(report.get('reasons') or [])
        reasons.append({'code': 'training_dataset_revoked'})
        report['reasons'] = reasons
        release.gate_report = report
        release.save(update_fields=['status', 'gate_report'])
        _record_adapter_release_event(
            knowledge_base=release.knowledge_base,
            adapter_name=release.adapter_name,
            action=AdapterReleaseEvent.Action.REJECTED,
            actor=actor,
            to_release=release,
            details={'reason': 'training_dataset_revoked', 'dataset_id': dataset.pk},
        )
    return dataset


def _authorized_training_run(run_id, actor):
    if type(run_id) is not int or run_id < 1:
        raise TrainingRun.DoesNotExist
    library_id = TrainingRun.objects.filter(pk=run_id).values_list('dataset__knowledge_base_id', flat=True).first()
    if library_id is None:
        raise TrainingRun.DoesNotExist
    KnowledgeBase.objects.select_for_update().get(pk=library_id)
    run = TrainingRun.objects.select_for_update(of=('self',)).select_related(
        'dataset__knowledge_base').get(pk=run_id)
    if not visible_to(actor, 'manage').filter(pk=run.dataset.knowledge_base_id).exists():
        raise TrainingRun.DoesNotExist
    if run.content_retired_at is not None:
        raise ReviewConflict('Training run content is retired')
    return run


@transaction.atomic
def create_training_run(actor, dataset_id, adapter_name, base_model, *, method='lora', config=None):
    if (not isinstance(adapter_name, str) or not adapter_name.strip() or len(adapter_name) > 128
            or not isinstance(base_model, str) or not base_model.strip() or len(base_model) > 128
            or method not in {'sft', 'lora', 'qlora'}):
        raise ValueError('Invalid training run')
    dataset = _authorized_training_dataset(dataset_id, actor)
    _check_training_dataset_current(dataset)
    config = _json_object(config or {}, 'Invalid training configuration')
    if not dataset.samples.exists():
        raise ReviewConflict('Training dataset has no samples')
    return TrainingRun.objects.create(
        dataset=dataset, adapter_name=adapter_name.strip(), base_model=base_model.strip(),
        method=method, dataset_fingerprint=dataset.dataset_fingerprint,
        dataset_policy_version=dataset.policy_version, config=config, created_by=actor)


@transaction.atomic
def start_training_run(run_id, actor):
    run = _authorized_training_run(run_id, actor)
    if TrainingExecution.objects.filter(run=run).exists():
        raise ReviewConflict('Managed execution owns this training run')
    _check_training_dataset_current(run.dataset)
    if run.status != TrainingRun.Status.QUEUED:
        raise ReviewConflict('Training run is not queued')
    run.status = TrainingRun.Status.RUNNING
    run.started_at = timezone.now()
    run.save(update_fields=['status', 'started_at'])
    return run


@transaction.atomic
def complete_training_run(run_id, actor, *, status, metrics=None, artifact_ref='', artifact_sha256='', error_code=''):
    if status not in {
            TrainingRun.Status.SUCCEEDED, TrainingRun.Status.FAILED,
            TrainingRun.Status.CANCELLED}:
        raise ValueError('Invalid training run status')
    if not isinstance(error_code, str) or len(error_code) > 64:
        raise ValueError('Invalid training run error')
    if not _valid_artifact_ref(artifact_ref):
        raise ValueError('Invalid training artifact reference')
    run = _authorized_training_run(run_id, actor)
    if TrainingExecution.objects.filter(run=run).exists():
        raise ReviewConflict('Managed execution owns this training run')
    _check_training_dataset_current(run.dataset)
    if run.status != TrainingRun.Status.RUNNING:
        raise ReviewConflict('Training run is not running')
    metrics = _json_object(metrics or {}, 'Invalid training metrics')
    if status == TrainingRun.Status.SUCCEEDED:
        if (not _valid_artifact_ref(artifact_ref, required=True)
                or not _valid_sha256(artifact_sha256)):
            raise ValueError('Successful training requires a hashed artifact')
        error_code = ''
    elif artifact_sha256 and not _valid_sha256(artifact_sha256):
        raise ValueError('Invalid training artifact hash')
    if artifact_ref:
        verify_training_artifact(run, artifact_ref, artifact_sha256)
    run.status = status
    run.metrics = metrics
    run.artifact_ref = artifact_ref.strip() if isinstance(artifact_ref, str) else ''
    run.artifact_sha256 = artifact_sha256.lower() if artifact_sha256 else ''
    run.error_code = error_code
    run.completed_at = timezone.now()
    run.save(update_fields=[
        'status', 'metrics', 'artifact_ref', 'artifact_sha256', 'error_code', 'completed_at'])
    return run


finish_training_run = complete_training_run


REQUIRED_RELEASE_METRICS = {
    'domain_accuracy': 'min',
    'refusal_accuracy': 'min',
    'citation_accuracy': 'min',
    'general_accuracy': 'min',
    'latency_ms': 'max',
    'leakage_rate': 'max',
}


def _metric_reasons(metrics, requirements):
    if not isinstance(metrics, dict) or not isinstance(requirements, dict):
        return [{'code': 'invalid_metrics'}]
    try:
        json.dumps(metrics, ensure_ascii=False, allow_nan=False)
        json.dumps(requirements, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError):
        return [{'code': 'invalid_metrics'}]
    reasons = []
    rate_metrics = {
        'domain_accuracy', 'refusal_accuracy', 'citation_accuracy',
        'general_accuracy', 'leakage_rate',
    }
    for name, direction in REQUIRED_RELEASE_METRICS.items():
        value = metrics.get(name)
        rule = requirements.get(name)
        if (type(value) not in (int, float) or not math.isfinite(value)
                or not isinstance(rule, dict) or set(rule) != {direction}
                or type(rule[direction]) not in (int, float)
                or not math.isfinite(rule[direction])):
            reasons.append({'code': 'invalid_metric', 'metric': name})
            continue
        # Accuracy and leakage are proportions, while latency is a duration.
        # Reject impossible values before applying caller-provided thresholds;
        # otherwise a value such as 1.4 accuracy or negative latency could
        # satisfy a permissive release rule and be published.
        if (name in rate_metrics and not 0 <= value <= 1) or (
                name == 'latency_ms' and value < 0):
            reasons.append({'code': 'invalid_metric', 'metric': name})
            continue
        if (name in rate_metrics and not 0 <= rule[direction] <= 1) or (
                name == 'latency_ms' and rule[direction] < 0):
            reasons.append({'code': 'invalid_metric', 'metric': name})
            continue
        if direction == 'min' and value < rule['min']:
            reasons.append({'code': 'metric_below_minimum', 'metric': name})
        if direction == 'max' and value > rule['max']:
            reasons.append({'code': 'metric_above_maximum', 'metric': name})
    return reasons


@transaction.atomic
def _record_adapter_release_event(knowledge_base, adapter_name, action, actor, details,
                                  from_release=None, to_release=None):
    details = _json_object(details, 'Invalid adapter event details')
    event = AdapterReleaseEvent.objects.create(knowledge_base=knowledge_base, adapter_name=adapter_name,
        action=action, actor=actor, from_release=from_release, to_release=to_release,
        details_sha256=dataset_fingerprint(details))
    AdapterReleaseEventContent.objects.create(event=event, details=details)
    return event


def _authorized_release(release_id, actor):
    if type(release_id) is not int or release_id < 1:
        raise AdapterRelease.DoesNotExist
    allowed = Q(knowledge_base_id__in=visible_to(actor, 'manage').values('pk'))
    library_id = AdapterRelease.objects.filter(pk=release_id).values_list('knowledge_base_id', flat=True).first()
    if library_id is None:
        raise AdapterRelease.DoesNotExist
    KnowledgeBase.objects.select_for_update().get(pk=library_id)
    release = AdapterRelease.objects.select_for_update(of=('self',)).select_related(
        'knowledge_base', 'previous_release').get(allowed, pk=release_id)
    if release.content_retired_at is not None:
        raise ReviewConflict('Adapter release content is retired')
    return release


def _verify_release_artifact(release):
    run = release.training_run
    if (run is None or run.content_retired_at is not None or run.status != TrainingRun.Status.SUCCEEDED
            or release.dataset_id != run.dataset_id or run.dataset.knowledge_base_id != release.knowledge_base_id
            or release.dataset_fingerprint != run.dataset_fingerprint
            or run.dataset_fingerprint != run.dataset.dataset_fingerprint
            or run.dataset_policy_version != run.dataset.policy_version
            or run.dataset.policy_version != release.knowledge_base.policy_version
            or run.dataset.status != TrainingDataset.Status.READY
            or release.base_model != run.base_model or release.adapter_name != run.adapter_name
            or release.artifact_sha256 != run.artifact_sha256):
        raise ReviewConflict('Adapter artifact provenance is no longer valid')
    if TrainingExecution.objects.filter(run=run).exists():
        raise ReviewConflict('Synthetic execution is not publishable training')
    verify_training_artifact(run, run.artifact_ref, run.artifact_sha256)


@transaction.atomic
def publish_adapter(release_id, actor, splits=None, metrics=None, requirements=None):
    from operations.resource_pressure import require_resource_capacity
    from operations.authorization_gate import require_authorization_anchor
    release = _authorized_release(release_id, actor)
    require_resource_capacity('publish')
    require_authorization_anchor('knowledge_base', release.knowledge_base_id)
    if release.dataset_id is not None:
        _ensure_training_sources_available(release.dataset)
    if release.training_run_id is not None:
        if release.training_run.content_retired_at is not None:
            raise ReviewConflict('Training run content is retired')
        _ensure_training_sources_available(release.training_run.dataset)
    if release.status == AdapterRelease.Status.ACTIVE:
        _verify_release_artifact(release)
        require_authorization_anchor('knowledge_base', release.knowledge_base_id)
        return release
    if release.status != AdapterRelease.Status.STAGED:
        raise ReviewConflict('Adapter release is not staged')

    provenance_reasons = []
    if release.training_run_id is None:
        provenance_reasons.append({'code': 'training_artifact_provenance_missing'})
    if release.training_run_id is not None:
        training_run = TrainingRun.objects.select_for_update().select_related(
            'dataset__knowledge_base').get(pk=release.training_run_id)
        if TrainingExecution.objects.filter(run=training_run).exists():
            provenance_reasons.append({'code': 'synthetic_training_not_publishable'})
        dataset = release.dataset
        if dataset is None or training_run.dataset_id != dataset.pk:
            provenance_reasons.append({'code': 'training_dataset_mismatch'})
        else:
            if dataset.status != TrainingDataset.Status.READY:
                provenance_reasons.append({'code': 'training_dataset_not_ready'})
            if dataset.knowledge_base_id != release.knowledge_base_id:
                provenance_reasons.append({'code': 'training_scope_mismatch'})
            if training_run.status != TrainingRun.Status.SUCCEEDED:
                provenance_reasons.append({'code': 'training_run_not_succeeded'})
            if training_run.dataset_fingerprint != dataset.dataset_fingerprint:
                provenance_reasons.append({'code': 'training_dataset_fingerprint_mismatch'})
            if release.dataset_fingerprint != dataset.dataset_fingerprint:
                provenance_reasons.append({'code': 'release_dataset_fingerprint_mismatch'})
            if training_run.base_model != release.base_model:
                provenance_reasons.append({'code': 'training_base_model_mismatch'})
            if training_run.adapter_name != release.adapter_name:
                provenance_reasons.append({'code': 'training_adapter_name_mismatch'})
            if (dataset.knowledge_base.policy_version != dataset.policy_version
                    or training_run.dataset_policy_version != dataset.policy_version):
                provenance_reasons.append({'code': 'training_policy_changed'})
            if not _valid_sha256(training_run.artifact_sha256):
                provenance_reasons.append({'code': 'training_artifact_hash_missing'})
            elif release.artifact_sha256 and release.artifact_sha256 != training_run.artifact_sha256:
                provenance_reasons.append({'code': 'release_artifact_hash_mismatch'})
            else:
                release.artifact_sha256 = training_run.artifact_sha256
            try:
                verify_training_artifact(training_run, training_run.artifact_ref, training_run.artifact_sha256)
            except ArtifactVerificationError:
                provenance_reasons.append({'code': 'training_artifact_unverified'})
        if splits is None and dataset is not None:
            splits = dataset.manifest
    elif release.dataset_id is not None:
        dataset = TrainingDataset.objects.select_for_update().get(pk=release.dataset_id)
        if dataset.knowledge_base_id != release.knowledge_base_id:
            provenance_reasons.append({'code': 'training_scope_mismatch'})
        if dataset.status != TrainingDataset.Status.READY:
            provenance_reasons.append({'code': 'training_dataset_not_ready'})
        if dataset.knowledge_base.policy_version != dataset.policy_version:
            provenance_reasons.append({'code': 'training_policy_changed'})
        if release.dataset_fingerprint != dataset.dataset_fingerprint:
            provenance_reasons.append({'code': 'release_dataset_fingerprint_mismatch'})
        if splits is None:
            splits = dataset.manifest

    report = audit_training_splits(
        splits, knowledge_base_id=release.knowledge_base_id)
    reasons = provenance_reasons + list(report['reasons'])
    for split_name in KNOWN_SPLITS:
        if split_name not in report['splits']:
            reasons.append({'code': 'missing_split', 'split': split_name})
    reasons.extend(_metric_reasons(metrics, requirements))
    if not _valid_sha256(release.dataset_fingerprint):
        reasons.append({'code': 'invalid_dataset_fingerprint'})
    try:
        actual_dataset_fingerprint = dataset_fingerprint(splits)
    except (TypeError, ValueError):
        actual_dataset_fingerprint = None
        reasons.append({'code': 'invalid_dataset_fingerprint_input'})
    if (actual_dataset_fingerprint is not None
            and release.dataset_fingerprint != actual_dataset_fingerprint):
        reasons.append({
            'code': 'dataset_fingerprint_mismatch',
            'expected': release.dataset_fingerprint,
            'actual': actual_dataset_fingerprint,
        })
    gate_report = {
        'valid': not reasons,
        'reasons': reasons,
        'row_count': report['row_count'],
        'splits': report['splits'],
        'source_version_ids': report['source_version_ids'],
        'authorization_refs': report['authorization_refs'],
        'dataset_fingerprint': actual_dataset_fingerprint,
        'requirements': requirements if isinstance(requirements, dict) else {},
    }
    if reasons:
        release.status = AdapterRelease.Status.REJECTED
        release.gate_report = gate_report
        release.metrics = metrics if not _metric_reasons(metrics, requirements) else {}
        update_fields = ['status', 'gate_report', 'metrics']
        if release.artifact_sha256:
            update_fields.append('artifact_sha256')
        release.save(update_fields=update_fields)
        _record_adapter_release_event(
            knowledge_base=release.knowledge_base,
            adapter_name=release.adapter_name,
            action=AdapterReleaseEvent.Action.REJECTED,
            actor=actor, to_release=release,
            details={'gate_report': gate_report})
        return release

    previous = AdapterRelease.objects.select_for_update().filter(
        knowledge_base=release.knowledge_base,
        adapter_name=release.adapter_name,
        status=AdapterRelease.Status.ACTIVE).exclude(pk=release.pk).first()
    if previous:
        previous.status = AdapterRelease.Status.SUPERSEDED
        previous.save(update_fields=['status'])
    release.status = AdapterRelease.Status.ACTIVE
    release.metrics = metrics
    release.gate_report = gate_report
    release.previous_release = previous
    release.activated_by = actor
    release.activated_at = timezone.now()
    update_fields = [
        'status', 'metrics', 'gate_report', 'previous_release',
        'activated_by', 'activated_at']
    if release.artifact_sha256:
        update_fields.append('artifact_sha256')
    release.save(update_fields=update_fields)
    _record_adapter_release_event(
        knowledge_base=release.knowledge_base,
        adapter_name=release.adapter_name,
        action=AdapterReleaseEvent.Action.ACTIVATED,
        actor=actor, from_release=previous, to_release=release,
        details={'dataset_fingerprint': release.dataset_fingerprint,
                 'metrics': metrics})
    require_authorization_anchor('knowledge_base', release.knowledge_base_id)
    return release


@transaction.atomic
def rollback_adapter(release_id, actor, *, reason):
    from operations.resource_pressure import require_resource_capacity
    from operations.authorization_gate import require_authorization_anchor
    release = _authorized_release(release_id, actor)
    require_resource_capacity('publish')
    require_authorization_anchor('knowledge_base', release.knowledge_base_id)
    if (release.status != AdapterRelease.Status.ACTIVE
            or release.previous_release is None
            or release.previous_release.status != AdapterRelease.Status.SUPERSEDED
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500):
        raise ReviewConflict('Adapter release cannot be rolled back')
    # The library is already locked by _authorized_release. Nullable provenance
    # joins must not be row-lock targets on PostgreSQL.
    previous = AdapterRelease.objects.select_for_update(of=('self',)).select_related(
        'dataset', 'training_run').get(pk=release.previous_release_id)
    if previous.content_retired_at is not None:
        raise ReviewConflict('Adapter release content is retired')
    # Rollback is another publish operation from a governance perspective:
    # never reactivate an adapter whose source snapshot was revoked, whose
    # policy no longer matches the knowledge base, or whose training run did
    # not finish successfully. A legacy metadata-only release cannot satisfy
    # the artifact gate and is never a valid rollback target.
    if previous.dataset_id is not None:
        _ensure_training_sources_available(previous.dataset)
        if (previous.dataset.status != TrainingDataset.Status.READY
                or previous.dataset.policy_version != release.knowledge_base.policy_version
                or previous.dataset_fingerprint != previous.dataset.dataset_fingerprint):
            raise ReviewConflict('Previous adapter provenance is no longer valid')
    if previous.training_run_id is not None and previous.training_run.status != TrainingRun.Status.SUCCEEDED:
        raise ReviewConflict('Previous training run is not successful')
    if previous.training_run_id is not None:
        if previous.training_run.content_retired_at is not None:
            raise ReviewConflict('Training run content is retired')
        _ensure_training_sources_available(previous.training_run.dataset)
    _verify_release_artifact(previous)
    release.status = AdapterRelease.Status.ROLLED_BACK
    release.rolled_back_by = actor
    release.rolled_back_at = timezone.now()
    release.rollback_reason = reason
    release.save(update_fields=[
        'status', 'rolled_back_by', 'rolled_back_at', 'rollback_reason'])
    previous.status = AdapterRelease.Status.ACTIVE
    previous.save(update_fields=['status'])
    _record_adapter_release_event(
        knowledge_base=release.knowledge_base,
        adapter_name=release.adapter_name,
        action=AdapterReleaseEvent.Action.ROLLED_BACK,
        actor=actor, from_release=release, to_release=previous,
        details={'reason': reason})
    require_authorization_anchor('knowledge_base', release.knowledge_base_id)
    return previous
