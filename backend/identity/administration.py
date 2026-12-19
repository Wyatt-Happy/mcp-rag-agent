"""One persistent human administrator, separate from framework permissions."""

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, OperationalError, transaction

from .mfa import guard_managed_identity
from .models import AdministratorBinding, IdentityChange, IdentityState


def _bind_administrator(subject, state, *, reason):
    """Shared lock-held core; admission belongs to the controlled callers."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError('Administrator binding requires an identity transaction')
    if AdministratorBinding.objects.exists():
        raise ValueError('Administrator is already initialized')
    binding = AdministratorBinding.objects.create(
        pk=1, user=subject, revision=1,
        identity_revision=state.revision + 1, reason=reason.strip())
    state.revision += 1
    state.save(update_fields=['revision'])
    IdentityChange.objects.create(
        actor=subject, subject=subject, revision=state.revision,
        active=True, source='admin_initialization', reason=reason.strip())
    return binding


def initialize_administrator(user, *, expected_revision, reason):
    """Bind the explicitly configured existing human once, with atomic audit."""
    configured_id = getattr(settings, 'MCP_RAG_ADMIN_BOOTSTRAP_USER_ID', None)
    if (not isinstance(user, get_user_model()) or type(user.pk) is not int
            or user.pk < 1 or type(configured_id) is not int
            or configured_id != user.pk):
        raise PermissionError('Administrator initialization is not permitted')
    if (type(expected_revision) is not int or expected_revision < 1
            or not isinstance(reason, str) or not reason.strip()
            or len(reason) > 500):
        raise ValueError('Invalid administrator initialization')
    try:
        with transaction.atomic():
            subject = guard_managed_identity(
                get_user_model().objects.select_for_update().filter(
                    pk=user.pk, is_active=True), user).first()
            if subject is None:
                raise PermissionError('Administrator identity is not available')
            state = IdentityState.objects.select_for_update().filter(user=subject).first()
            if state is None:
                raise PermissionError('Administrator identity is not available')
            if (state.revision != expected_revision
                    or hasattr(user, '_identity_revision')
                    and (type(user._identity_revision) is not int
                         or user._identity_revision != state.revision)):
                raise ValueError('Identity revision changed')
            return _bind_administrator(subject, state, reason=reason)
    except IntegrityError as error:
        raise ValueError('Administrator initialization conflicted') from error
    except OperationalError as error:
        code = getattr(error.__cause__, 'sqlite_errorcode', None)
        if type(code) is int and code & 255 in {5, 6}:
            raise ValueError('Administrator initialization conflicted') from error
        raise


def current_administrator(actor):
    """Read current binding, human lifecycle and session revision on each call."""
    if (not isinstance(actor, get_user_model()) or type(actor.pk) is not int
            or actor.pk < 1):
        return None
    subjects = get_user_model().objects.filter(
        pk=actor.pk, is_active=True, administrator_binding__pk=1,
        identitystate__revision__gte=1)
    if hasattr(actor, '_identity_revision'):
        if type(actor._identity_revision) is not int or actor._identity_revision < 1:
            return None
        subjects = subjects.filter(identitystate__revision=actor._identity_revision)
    return guard_managed_identity(subjects, actor).first()
