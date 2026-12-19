"""Creation qualification shares the existing identity revision and user lock."""
from django.contrib.auth import get_user_model
from django.db import IntegrityError, OperationalError, transaction

from documents.workspace import _subjects
from documents.workspace_directory import _admit
from knowledge_bases.services import Conflict
from .administration import current_administrator
from .models import IdentityChange, IdentityState, UserDeletion


def can_create_group(actor):
    if (not _subjects(actor).exists()
            or UserDeletion.objects.filter(user_id=getattr(actor, 'pk', None)).exists()):
        return False
    return (current_administrator(actor) is not None
            or IdentityState.objects.filter(user=actor, can_create_group=True).exists())


def group_creation_capability(actor):
    _admit(actor)
    state = IdentityState.objects.filter(user=actor).values('revision').first()
    if state is None:
        raise PermissionError('Creation identity unavailable')
    result = {'can_create_group': can_create_group(actor), 'revision': state['revision']}
    _admit(actor)
    if (not IdentityState.objects.filter(user=actor, revision=result['revision']).exists()
            or can_create_group(actor) != result['can_create_group']):
        raise PermissionError('Creation qualification changed during read')
    return result


def set_group_creation_capability(actor, subject_id, *, can_create_group, expected_revision, reason):
    if (type(subject_id) is not int or not 0 < subject_id < 2**63
            or type(can_create_group) is not bool or type(expected_revision) is not int
            or not 0 < expected_revision < 2**63 - 1
            or not isinstance(reason, str) or not 0 < len(reason.strip()) <= 500
            or '\x00' in reason):
        raise ValueError('Invalid group creation qualification')
    _admit(actor)
    if current_administrator(actor) is None or actor.pk == subject_id:
        raise PermissionError('Current administrator required')
    try:
        with transaction.atomic():
            users = {user.pk: user for user in get_user_model().objects.select_for_update().filter(
                pk__in={actor.pk, subject_id}).order_by('pk')}
            _admit(actor)
            operator = current_administrator(actor)
            subject = users.get(subject_id)
            if (operator is None or subject is None or not _subjects(subject).exists()
                    or UserDeletion.objects.filter(user=subject).exists()
                    or current_administrator(subject) is not None):
                raise PermissionError('Creation qualification target unavailable')
            state = IdentityState.objects.select_for_update().filter(user=subject).first()
            if state is None:
                raise PermissionError('Creation qualification target unavailable')
            if state.revision != expected_revision:
                raise Conflict('Identity revision changed')
            if state.can_create_group != can_create_group:
                state.can_create_group = can_create_group
                state.revision += 1
                state.save(update_fields=['can_create_group', 'revision'])
                IdentityChange.objects.create(actor=operator, subject=subject, revision=state.revision,
                    active=subject.is_active, source='group_creation_capability', reason=reason.strip())
            _admit(actor)
            if current_administrator(actor) is None or not _subjects(subject).exists():
                raise PermissionError('Creation qualification identity changed')
            return {'id': subject.pk, 'revision': state.revision,
                    'can_create_group': state.can_create_group}
    except IntegrityError as error:
        raise Conflict('Creation qualification conflicted') from error
    except OperationalError as error:
        code = getattr(error.__cause__, 'sqlite_errorcode', None)
        if type(code) is int and code & 255 in {5, 6}:
            raise Conflict('Creation qualification conflicted') from error
        raise
