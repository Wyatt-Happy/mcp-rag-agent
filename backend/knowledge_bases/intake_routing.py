"""Admin-owned receiving destinations; configuration never grants content access."""
from django.core.exceptions import PermissionDenied
from django.db import transaction

from documents import workspace
from identity.administration import current_administrator
from .models import KnowledgeBase
from .services import Conflict, _bump_project_policy, _lock_project_scope, _positive_int


def _require_admin(actor):
    if (not workspace._available()
            or KnowledgeBase.objects.filter(recovery_authorization_pending=True).exists()):
        raise NotImplementedError('Intake routing unavailable')
    subject = workspace._operator(actor)
    if current_administrator(actor) is None:
        raise PermissionError('Intake routing management denied')
    return subject


def _project_scope(project_id):
    if not _positive_int(project_id):
        raise ValueError('Invalid intake routing')
    try:
        return _lock_project_scope(project_id)
    except PermissionDenied:
        raise LookupError('Intake routing project not found') from None


def _valid_destination(project, library):
    return (library is not None and library.project_id == project.pk
            and type(project.security_level) is int and 0 <= project.security_level <= 3
            and type(library.security_level) is int and project.security_level <= library.security_level <= 3
            and not library.recovery_authorization_pending and not library.recovery_content_pending)


def _projection(project):
    return {'project_id': project.pk, 'knowledge_base_id': project.default_intake_knowledge_base_id,
            'revision': project.policy_version}


@transaction.atomic
def get_intake_routing(actor, project_id):
    _require_admin(actor)
    project, libraries = _project_scope(project_id)
    if project.default_intake_knowledge_base_id is not None:
        target = next((row for row in libraries if row.pk == project.default_intake_knowledge_base_id), None)
        if not _valid_destination(project, target):
            raise Conflict('Intake routing changed')
    result = _projection(project)
    _require_admin(actor)
    return result


@transaction.atomic
def set_intake_routing(actor, project_id, *, knowledge_base_id, expected_revision, reason):
    subject = _require_admin(actor)
    if (knowledge_base_id is not None and not _positive_int(knowledge_base_id)
            or not _positive_int(expected_revision) or type(reason) is not str
            or not 0 < len(reason.strip()) <= 500):
        raise ValueError('Invalid intake routing')
    project, libraries = _project_scope(project_id)
    if project.policy_version != expected_revision:
        raise Conflict('Intake routing changed')
    target = next((row for row in libraries if row.pk == knowledge_base_id), None)
    if knowledge_base_id is not None and not _valid_destination(project, target):
        raise ValueError('Invalid intake routing')
    if project.default_intake_knowledge_base_id != knowledge_base_id:
        before = project.default_intake_knowledge_base_id
        project.default_intake_knowledge_base_id = knowledge_base_id
        project.save(update_fields=['default_intake_knowledge_base'])
        _bump_project_policy(project, libraries, actor, subject.pk, 'intake_routing', {
            'before_knowledge_base_id': before, 'after_knowledge_base_id': knowledge_base_id,
            'reason': reason.strip()})
    _require_admin(actor)
    return _projection(project)
