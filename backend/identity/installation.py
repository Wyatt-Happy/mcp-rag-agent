"""Atomic single-person installation and natural-expiry maintenance.

CLI controls admission; the separate web adapter requires a deployment permit.
No default credentials, role inference, or general provisioning.
"""
from datetime import timedelta

import pyotp
from cryptography.fernet import InvalidToken
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password
from django.contrib.auth.password_validation import (CommonPasswordValidator, MinimumLengthValidator,
    NumericPasswordValidator, UserAttributeSimilarityValidator, get_default_password_validators, validate_password)
from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.exceptions import InconsistentMigrationHistory
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from operations.recovery_gate import recovery_locked
from .administration import _bind_administrator
from .break_glass import break_glass_subject_accounts
from .mfa import _cipher
from .models import AdministratorBinding, IdentityChange, IdentityState, ManagedLocalIdentity, UserDeletion, VoluntaryMFA
from .voluntary_mfa import MFAError, consume_factor


class InstallationError(ValueError):
    """Fixed, secret-free deployment error code."""


def _revision(value, *, missing=False):
    return type(value) is int and (0 if missing else 1) <= value <= 2**63 - 3


def _schema_ready():
    executor = MigrationExecutor(connection)
    try:
        executor.loader.check_consistent_history(connection)
    except InconsistentMigrationHistory:
        raise InstallationError('installation_migration_history_invalid') from None
    if executor.migration_plan(executor.loader.graph.leaf_nodes()):
        raise InstallationError('installation_migrations_required')


def _parameters(expires_at, review_due_at, reason):
    now = timezone.now()
    if (not isinstance(reason, str) or not reason.strip() or len(reason) > 500
            or '\0' in reason
            or any(not isinstance(value, timezone.datetime) or not timezone.is_aware(value)
                   for value in (expires_at, review_due_at))
            or not now < review_due_at <= expires_at <= now + timedelta(days=90)):
        raise InstallationError('invalid_installation_parameters')
    if recovery_locked():
        raise InstallationError('recovery_in_progress')
    return reason.strip()


def _admit_initialization(mode, subject_id, expected_revision):
    if mode not in {'new', 'existing'} or not _revision(expected_revision, missing=True):
        raise InstallationError('invalid_installation_mode_or_revision')
    if AdministratorBinding.objects.select_for_update().exists():
        raise InstallationError('already_initialized')
    User = get_user_model()
    if mode == 'new':
        if subject_id is not None or expected_revision != 0:
            raise InstallationError('new_installation_requires_revision_zero')
        if User.objects.select_for_update().exists():
            raise InstallationError('existing_accounts_require_explicit_subject')
        return None, None
    if type(subject_id) is not int or not 0 < subject_id < 2**63:
        raise InstallationError('existing_installation_requires_explicit_subject')
    subject = User.objects.select_for_update().filter(pk=subject_id).first()
    if (subject is None or not subject.is_active or not subject.has_usable_password()
            or UserDeletion.objects.filter(user=subject).exists()
            or break_glass_subject_accounts(subject_id).exists()):
        raise InstallationError('installation_subject_unavailable')
    state = IdentityState.objects.select_for_update().filter(user=subject).first()
    if (state is None and expected_revision != 0
            or state is not None and (not _revision(state.revision) or state.revision != expected_revision)):
        raise InstallationError('identity_revision_changed')
    if (ManagedLocalIdentity.objects.select_for_update().filter(user=subject).exists()
            or IdentityChange.objects.filter(subject=subject, source__in=[
                'managed_mfa', 'deployment_bootstrap', 'installation_bootstrap']).exists()):
        raise InstallationError('existing_lifecycle_requires_controlled_governance')
    return subject, state


def preflight_installation(*, mode, subject_id, expected_revision, expires_at, review_due_at, reason):
    _schema_ready()
    _parameters(expires_at, review_due_at, reason)
    _cipher()
    with transaction.atomic():
        _admit_initialization(mode, subject_id, expected_revision)


