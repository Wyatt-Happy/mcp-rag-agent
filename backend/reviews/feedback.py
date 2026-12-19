"""Human feedback remains a candidate bound to authorized, immutable evidence."""
import re
from datetime import timedelta
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from ingestion.models import ContentChunk
from ingestion.publication import publishable_artifacts
from knowledge_bases.services import visible_to
from .models import EvidenceFeedback
from .services import ReviewConflict


EVIDENCE_REFERENCE = re.compile(r'evidence:([1-9][0-9]{0,18})')
MAX_FEEDBACK_PER_MINUTE = 20


def _source_query(user, library_id, *, current_only=True):
    query = ContentChunk.objects.select_related('version__document', 'parse_artifact__task').filter(
        version__document__knowledge_base_id=library_id,
        version__document__knowledge_base_id__in=visible_to(user, 'read').values('pk'),
        version__status='searchable',
        version__deletion_request__isnull=True,
        parse_artifact__source_sha256=F('version__sha256'),
        parse_artifact__task__version_id=F('version_id'),
        parse_artifact__in=publishable_artifacts(), parse_artifact__quality_status__in=['ready', 'approved'])
    return query.filter(is_current=True) if current_only else query


def visible_feedback(user, library_id):
    return EvidenceFeedback.objects.select_related(
        'chunk__version__document', 'chunk__parse_artifact__task', 'reprocess_task').filter(
        chunk__in=_source_query(user, library_id, current_only=False),
        content_retired_at__isnull=True,
        source_sha256=F('chunk__version__sha256'),
    ).filter(Q(chunk__is_current=True) | Q(status='accepted', reprocess_task__isnull=False)
    ).filter(Q(submitted_by_id=getattr(user, 'pk', None)) | Q(
        chunk__version__document__knowledge_base_id__in=visible_to(user, 'review').values('pk')))


def _lock_scope(user, library_id):
    subject = get_user_model().objects.select_for_update().filter(pk=getattr(user, 'pk', None)).first()
    if subject is None or not subject.is_active:
        raise EvidenceFeedback.DoesNotExist
    library = visible_to(user, 'read').select_for_update().filter(pk=library_id).first()
    if library is None:
        raise EvidenceFeedback.DoesNotExist
    return library


@transaction.atomic
def submit_feedback(user, *, library_id, chunk_id, category, notes, submission_key):
    match = EVIDENCE_REFERENCE.fullmatch(chunk_id) if isinstance(chunk_id, str) else None
    if (type(library_id) is not int or not 0 < library_id < 2**63
            or not match or int(match[1]) >= 2**63
            or not isinstance(category, str) or category not in EvidenceFeedback.Category.values
            or not isinstance(notes, str) or not notes.strip() or len(notes) > 2000
            or not isinstance(submission_key, str)):
        raise ValueError('Invalid feedback')
    try:
        key = UUID(submission_key)
    except (ValueError, AttributeError) as exc:
        raise ValueError('Invalid submission key') from exc
    library = _lock_scope(user, library_id)
    chunk = _source_query(user, library_id).select_for_update(of=('self',)).filter(pk=int(match[1])).first()
    if chunk is None:
        raise EvidenceFeedback.DoesNotExist
    existing = EvidenceFeedback.objects.filter(submitted_by=user, submission_key=key).first()
    if existing:
        if existing.chunk_id != chunk.pk or existing.category != category or existing.notes != notes.strip():
            raise ReviewConflict('Submission key conflicts with feedback')
        return existing, False
    if EvidenceFeedback.objects.filter(submitted_by=user,
            created_at__gte=timezone.now() - timedelta(minutes=1)).count() >= MAX_FEEDBACK_PER_MINUTE:
        raise ReviewConflict('Feedback rate limit exceeded')
    feedback = EvidenceFeedback.objects.create(chunk=chunk, submitted_by=user, submission_key=key,
        category=category, notes=notes.strip(), source_sha256=chunk.version.sha256,
        policy_version=library.policy_version)
    if not visible_feedback(user, library_id).filter(pk=feedback.pk).exists():
        raise EvidenceFeedback.DoesNotExist
    return feedback, True


