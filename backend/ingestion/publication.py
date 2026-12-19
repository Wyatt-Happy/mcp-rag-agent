"""Artifact completion is separate from permission and publication state."""
from django.db.models import Q

from .models import ParseArtifact, ParseTask


def publishable_artifacts():
    return ParseArtifact.objects.filter(
        quality_status__in=[ParseArtifact.QualityStatus.READY, ParseArtifact.QualityStatus.APPROVED],
    ).filter(Q(task__status=ParseTask.Status.DONE) | Q(
        task__status=ParseTask.Status.REVIEW,
        quality_status=ParseArtifact.QualityStatus.APPROVED,
        task__sandbox_status=ParseTask.SandboxStatus.COMPLETED,
        task__completed_at__isnull=False, reviewed_by__isnull=False, reviewed_at__isnull=False))


def artifact_execution_accepted(artifact):
    if artifact is None or artifact.quality_status not in {
            ParseArtifact.QualityStatus.READY, ParseArtifact.QualityStatus.APPROVED}:
        return False
    task = artifact.task
    return task.status == ParseTask.Status.DONE or (
        task.status == ParseTask.Status.REVIEW
        and artifact.quality_status == ParseArtifact.QualityStatus.APPROVED
        and task.sandbox_status == ParseTask.SandboxStatus.COMPLETED
        and task.completed_at is not None
        and artifact.reviewed_by_id is not None and artifact.reviewed_at is not None)


def task_completion_immutable(task):
    # This only prevents mutation. A marker never grants publication authority.
    return isinstance(task.sandbox_record, dict) and 'native_product' in task.sandbox_record
