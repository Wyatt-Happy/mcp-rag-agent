"""审核正文退役；训练或已外发副本仍阻断未经证实的完整清理。"""
import hashlib
import json

from django.db import transaction
from django.utils import timezone

from documents.models import DocumentVersion
from knowledge_bases.models import KnowledgeBase
from .models import (EgressAttempt, EvidenceFeedback, ReviewAttempt, ReviewAttemptContent,
                     ReviewRetirement, ReviewTask)


def retire_version_reviews(version_id, actor):
    if not transaction.get_connection().in_atomic_block:
        raise ValueError('Review retirement requires a transaction')
    version = DocumentVersion.objects.select_related('document').get(pk=version_id)
    if version.status != 'withdrawn' or not hasattr(version, 'deletion_request'):
        raise ValueError('Source has not been withdrawn for deletion')
    KnowledgeBase.objects.select_for_update().get(pk=version.document.knowledge_base_id)
    tasks = list(ReviewTask.objects.select_for_update(of=('self',)).filter(version_id=version_id).order_by('pk'))
    feedback = list(EvidenceFeedback.objects.select_for_update(of=('self',)).filter(chunk__version_id=version_id).order_by('pk'))
    attempts = list(ReviewAttempt.objects.filter(task__version_id=version_id).order_by('pk'))
    # The KB/task locks serialize writers; joined append-only attempts are read
    # as provenance and must not require UPDATE privileges for row locking.
    contents = list(ReviewAttemptContent.objects.select_for_update(of=('self',)).filter(
        attempt__task__version_id=version_id).order_by('pk'))
    if (any(task.input_sha256 != version.sha256 for task in tasks)
            or any(item.source_sha256 != version.sha256 for item in feedback)
            or any(attempt.input_sha256 != version.sha256 for attempt in attempts)
            or {content.attempt_id for content in contents} != {attempt.pk for attempt in attempts}):
        raise ValueError('Review source lineage is inconsistent')
    digests = {attempt.pk: attempt.details_sha256 for attempt in attempts}
    for content in contents:
        if content.content_retired_at is None:
            digest = hashlib.sha256(json.dumps(content.details, sort_keys=True, ensure_ascii=False,
                separators=(',', ':'), allow_nan=False).encode()).hexdigest()
            if digest != digests[content.attempt_id]:
                raise ValueError('Review content integrity changed')
    now = timezone.now()
    needs_record = any(item.content_retired_at is None for item in tasks + feedback + contents)
    for task in tasks:
        task.content_retired_at = task.content_retired_at or now
        task.decision_details, task.external_result, task.retry_at = {}, {}, None
        task.save(update_fields=['content_retired_at', 'decision_details', 'external_result', 'retry_at'])
    for item in feedback:
        item.content_retired_at = item.content_retired_at or now
        item.notes, item.review_notes = '', ''
        item.save(update_fields=['content_retired_at', 'notes', 'review_notes'])
    for content in contents:
        content.content_retired_at = content.content_retired_at or now
        content.details = {}
        content.save(update_fields=['content_retired_at', 'details'])
    if needs_record:
        approval = version.deletion_request
        details = {'deletion_id': approval.pk, 'version_id': version.pk,
                   'approval_revision': approval.requested_revision, 'policy_version': approval.policy_version,
                   'task_ids': [task.pk for task in tasks], 'feedback_ids': [item.pk for item in feedback],
                   'attempt_digests': {str(key): value for key, value in digests.items()}}
        fingerprint = hashlib.sha256(json.dumps(details, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if not ReviewRetirement.objects.filter(version=version, asset_fingerprint=fingerprint).exists():
            ReviewRetirement.objects.create(version=version, deletion=approval, actor=actor,
                                             asset_fingerprint=fingerprint, details=details)


def version_assets_pending(version_id):
    from .training_deletion import version_training_pending
    return (EvidenceFeedback.objects.filter(chunk__version_id=version_id, content_retired_at__isnull=True).exists()
            or ReviewTask.objects.filter(version_id=version_id, content_retired_at__isnull=True).exists()
            or ReviewAttemptContent.objects.filter(attempt__task__version_id=version_id, content_retired_at__isnull=True).exists()
            or EgressAttempt.objects.filter(task__version_id=version_id).exists()
            or version_training_pending(version_id))