@sensitive_variables()
def initialize_installation(*, mode, expected_revision, expires_at, review_due_at, reason,
                            subject_id=None, username=None, password=None, confirm_password=None):
    _schema_ready()
    reason = _parameters(expires_at, review_due_at, reason)
    try:
        # This material satisfies the legacy managed lifecycle only. It never
        # enrolls a voluntary factor or represents a verified phone/device.
        secret = pyotp.random_base32()
        encrypted = _cipher().encrypt(secret.encode('ascii'))
        with transaction.atomic():
            subject, state = _admit_initialization(mode, subject_id, expected_revision)
            if mode == 'new':
                if password != confirm_password:
                    raise InstallationError('invalid_initial_credentials')
                subject = new_local_user(username, password)
                subject.save()
            elif any(value is not None for value in (username, password, confirm_password)):
                raise InstallationError('existing_password_and_assets_are_preserved')
            _parameters(expires_at, review_due_at, reason)
            if state is None:
                state = IdentityState.objects.create(user=subject, revision=1)
            else:
                state.revision += 1
                state.save(update_fields=['revision'])
            managed = ManagedLocalIdentity.objects.create(
                user=subject, responsible=subject, encrypted_secret=encrypted,
                revision=1, active=True, expires_at=expires_at, review_due_at=review_due_at)
            IdentityChange.objects.create(actor=subject, subject=subject, revision=state.revision,
                                          active=True, source='installation_bootstrap', reason=reason)
            binding = _bind_administrator(subject, state, reason=reason)
            _parameters(expires_at, review_due_at, reason)
            return {'user_id': subject.pk, 'binding_id': binding.pk, 'binding_revision': binding.revision,
                    'identity_revision': state.revision, 'managed_revision': managed.revision,
                    'review_due_at': review_due_at.isoformat(), 'expires_at': expires_at.isoformat()}
    except IntegrityError:
        raise InstallationError('installation_conflicted') from None
    except OperationalError as error:
        code = getattr(error.__cause__, 'sqlite_errorcode', None)
        if type(code) is int and code & 255 in {5, 6}:
            raise InstallationError('installation_conflicted') from None
        raise


@sensitive_variables('password')
def new_local_user(username, password, *, display_name=''):
    """Validate a new human with the same Django policy on CLI and web paths."""
    if (not isinstance(username, str) or not username or '\0' in username
            or not isinstance(password, str) or not password or len(password) > 4096
            or not isinstance(display_name, str) or len(display_name) > 150 or '\0' in display_name):
        raise InstallationError('invalid_initial_credentials')
    User = get_user_model()
    subject = User(**{User.USERNAME_FIELD: User.normalize_username(username)},
                   first_name=display_name.strip(), is_staff=False, is_superuser=False, is_active=True)
    try:
        subject.full_clean(exclude=['password'])
        validators = get_default_password_validators() or [UserAttributeSimilarityValidator(),
            MinimumLengthValidator(), CommonPasswordValidator(), NumericPasswordValidator()]
        validate_password(password, user=subject, password_validators=validators)
        subject.set_password(password)
    except ValidationError:
        raise InstallationError('initial_credentials_rejected') from None
    return subject


def _maintenance_subject(subject_id, identity_revision, managed_revision, binding_revision):
    if (type(subject_id) is not int or not 0 < subject_id < 2**63
            or not all(_revision(value) for value in (identity_revision, managed_revision, binding_revision))):
        raise InstallationError('invalid_maintenance_revisions')
    subject = get_user_model().objects.select_for_update().filter(pk=subject_id).first()
    if (subject is None or not subject.is_active or UserDeletion.objects.filter(user=subject).exists()
            or break_glass_subject_accounts(subject_id).exists() or recovery_locked()):
        raise InstallationError('maintenance_subject_unavailable')
    state = IdentityState.objects.select_for_update().filter(user=subject).first()
    managed = ManagedLocalIdentity.objects.select_for_update().filter(user=subject).first()
    binding = AdministratorBinding.objects.select_for_update().filter(pk=1, user=subject).first()
    if state is None or managed is None or binding is None:
        raise InstallationError('maintenance_subject_unavailable')
    if (state.revision != identity_revision or managed.revision != managed_revision
            or binding.revision != binding_revision):
        raise InstallationError('maintenance_revision_changed')
    if (not managed.active or managed.responsible_id != subject.pk
            or managed.review_due_at > managed.expires_at):
        raise InstallationError('maintenance_subject_unavailable')
    if managed.review_due_at > timezone.now() and managed.expires_at > timezone.now():
        raise InstallationError('lifecycle_has_not_naturally_expired')
    return subject, state, managed, binding


