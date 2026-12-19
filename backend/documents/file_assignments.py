"""Explicit administrator file grants; source identity and library ACL never change."""
from datetime import datetime

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from identity.administration import current_administrator
from identity.models import IdentityState, UserDeletion
from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import Conflict
from .models import Document, DocumentVersion, FileAssignment
from .workspace import (_arguments, _audit, _available, _operator, _policy_changed,
                        _published, _subjects, visible_file_versions)
from identity.display import user_label


def assignment_administrator(actor):
    """Admission precedes target lookups, including unknown and invalid IDs."""
    if (not _available() or current_administrator(actor) is None
            or not _subjects(actor).exists()
            or KnowledgeBase.objects.filter(recovery_authorization_pending=True).exists()):
        raise PermissionError('Current administrator required')
    return actor


def eligible_assignment_versions(actor):
    assignment_administrator(actor)
    # browse deliberately ignores personal QA exclusion. Its shared provenance
    # guard permits NULL historical sources, but rejects damaged non-NULL ones.
    return _published(visible_file_versions(actor)).filter(document__sharing_allowed=True)


def assignment_metadata(row):
    return {'id': row.pk, 'version_id': row.version_id, 'user_id': row.user_id, 'user_name': user_label(row.user),
            'active': row.active, 'clearance': row.clearance,
            'expires_at': row.expires_at.isoformat() if row.expires_at else None,
            'revision': row.revision}


def _identifier(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError('Positive assignment identifier required')


def _lock_subjects(actor, user_id, *, require_active):
    # User deletion locks both subjects in this same order before inspecting
    # grants. Do not acquire only the actor first, then a lower-ID recipient.
    users = {row.pk: row for row in get_user_model().objects.select_for_update().filter(
        pk__in={actor.pk, user_id}).order_by('pk')}
    list(IdentityState.objects.select_for_update().filter(
        user_id__in=users).order_by('user_id'))
    subject = _operator(actor)
    assignment_administrator(actor)
    recipient = users.get(user_id)
    if recipient is None or require_active and (
            not _subjects(recipient).exists()
            or UserDeletion.objects.filter(user=recipient).exists()):
        raise get_user_model().DoesNotExist
    return subject, recipient


def _lock_version(version_id):
    candidate = DocumentVersion.objects.filter(pk=version_id).values(
        'document_id', 'document__knowledge_base_id').first()
    if candidate is None:
        raise DocumentVersion.DoesNotExist
    library = KnowledgeBase.objects.select_for_update().filter(
        pk=candidate['document__knowledge_base_id']).first()
    document = Document.objects.select_for_update().filter(pk=candidate['document_id']).first()
    if library is None or document is None or document.knowledge_base_id != library.pk:
        raise DocumentVersion.DoesNotExist
    version = DocumentVersion.objects.select_for_update(of=('self',)).filter(
        pk=version_id, document=document).first()
    if version is None:
        raise DocumentVersion.DoesNotExist
    return version, library


@transaction.atomic
def assign_file(actor, version_id, user_id, *, clearance, expires_at,
                expected_revision, reason):
    assignment_administrator(actor)
    _identifier(version_id)
    _identifier(user_id)
    reason = _arguments(expected_revision, reason, initial=True)
    if expected_revision >= 2**63 or type(clearance) is not int or not 0 <= clearance <= 3:
        raise ValueError('Invalid assignment revision or clearance')
    if expires_at is not None and (not isinstance(expires_at, datetime)
            or not timezone.is_aware(expires_at) or expires_at <= timezone.now()):
        raise ValueError('Future aware assignment expiry required')
    subject, recipient = _lock_subjects(actor, user_id, require_active=True)
    version, library = _lock_version(version_id)
    if not eligible_assignment_versions(actor).filter(pk=version.pk).exists():
        raise DocumentVersion.DoesNotExist
    if clearance < library.security_level:
        raise ValueError('Assignment clearance does not cover this version')
    row = FileAssignment.objects.select_for_update().filter(
        version=version, user=recipient).first()
    if expected_revision != (row.revision if row is not None else 0):
        raise Conflict('File assignment changed')
    if expires_at is not None and expires_at <= timezone.now():
        raise ValueError('Assignment expiry elapsed during confirmation')
    # Recheck lifecycle after resource acquisition; deletion/disable cannot race
    # creation because the corresponding user and identity rows remain locked.
    _operator(actor)
    assignment_administrator(actor)
    if not _subjects(recipient).exists() or UserDeletion.objects.filter(user=recipient).exists():
        raise get_user_model().DoesNotExist
    created = row is None
    if created:
        row = FileAssignment.objects.create(version=version, user=recipient,
            assigned_by=subject, clearance=clearance, expires_at=expires_at)
    else:
        row.active, row.assigned_by = True, subject
        row.clearance, row.expires_at = clearance, expires_at
        row.revision += 1
        row.save(update_fields=['active', 'assigned_by', 'clearance', 'expires_at', 'revision'])
    _policy_changed(version.document_id)
    _audit(subject, 'assign_file', version=version, target_type='file_assignment',
           target_id=row.pk, revision=row.revision, reason=reason)
    return row, created


@transaction.atomic
def revoke_file_assignment(actor, assignment_id, *, expected_revision, reason):
    assignment_administrator(actor)
    _identifier(assignment_id)
    reason = _arguments(expected_revision, reason)
    if expected_revision >= 2**63:
        raise ValueError('Invalid assignment revision')
    candidate = FileAssignment.objects.filter(pk=assignment_id).values(
        'version_id', 'user_id').first()
    if candidate is None:
        raise FileAssignment.DoesNotExist
    subject, _ = _lock_subjects(actor, candidate['user_id'], require_active=False)
    version, _ = _lock_version(candidate['version_id'])
    row = FileAssignment.objects.select_for_update().filter(pk=assignment_id,
        version_id=version.pk, user_id=candidate['user_id']).first()
    if row is None:
        raise FileAssignment.DoesNotExist
    if not row.active or row.revision != expected_revision:
        raise Conflict('File assignment changed')
    row.active = False
    row.revision += 1
    row.save(update_fields=['active', 'revision'])
    _policy_changed(version.document_id)
    _audit(subject, 'revoke_file_assignment', version=version, target_type='file_assignment',
           target_id=row.pk, revision=row.revision, reason=reason)
    return row
