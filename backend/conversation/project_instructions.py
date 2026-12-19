"""Owner-only project instructions; no document permission is granted here."""
from django.db import transaction

from documents.models import WorkspaceEvent

from .project_workspaces import _locked_actor, _owned_project, _revision, _session
from .text_configuration import normalize_configuration_text, text_sha256


def _projection(project):
    text = normalize_configuration_text(project.instructions, 4000)
    if text != project.instructions:
        raise ValueError('Invalid saved project instructions')
    return {'project_id': project.pk, 'revision': project.revision, 'text': text}


@transaction.atomic
def get_project_instructions(actor, project_id):
    _locked_actor(actor)
    project = _owned_project(actor, project_id, lock=True)
    result = _projection(project)
    _session(actor)
    return result


@transaction.atomic
def update_project_instructions(actor, project_id, *, text, expected_revision):
    subject = _locked_actor(actor)
    project = _owned_project(actor, project_id, lock=True)
    _revision(project.revision, expected_revision)
    project.instructions = normalize_configuration_text(text, 4000)
    project.revision += 1
    project.save(update_fields=['instructions', 'revision', 'updated_at'])
    WorkspaceEvent.objects.create(actor=subject, action='conversation_project_instructions',
        target_type='conversation_project', target_id=project.pk,
        revision=project.revision, result='allowed',
        details={'sha256': text_sha256(project.instructions)})
    _session(actor)
    return _projection(project)
