"""Explicit proof retention rules; no deletion or approval authority."""
from datetime import datetime, timezone as datetime_timezone

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from identity.models import IdentityState, ManagedLocalIdentity
from knowledge_bases.models import KnowledgeBase, Project
from knowledge_bases.services import visible_projects, visible_to
from .governance import GovernanceConflict, RetentionBlocked
from .models import (
    Document, DocumentVersion, ProjectStandardAdoption, StandardGovernanceRevision,
    StandardProofRetention, StandardProofRetentionEvent,
)
from .standard_governance import _digest


def _proof_projects(version):
    if not StandardGovernanceRevision.objects.filter(version_id=version.pk).exists():
        return set()
    return {version.document.knowledge_base.project_id, *ProjectStandardAdoption.objects.filter(
        standard_revision__version_id=version.pk).values_list('project_id', flat=True)}


def _rule_snapshot(rule):
    return {'id': rule.pk, 'version_id': rule.version_id, 'project_id': rule.project_id,
            'revision': rule.revision, 'legal_hold': rule.legal_hold,
            'retention_until': rule.retention_until.astimezone(datetime_timezone.utc).isoformat()
                if rule.retention_until else None,
            'updated_by_id': rule.updated_by_id,
            'updated_at': rule.updated_at.astimezone(datetime_timezone.utc).isoformat()}


def _lock_rule_scope(actor, version_id, project_id):
    if not isinstance(actor, get_user_model()):
        raise PermissionDenied('Standard retention management is not permitted')
    candidate = DocumentVersion.objects.select_related('document__knowledge_base').filter(pk=version_id).first()
    if candidate is None:
        raise PermissionDenied('Standard retention management is not permitted')
    responsible_id = ManagedLocalIdentity.objects.filter(user_id=actor.pk).values_list('responsible_id', flat=True).first()
    users = {user.pk: user for user in get_user_model().objects.select_for_update(no_key=True).filter(
        pk__in={actor.pk, responsible_id} - {None}).order_by('pk')}
    if actor.pk not in users or not users[actor.pk].is_active:
        raise PermissionDenied('Standard retention management is not permitted')
    IdentityState.objects.select_for_update().filter(user_id=actor.pk).first()
    factor = ManagedLocalIdentity.objects.select_for_update().filter(user_id=actor.pk).first()
    if factor is not None and factor.responsible_id != responsible_id:
        raise GovernanceConflict('Standard retention identity scope changed')
    library_id = candidate.document.knowledge_base_id
    source_project_id = candidate.document.knowledge_base.project_id
    project_ids = {source_project_id, project_id}
    projects = list(Project.objects.select_for_update().filter(pk__in=project_ids).order_by('pk'))
    if len(projects) != len(project_ids):
        raise PermissionDenied('Standard retention management is not permitted')
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    document = Document.objects.select_for_update().get(pk=candidate.document_id)
    version = DocumentVersion.objects.select_for_update(of=('self',)).select_related(
        'document__knowledge_base').get(pk=version_id)
    if (version.document_id != document.pk or document.knowledge_base_id != library.pk
            or library.project_id != source_project_id):
        raise GovernanceConflict('Standard retention source scope changed')
    if project_id not in _proof_projects(version):
        raise PermissionDenied('Standard retention management is not permitted')
    allowed = (visible_to(actor, 'manage_acl').filter(pk=library.pk).exists()
               if project_id == source_project_id else
               visible_projects(actor, 'manage_acl').filter(pk=project_id).exists())
    if not allowed:
        raise PermissionDenied('Standard retention management is not permitted')
    return version


@transaction.atomic
def set_standard_proof_retention(actor, version_id, project_id, expected_revision, *,
                                 retention_until, legal_hold, reason):
    if (any(type(value) is not int or not 0 < value < 2**63 for value in (version_id, project_id))
            or type(expected_revision) is not int or not 0 <= expected_revision < 2**63 - 1
            or type(legal_hold) is not bool
            or retention_until is not None and (
                not isinstance(retention_until, datetime) or not timezone.is_aware(retention_until))
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500):
        raise ValueError('Invalid standard retention rule')
    version = _lock_rule_scope(actor, version_id, project_id)
    rule = StandardProofRetention.objects.select_for_update().filter(version=version, project_id=project_id).first()
    if expected_revision != (rule.revision if rule else 0):
        raise GovernanceConflict('Standard retention revision changed')
    previous = _rule_snapshot(rule) if rule else {}
    now = timezone.now()
    if rule is None:
        rule = StandardProofRetention.objects.create(
            version=version, project_id=project_id, retention_until=retention_until,
            legal_hold=legal_hold, revision=1, updated_by=actor, updated_at=now)
    else:
        rule.retention_until, rule.legal_hold = retention_until, legal_hold
        rule.revision += 1
        rule.updated_by, rule.updated_at = actor, now
        rule.save(update_fields=['retention_until', 'legal_hold', 'revision', 'updated_by', 'updated_at'])
    StandardProofRetentionEvent.objects.create(
        retention=rule, revision=rule.revision, actor=actor, reason=reason.strip(),
        previous=previous, current=_rule_snapshot(rule), created_at=now)
    return rule


@transaction.atomic
def current_standard_proof_retention(version_id):
    """Internal metadata gate; never substitutes for cleanup authorization."""
    if type(version_id) is not int or not 0 < version_id < 2**63:
        raise ValueError('Invalid document version')
    version = DocumentVersion.objects.select_for_update(of=('self',)).select_related(
        'document__knowledge_base').filter(pk=version_id).first()
    if version is None:
        raise RetentionBlocked('standard_proof_scope_unknown')
    project_ids = _proof_projects(version)
    if set(Project.objects.filter(pk__in=project_ids).values_list('pk', flat=True)) != project_ids:
        raise RetentionBlocked('standard_proof_scope_unknown')
    rules = list(StandardProofRetention.objects.select_for_update().filter(
        version=version, project_id__in=project_ids).order_by('project_id'))
    if {rule.project_id for rule in rules} != project_ids:
        raise RetentionBlocked('standard_proof_retention_unknown')
    for rule in rules:
        event = rule.events.only('id', 'retention_id', 'revision', 'actor_id', 'reason', 'current',
                                 'created_at').order_by('-revision').first()
        if (event is None or event.revision != rule.revision or event.actor_id != rule.updated_by_id
                or event.created_at != rule.updated_at or not event.reason.strip()
                or _digest(event.current) != _digest(_rule_snapshot(rule))):
            raise RetentionBlocked('standard_proof_retention_unknown')
        if rule.legal_hold:
            raise RetentionBlocked('standard_proof_legal_hold')
        if rule.retention_until is not None and rule.retention_until > timezone.now():
            raise RetentionBlocked('standard_proof_retention_period')
    return {'version_id': version.pk, 'project_ids': sorted(project_ids),
            'rules': [_rule_snapshot(rule) for rule in rules]}
