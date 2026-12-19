"""本人密码变更及其身份修订。"""

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import (CommonPasswordValidator, MinimumLengthValidator,
    NumericPasswordValidator, UserAttributeSimilarityValidator, get_default_password_validators, validate_password)
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from .mfa import managed_session_allowed
from .models import IdentityChange, IdentityState, ManagedLocalIdentity, VoluntaryMFA
from .voluntary_mfa import MFAError, consume_factor


class PasswordChangeError(Exception):
    pass


class PasswordChangeInvalid(PasswordChangeError):
    def __init__(self, field, messages):
        self.field = field
        self.messages = messages
        super().__init__(field)


class PasswordIdentityUnavailable(PasswordChangeError):
    pass


class PasswordIdentityConflict(PasswordChangeError):
    pass


@sensitive_variables('current_password', 'new_password', 'confirm_password', 'factor')
def change_own_password(actor, *, current_password, new_password, confirm_password, factor=None):
    result = _change_own_password(actor, current_password=current_password, new_password=new_password,
                                  confirm_password=confirm_password, factor=factor)
    # Preserve the account-level failed-factor counter while all other errors
    # still roll back the original password/identity transaction.
    if isinstance(result, MFAError):
        raise result


@sensitive_variables('current_password', 'new_password', 'confirm_password', 'factor')
@transaction.atomic
def _change_own_password(actor, *, current_password, new_password, confirm_password, factor=None):
    """Atomically change the authenticated user's password and invalidate sessions."""
    User = get_user_model()
    if (not isinstance(actor, User) or type(actor.pk) is not int or actor.pk < 1
            or any(not isinstance(value, str) or not value
                   for value in (current_password, new_password, confirm_password))):
        raise PasswordChangeInvalid('current_password', ['Invalid password change'])
    if confirm_password != new_password:
        raise PasswordChangeInvalid('confirm_password', ['Passwords do not match'])

    captured_identity_revision = getattr(actor, '_identity_revision', None)
    captured_managed_revision = getattr(actor, '_mfa_revision', None)
    if (type(captured_identity_revision) is not int or captured_identity_revision < 1
            or type(captured_managed_revision) is not int or captured_managed_revision < 1):
        raise PasswordIdentityUnavailable

    subject = User.objects.select_for_update().filter(pk=actor.pk).first()
    if subject is None or not subject.is_active:
        raise PasswordIdentityUnavailable

    state = IdentityState.objects.select_for_update().filter(user=subject).first()
    if state is None:
        raise PasswordIdentityUnavailable
    if state.revision != captured_identity_revision:
        raise PasswordIdentityConflict

    identity = ManagedLocalIdentity.objects.select_for_update().filter(user=subject).first()
    if identity is None:
        raise PasswordIdentityUnavailable
    if identity.revision != captured_managed_revision:
        raise PasswordIdentityConflict
    if not managed_session_allowed(subject.pk, captured_managed_revision, at=timezone.now()):
        raise PasswordIdentityUnavailable

    if not subject.check_password(current_password):
        raise PasswordChangeInvalid('current_password', ['Current password is incorrect'])
    if subject.check_password(new_password):
        raise PasswordChangeInvalid('new_password', ['New password must differ from the current password'])
    try:
        validators = get_default_password_validators()
        if state.must_change_password and not validators:
            validators = [UserAttributeSimilarityValidator(), MinimumLengthValidator(),
                          CommonPasswordValidator(), NumericPasswordValidator()]
        validate_password(new_password, user=subject, password_validators=validators)
    except ValidationError as error:
        raise PasswordChangeInvalid('new_password', error.messages) from error

    material = VoluntaryMFA.objects.select_for_update().filter(user=subject).first()
    if material is not None and material.enabled:
        rejected = consume_factor(subject, state, material, factor, action='password_change')
        if rejected is not None:
            return rejected
    elif factor is not None:
        raise PasswordChangeInvalid('factor', ['Second factor is not enabled'])

    subject.set_password(new_password)
    subject.save(update_fields=['password'])
    state.revision += 1
    state.must_change_password = False
    state.save(update_fields=['revision', 'must_change_password'])
    IdentityChange.objects.create(
        actor=subject,
        subject=subject,
        revision=state.revision,
        active=True,
        source='self_password_change',
        reason='User changed their own password',
    )