@transaction.atomic
def review_feedback(user, feedback_id, *, decision, expected_revision, notes):
    if (type(feedback_id) is not int or not 0 < feedback_id < 2**63
            or type(expected_revision) is not int or expected_revision < 1
            or not isinstance(decision, str) or decision not in {'accepted', 'rejected'}
            or not isinstance(notes, str) or not notes.strip() or len(notes) > 500):
        raise ValueError('Invalid feedback review')
    from ingestion.services import _lock_version_source_scope, queue_feedback_reparse
    from identity.models import IdentityState
    version_id = EvidenceFeedback.objects.filter(pk=feedback_id).values_list('chunk__version_id', flat=True).first()
    if version_id is None:
        raise EvidenceFeedback.DoesNotExist
    _lock_version_source_scope(version_id, additional_actor_id=user.pk)
    library_id = EvidenceFeedback.objects.filter(pk=feedback_id).values_list(
        'chunk__version__document__knowledge_base_id', flat=True).first()
    library = _lock_scope(user, library_id)
    if not visible_to(user, 'review').filter(pk=library_id).exists():
        raise EvidenceFeedback.DoesNotExist
    feedback = visible_feedback(user, library_id).select_for_update(of=('self',)).filter(pk=feedback_id).first()
    if feedback is None or feedback.submitted_by_id == user.pk:
        raise EvidenceFeedback.DoesNotExist
    if feedback.revision != expected_revision or feedback.status != EvidenceFeedback.Status.PENDING:
        raise ReviewConflict('Feedback revision changed')
    if feedback.policy_version != library.policy_version:
        raise ReviewConflict('Feedback policy changed; submit a new feedback after reviewing current scope')
    if decision == EvidenceFeedback.Status.ACCEPTED:
        try:
            feedback.reprocess_task = queue_feedback_reparse(user, feedback.chunk.parse_artifact.task_id)
        except ValueError as error:
            raise ReviewConflict('Reprocessing source or configuration changed') from error
        state, _created = IdentityState.objects.get_or_create(user_id=user.pk)
        feedback.reprocess_identity_revision = state.revision
    feedback.status = decision
    feedback.revision += 1
    feedback.reviewed_by = user
    feedback.reviewed_at = timezone.now()
    feedback.review_notes = notes.strip()
    feedback.save(update_fields=['status', 'revision', 'reviewed_by', 'reviewed_at', 'review_notes',
                                 'reprocess_task', 'reprocess_identity_revision'])
    return feedback


def reprocess_authorized(task):
    """The initiating review remains authorized through processing and publication."""
    from identity.models import IdentityState
    feedback = EvidenceFeedback.objects.select_related('reviewed_by', 'chunk__version__document').filter(
        reprocess_task_id=task.pk).first()
    if feedback is None:
        return True
    library_id = feedback.chunk.version.document.knowledge_base_id
    return bool(feedback.status == 'accepted' and feedback.content_retired_at is None
        and feedback.source_sha256 == feedback.chunk.version.sha256
        and feedback.chunk.version_id == task.version_id
        and IdentityState.objects.filter(user_id=feedback.reviewed_by_id,
            revision=feedback.reprocess_identity_revision, user__is_active=True).exists()
        and all(visible_to(feedback.reviewed_by, action).filter(
            pk=library_id, policy_version=feedback.policy_version).exists() for action in ('read', 'review')))


def serialize_feedback(feedback):
    from documents.evidence_preview import preview_locator
    chunk = feedback.chunk
    reprocess_status = feedback.reprocess_task.status if feedback.reprocess_task_id else ''
    if feedback.reprocess_task_id and ContentChunk.objects.filter(
            parse_artifact__task_id=feedback.reprocess_task_id, is_current=True).exists():
        reprocess_status = 'published'
    return {
        'id': feedback.pk, 'knowledge_base_id': chunk.version.document.knowledge_base_id,
        'version_id': chunk.version_id, 'document_name': chunk.version.document.name,
        'chunk_id': chunk.evidence_reference, 'parse_artifact_id': chunk.parse_artifact_id,
        'locator': preview_locator(chunk), 'source_text': chunk.text, 'category': feedback.category,
        'notes': feedback.notes, 'status': feedback.status, 'revision': feedback.revision,
        'submitted_by_id': feedback.submitted_by_id, 'reviewed_by_id': feedback.reviewed_by_id,
        'review_notes': feedback.review_notes,
        'reprocess_task_id': feedback.reprocess_task_id, 'reprocess_status': reprocess_status,
        'source_sha256': feedback.source_sha256, 'policy_version': feedback.policy_version,
        'created_at': feedback.created_at.isoformat(),
        'reviewed_at': feedback.reviewed_at.isoformat() if feedback.reviewed_at else None,
    }
