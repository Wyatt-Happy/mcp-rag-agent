"""Create one ordinary human under the existing administrator and lifecycle."""
from datetime import timedelta

import pyotp
from django.contrib.auth import get_user_model
from django.db import IntegrityError, OperationalError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from conversation.asset_access import current_session_matches
from knowledge_bases.services import Conflict
from operations.recovery_gate import recovery_locked
from .administration import current_administrator
from .installation import InstallationError, new_local_user
from .mfa import _cipher, _store_local_identity
from .models import IdentityState, ManagedLocalIdentity


def _require_creator(actor):
    if (recovery_locked() or not current_session_matches(actor)
            or current_administrator(actor) is None):
        raise PermissionError('Current administrator required')


@sensitive_variables()
def create_local_user(actor, *, username, display_name, initial_password):
    _require_creator(actor)
    User = get_user_model()
    if (not isinstance(username, str) or len(username) > 150 or not isinstance(display_name, str)
            or not display_name.strip() or len(display_name) > 150):
        raise ValueError('Invalid new user')
    canonical = User.normalize_username(username)
    if User.objects.filter(**{User.USERNAME_FIELD: canonical}).exists():
        raise Conflict('Username already exists')
    try:
        subject = new_local_user(username, initial_password, display_name=display_name)
    except InstallationError:
        raise ValueError('New credentials rejected') from None
    try:
        with transaction.atomic():
            operator = User.objects.select_for_update().filter(pk=actor.pk).first()
            _require_creator(actor)
            if operator is None:
                raise PermissionError('Current administrator required')
            IdentityState.objects.select_for_update().get(user=operator)
            responsible = ManagedLocalIdentity.objects.select_for_update().filter(user=operator).first()
            now = timezone.now()
            expires_at = min(now + timedelta(days=90), responsible.expires_at) if responsible else now + timedelta(days=90)
            review_due_at = min(expires_at, responsible.review_due_at) if responsible else expires_at
            if review_due_at <= now or expires_at <= now:
                raise PermissionError('Responsible lifecycle unavailable')
            subject.save()
            state = IdentityState.objects.create(user=subject, must_change_password=True)
            # Legacy lifecycle material is not voluntary MFA enrollment.
            encrypted = _cipher().encrypt(pyotp.random_base32().encode('ascii'))
            _store_local_identity(operator, subject, operator, identity=None, state=state, encrypted=encrypted,
                expires_at=expires_at, review_due_at=review_due_at, reason='Administrator created an ordinary user')
            from knowledge_bases.installation_scope import prepare_new_user_intake
            prepare_new_user_intake(actor, subject)
            _require_creator(actor)
            return {'id': subject.pk, 'username': subject.get_username(), 'display_name': subject.get_full_name().strip(),
                    'role': 'user', 'must_change_password': True}
    except IntegrityError:
        raise Conflict('User creation conflicted') from None
    except OperationalError as error:
        code = getattr(error.__cause__, 'sqlite_errorcode', None)
        if type(code) is int and code & 255 in {5, 6}:
            raise Conflict('User creation conflicted') from None
        raise