def preflight_installation_maintenance(subject_id, *, identity_revision, managed_revision, binding_revision,
                                       expires_at, review_due_at, reason):
    _schema_ready()
    _parameters(expires_at, review_due_at, reason)
    _cipher()
    with transaction.atomic():
        subject, _, _, _ = _maintenance_subject(subject_id, identity_revision, managed_revision, binding_revision)
        return VoluntaryMFA.objects.filter(user=subject, enabled=True).exists()


@sensitive_variables()
def maintain_installation_identity(subject_id, *, password, factor=None, identity_revision, managed_revision,
                                   binding_revision, expires_at, review_due_at, reason):
    _schema_ready()
    reason = _parameters(expires_at, review_due_at, reason)
    try:
        with transaction.atomic():
            subject, state, managed, binding = _maintenance_subject(
                subject_id, identity_revision, managed_revision, binding_revision)
            if (not isinstance(password, str) or not password or len(password) > 4096
                    or not check_password(password, subject.password)):
                raise InstallationError('original_password_required')
            try:
                secret = _cipher().decrypt(bytes(managed.encrypted_secret)).decode('ascii')
                if not 32 <= len(secret) <= 128:
                    raise ValueError('Invalid lifecycle material')
                pyotp.TOTP(secret).at(0)
            except (PermissionError, InvalidToken, ValueError, TypeError, UnicodeError):
                raise InstallationError('lifecycle_material_unavailable_use_existing_recovery') from None
            if review_due_at <= managed.review_due_at or expires_at <= managed.expires_at:
                raise InstallationError('maintenance_must_extend_lifecycle')
            _parameters(expires_at, review_due_at, reason)
            material = VoluntaryMFA.objects.select_for_update().filter(user=subject).first()
            rejected = None
            if material is not None and material.enabled:
                rejected = consume_factor(subject, state, material, factor, action='installation_renewal')
            elif factor is not None:
                raise InstallationError('voluntary_factor_not_enabled')
            if rejected is None:
                managed.review_due_at = review_due_at
                managed.expires_at = expires_at
                managed.revision += 1
                managed.save(update_fields=['review_due_at', 'expires_at', 'revision', 'updated_at'])
                state.revision += 1
                state.save(update_fields=['revision'])
                binding.revision += 1
                binding.save(update_fields=['revision'])
                IdentityChange.objects.create(actor=subject, subject=subject, revision=state.revision,
                                              active=True, source='installation_renewal', reason=reason)
                _parameters(expires_at, review_due_at, reason)
                result = {'user_id': subject.pk, 'binding_id': binding.pk, 'binding_revision': binding.revision,
                          'identity_revision': state.revision, 'managed_revision': managed.revision,
                          'review_due_at': review_due_at.isoformat(), 'expires_at': expires_at.isoformat()}
        # As on the original MFA path, failed factor attempts retain only their
        # account counter/audit, with no lifecycle/password/binding mutation.
        if isinstance(rejected, MFAError):
            raise InstallationError(rejected.code)
        return result
    except IntegrityError:
        raise InstallationError('installation_maintenance_conflicted') from None
    except OperationalError as error:
        code = getattr(error.__cause__, 'sqlite_errorcode', None)
        if type(code) is int and code & 255 in {5, 6}:
            raise InstallationError('installation_maintenance_conflicted') from None
        raise
