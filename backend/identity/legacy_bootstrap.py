"""Host-controlled first initialization of one configured existing human.

This is deliberately not a provisioning permission or an HTTP identity path.
"""
from datetime import timedelta

import pyotp
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, OperationalError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from operations.recovery_gate import recovery_locked
from .administration import initialize_administrator
from .break_glass import break_glass_subject_accounts
from .mfa import _cipher, _current
from .models import AdministratorBinding, IdentityChange, IdentityState, ManagedLocalIdentity, UserDeletion


def _parameters(subject_id, responsible_id, expected_revision, expires_at, review_due_at, reason):
    configured_id = getattr(settings, 'MCP_RAG_ADMIN_BOOTSTRAP_USER_ID', None)
    if (type(subject_id) is not int or not 0 < subject_id < 2**63
            or type(configured_id) is not int or subject_id != configured_id):
        raise PermissionError('Legacy administrator initialization is not permitted')
    now = timezone.now()
    if (type(responsible_id) is not int or not 0 < responsible_id < 2**63 or responsible_id == subject_id
            or type(expected_revision) is not int or not 0 <= expected_revision <= 2**63 - 3
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500
            or any(not isinstance(moment, timezone.datetime) or not timezone.is_aware(moment)
                   for moment in (expires_at, review_due_at))
            or not now < review_due_at <= expires_at <= now + timedelta(days=90)):
        raise ValueError('Invalid legacy administrator initialization')
    return reason.strip()


def _locked_subject(subject_id, responsible_id, expected_revision):
    if recovery_locked():
        raise PermissionError('Recovery verification is not complete')
    # Capture the one existing responsible lifecycle dependency, then prove it
    # unchanged after all involved User locks have been taken in PK order.
    responsible_parent = ManagedLocalIdentity.objects.filter(user_id=responsible_id).values_list(
        'responsible_id', flat=True).first()
    user_ids = {subject_id, responsible_id}
    if responsible_parent is not None:
        user_ids.add(responsible_parent)
    users = {user.pk: user for user in get_user_model().objects.select_for_update().filter(
        pk__in=user_ids).order_by('pk')}
    subject, responsible = users.get(subject_id), users.get(responsible_id)
    if (subject is None or responsible is None or not subject.is_active or not responsible.is_active
            or UserDeletion.objects.filter(user_id__in=user_ids).exists()
            or break_glass_subject_accounts(subject_id).exists()
            or break_glass_subject_accounts(responsible_id).exists()):
        raise PermissionError('Legacy administrator identity is not available')
    states = {state.user_id: state for state in IdentityState.objects.select_for_update().filter(
        user_id__in={subject_id, responsible_id}).order_by('user_id')}
    state = states.get(subject_id)
    if (state is None and expected_revision != 0
            or state is not None and (type(state.revision) is not int or state.revision < 1
                                      or state.revision != expected_revision)):
        raise ValueError('Identity revision changed')
    responsible_state = states.get(responsible_id)
    if responsible_state is not None and responsible_state.revision < 1:
        raise PermissionError('Responsible identity is not available')
    identities = {identity.user_id: identity for identity in ManagedLocalIdentity.objects.select_for_update().filter(
        user_id__in={subject_id, responsible_id}).order_by('user_id')}
    if (subject_id in identities or IdentityChange.objects.filter(
            subject_id=subject_id, source__in=['managed_mfa', 'deployment_bootstrap']).exists()):
        raise PermissionError('Existing managed identity cannot be bootstrapped')
    responsible_identity = identities.get(responsible_id)
    if responsible_identity is not None:
        if responsible_identity.responsible_id != responsible_parent:
            raise ValueError('Responsible identity changed')
        parent = users.get(responsible_parent)
        if (parent is None or not parent.is_active
                or break_glass_subject_accounts(parent.pk).exists()):
            raise PermissionError('Responsible identity is not available')
        responsible_identity.user = responsible
        responsible_identity.responsible = parent
        if not _current(responsible_identity, timezone.now()):
            raise PermissionError('Responsible identity is not available')
    elif responsible_parent is not None:
        raise ValueError('Responsible identity changed')
    if AdministratorBinding.objects.select_for_update().exists():
        raise ValueError('Administrator is already initialized')
    if recovery_locked():
        raise PermissionError('Recovery verification is not complete')
    return subject, responsible, state


def preflight_legacy_administrator(subject_id, *, responsible_id, expected_revision,
                                   expires_at, review_due_at, reason):
    """Read-only admission before asking the operator for hidden material.

    The final operation repeats every check; this observation grants nothing.
    """
    _parameters(subject_id, responsible_id, expected_revision, expires_at, review_due_at, reason)
    _cipher()
    with transaction.atomic():
        _locked_subject(subject_id, responsible_id, expected_revision)


@sensitive_variables('secret', 'cipher', 'encrypted')
def bootstrap_legacy_administrator(subject_id, *, responsible_id, secret, expected_revision,
                                   expires_at, review_due_at, reason):
    reason = _parameters(subject_id, responsible_id, expected_revision, expires_at, review_due_at, reason)
    if not isinstance(secret, str) or not 32 <= len(secret) <= 128:
        raise ValueError('Invalid managed identity material')
    try:
        pyotp.TOTP(secret).at(0)
        cipher = _cipher()
        encrypted = cipher.encrypt(secret.encode('ascii'))
    except (TypeError, ValueError, UnicodeError):
        raise ValueError('Invalid managed identity material') from None
    try:
        with transaction.atomic():
            subject, responsible, state = _locked_subject(subject_id, responsible_id, expected_revision)
            # An operator may spend time entering the secret or waiting for locks.
            _parameters(subject_id, responsible_id, expected_revision, expires_at, review_due_at, reason)
            if recovery_locked():
                raise PermissionError('Recovery verification is not complete')
            if state is None:
                state = IdentityState.objects.create(user=subject, revision=1)
            else:
                state.revision += 1
                state.save(update_fields=['revision'])
            identity = ManagedLocalIdentity.objects.create(
                user=subject, responsible=responsible, encrypted_secret=encrypted,
                revision=1, active=True, expires_at=expires_at, review_due_at=review_due_at,
                last_used_step=-1, failed_attempts=0, locked_until=None)
            IdentityChange.objects.create(
                actor=subject, subject=subject, revision=state.revision,
                active=True, source='deployment_bootstrap', reason=reason)
            binding = initialize_administrator(subject, expected_revision=state.revision, reason=reason)
            return {'binding_id': binding.pk, 'identity_revision': binding.identity_revision,
                    'managed_revision': identity.revision}
    except IntegrityError:
        raise ValueError('Legacy administrator initialization conflicted') from None
    except OperationalError as error:
        code = getattr(error.__cause__, 'sqlite_errorcode', None)
        if type(code) is int and code & 255 in {5, 6}:
            raise ValueError('Legacy administrator initialization conflicted') from None
        raise
