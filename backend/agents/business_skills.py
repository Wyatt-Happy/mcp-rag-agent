"""Versioned business text templates, separate from executable agent tools."""
from django.db import transaction
from django.db.models import F, Max

from conversation.project_workspaces import _locked_actor
from conversation.text_configuration import normalize_configuration_text, text_sha256
from documents.models import WorkspaceEvent
from documents.workspace_directory import _admit
from identity.administration_views import require_workspace_administrator

from .models import BusinessSkill, BusinessSkillVersion


_UNSET = object()


class BusinessSkillConflict(ValueError):
    """A draft revision or published state changed; callers must refresh."""


class BusinessSkillNotFound(LookupError):
    """Only admitted administrators can observe whether a target exists."""


def _positive(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError('Invalid business template identifier or revision')
    return value


def _name(value):
    name = normalize_configuration_text(value, 100).strip()
    if not name:
        raise ValueError('Business template name required')
    return name


def _draft(name, task_kind, text):
    if type(task_kind) is not str or task_kind not in {'qa', 'compare'}:
        raise ValueError('Unknown business template task type')
    text = normalize_configuration_text(text, 8000)
    if not text:
        raise ValueError('Business template text required')
    return _name(name), task_kind, text


def _detail(skill):
    return {'id': skill.pk, 'name': skill.name, 'task_kind': skill.task_kind,
            'revision': skill.revision, 'enabled': skill.enabled,
            'draft_text': skill.draft_text, 'published_version': skill.published_version}


def _administrator(actor):
    require_workspace_administrator(actor)
    subject = _locked_actor(actor)
    require_workspace_administrator(actor)
    return subject


def _skill(skill_id, expected_revision=_UNSET):
    skill = BusinessSkill.objects.select_for_update().filter(pk=_positive(skill_id)).first()
    if skill is None:
        raise BusinessSkillNotFound('Business template not found')
    if expected_revision is not _UNSET and skill.revision != _positive(expected_revision):
        raise BusinessSkillConflict('Business template revision changed')
    return skill


def _advance(skill):
    if skill.revision >= 2**63 - 1:
        raise BusinessSkillConflict('Business template revision exhausted')
    skill.revision += 1


def _audit(actor, skill, action, *, version=None, sha256=None):
    details = {}
    if version is not None:
        details['version'] = version
    if sha256 is not None:
        details['sha256'] = sha256
    WorkspaceEvent.objects.create(actor=actor, action=action,
        target_type='business_skill', target_id=skill.pk, revision=skill.revision,
        result='allowed', details=details)


def _publication(skill):
    if skill.published_version is None:
        raise BusinessSkillConflict('Business template has no publication')
    publication = BusinessSkillVersion.objects.filter(
        skill=skill, version=_positive(skill.published_version)).first()
    if publication is None:
        raise BusinessSkillConflict('Business template publication unavailable')
    return _validate_publication(publication)


def _validate_publication(publication):
    name, task_kind, text = _draft(publication.name, publication.task_kind, publication.text)
    if ((name, task_kind, text) != (publication.name, publication.task_kind, publication.text)
            or publication.sha256 != text_sha256(text)):
        raise BusinessSkillConflict('Business template publication unavailable')
    return publication


def _ordinary_page(q, limit, offset):
    query = BusinessSkillVersion.objects.filter(
        skill__enabled=True, version=F('skill__published_version'))
    if q:
        query = query.filter(name__icontains=q)
    rows = list(query.order_by('skill_id')[offset:offset + limit + 1])
    results = []
    for version in rows[:limit]:
        # Corrupt published data must not be represented as usable selection.
        _validate_publication(version)
        results.append({'id': version.skill_id, 'name': version.name,
                        'task_kind': version.task_kind, 'version': version.version})
    return {'results': results, 'limit': limit, 'offset': offset, 'has_next': len(rows) > limit}


def _management_page(q, limit, offset):
    query = BusinessSkill.objects.all()
    if q:
        query = query.filter(name__icontains=q)
    rows = list(query.order_by('pk').values('id', 'name', 'task_kind', 'revision',
        'enabled', 'published_version')[offset:offset + limit + 1])
    return {'results': rows[:limit], 'limit': limit, 'offset': offset, 'has_next': len(rows) > limit}


def list_business_skills(actor, *, q, limit, offset, management=False):
    admit = require_workspace_administrator if management else _admit
    admit(actor)
    page = _management_page if management else _ordinary_page
    result = page(q, limit, offset)
    admit(actor)
    # Publication can change while a read materializes. Never return a stale
    # enabled/template projection as though it were current admission truth.
    if page(q, limit, offset) != result:
        raise BusinessSkillConflict('Business template directory changed')
    admit(actor)
    return result


@transaction.atomic
def get_business_skill(actor, skill_id):
    _administrator(actor)
    result = _detail(_skill(skill_id))
    require_workspace_administrator(actor)
    return result


@transaction.atomic
def create_business_skill(actor, *, name, task_kind, text):
    subject = _administrator(actor)
    name, task_kind, text = _draft(name, task_kind, text)
    skill = BusinessSkill.objects.create(name=name, task_kind=task_kind,
        draft_text=text, created_by=subject)
    _audit(subject, skill, 'business_skill_create', sha256=text_sha256(text))
    require_workspace_administrator(actor)
    return _detail(skill)


@transaction.atomic
def update_business_skill(actor, skill_id, *, name, task_kind, text, expected_revision):
    subject = _administrator(actor)
    skill = _skill(skill_id, expected_revision)
    skill.name, skill.task_kind, skill.draft_text = _draft(name, task_kind, text)
    _advance(skill)
    skill.save(update_fields=['name', 'task_kind', 'draft_text', 'revision', 'updated_at'])
    _audit(subject, skill, 'business_skill_draft', sha256=text_sha256(skill.draft_text))
    require_workspace_administrator(actor)
    return _detail(skill)


@transaction.atomic
def publish_business_skill(actor, skill_id, *, expected_revision):
    subject = _administrator(actor)
    skill = _skill(skill_id, expected_revision)
    name, task_kind, text = _draft(skill.name, skill.task_kind, skill.draft_text)
    last = skill.versions.aggregate(last=Max('version'))['last'] or 0
    if last >= 2**63 - 1:
        raise BusinessSkillConflict('Business template version exhausted')
    _advance(skill)
    publication = BusinessSkillVersion.objects.create(skill=skill, version=last + 1,
        name=name, task_kind=task_kind, text=text, sha256=text_sha256(text), published_by=subject)
    skill.published_version, skill.enabled = publication.version, True
    skill.save(update_fields=['published_version', 'enabled', 'revision', 'updated_at'])
    _audit(subject, skill, 'business_skill_publish', version=publication.version, sha256=publication.sha256)
    require_workspace_administrator(actor)
    return _detail(skill)


@transaction.atomic
def set_business_skill_availability(actor, skill_id, *, enabled, expected_revision):
    subject = _administrator(actor)
    if type(enabled) is not bool:
        raise ValueError('Boolean business template state required')
    skill = _skill(skill_id, expected_revision)
    if enabled:
        _publication(skill)
    if skill.enabled != enabled:
        skill.enabled = enabled
        _advance(skill)
        skill.save(update_fields=['enabled', 'revision', 'updated_at'])
        _audit(subject, skill, 'business_skill_enable' if enabled else 'business_skill_disable',
               version=skill.published_version)
    require_workspace_administrator(actor)
    return _detail(skill)
