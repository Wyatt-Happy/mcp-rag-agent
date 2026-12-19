"""Opt-in TOTP and one-use recovery factors on the existing identity/session boundary."""
import hashlib
import hmac
import secrets
from datetime import timedelta

import pyotp
from cryptography.fernet import InvalidToken
from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, get_user_model, login, logout
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from .mfa import _cipher, managed_session_allowed
from .models import (IdentityChange, IdentityState, ManagedLocalIdentity, UserDeletion,
                     VoluntaryMFA, VoluntaryMFAEvent)


CHALLENGE_KEY = 'voluntary_mfa_challenge'


class MFAError(Exception):
    def __init__(self, code, status=400, *, field=None):
        self.code = code
        self.status = status
        self.field = field
        super().__init__(code)


def _finish(result):
    # Failed factor consumption must commit its account counter before raising.
    if isinstance(result, MFAError):
        raise result
    return result


def voluntary_session_allowed(user_id, revision):
    factor = VoluntaryMFA.objects.filter(user_id=user_id).only('enabled', 'revision').first()
    return (factor is None or not factor.enabled
            or type(revision) is int and revision == factor.revision)


def _identity(actor, *, session=True, create_state=False):
    User = get_user_model()
    if not isinstance(actor, User) or type(actor.pk) is not int or actor.pk < 1:
        raise MFAError('identity_unavailable', 401)
    subject = User.objects.select_for_update().filter(pk=actor.pk).first()
    if subject is None or not subject.is_active or UserDeletion.objects.filter(user=subject).exists():
        raise MFAError('identity_unavailable', 401)
    state = IdentityState.objects.select_for_update().filter(user=subject).first()
    if state is None:
        if session or not create_state:
            raise MFAError('identity_unavailable', 401)
        state = IdentityState.objects.create(user=subject)
    if type(state.revision) is not int or state.revision < 1:
        raise MFAError('identity_unavailable', 401)
    managed = ManagedLocalIdentity.objects.select_for_update().filter(user=subject).first()
    managed_revision = managed.revision if managed is not None else None
    if session:
        captured = getattr(actor, '_identity_revision', None)
        if type(captured) is not int or captured < 1:
            raise MFAError('identity_unavailable', 401)
        if captured != state.revision or getattr(actor, '_mfa_revision', None) != managed_revision:
            raise MFAError('identity_changed', 409)
        if not voluntary_session_allowed(subject.pk, getattr(actor, '_voluntary_mfa_revision', None)):
            raise MFAError('identity_unavailable', 401)
    if not managed_session_allowed(subject.pk, managed_revision):
        raise MFAError('identity_unavailable', 401)
    return subject, state, managed_revision


def _material(subject):
    # All callers already hold the User lock, including creation from no row.
    factor, _ = VoluntaryMFA.objects.select_for_update().get_or_create(user=subject)
    return factor


def _event(subject, state, factor, action, success, reason, *, actor=None):
    VoluntaryMFAEvent.objects.create(
        user=subject, actor=actor or subject, action=action, successful=success,
        reason=reason, factor_revision=factor.revision, identity_revision=state.revision)


def _rate(factor, at):
    if factor.locked_until is not None:
        if factor.locked_until > at:
            return MFAError('factor_rate_limited', 429)
        factor.failed_attempts = 0
        factor.locked_until = None
    if factor.failed_attempts >= 5:
        return MFAError('factor_rate_limited', 429)
    return None


def _clear_challenge(factor):
    factor.challenge_digest = ''
    factor.challenge_expires_at = None


def _failed(subject, state, factor, action, at):
    factor.failed_attempts += 1
    if factor.failed_attempts >= 5:
        factor.locked_until = at + timedelta(minutes=5)
        _clear_challenge(factor)
    factor.save()
    _event(subject, state, factor, action, False, 'invalid_factor')
    return MFAError('factor_rate_limited', 429) if factor.failed_attempts >= 5 else MFAError('invalid_factor')


@sensitive_variables('secret', 'code', 'totp')
def _totp_step(encrypted, code, last_used_step, at):
    if not isinstance(code, str) or len(code) != 6 or not code.isascii() or not code.isdecimal():
        return None
    try:
        secret = _cipher().decrypt(bytes(encrypted)).decode('ascii')
        totp = pyotp.TOTP(secret, digits=6, interval=30)
        step = int(at.timestamp()) // 30
        return next((candidate for candidate in (step - 1, step, step + 1)
                     if candidate > last_used_step
                     and pyotp.utils.strings_equal(totp.at(candidate * 30), code)), None)
    except (PermissionError, InvalidToken, ValueError, TypeError, UnicodeError) as error:
        raise MFAError('factor_unavailable', 503) from error


@sensitive_variables('code')
def _recovery_hash(subject, revision, code):
    return salted_hmac('identity.voluntary_mfa.recovery',
                       f'{subject.pk}:{revision}:{code}', algorithm='sha256').hexdigest()


@sensitive_variables('codes')
def _new_recovery_codes(subject, factor):
    codes = [secrets.token_urlsafe(24) for _ in range(10)]
    factor.recovery_hashes = [_recovery_hash(subject, factor.revision, code) for code in codes]
    return codes


@sensitive_variables('code', 'digest')
def consume_factor(subject, state, factor, code, *, action, at=None):
    """Under the caller's User/factor locks; return errors to commit failed attempts."""
    at = at or timezone.now()
    limited = _rate(factor, at)
    if limited is not None:
        return limited
    if not factor.enabled:
        return MFAError('factor_not_enabled', 409)
    try:
        step = _totp_step(factor.encrypted_secret, code, factor.last_used_step, at)
    except MFAError as error:
        _event(subject, state, factor, action, False, error.code)
        return error
    if step is not None:
        factor.last_used_step = step
    else:
        hashes = factor.recovery_hashes
        if (not isinstance(hashes, list) or len(hashes) > 10
                or any(not isinstance(value, str) or len(value) != 64
                       or any(character not in '0123456789abcdef' for character in value) for value in hashes)
                or len(set(hashes)) != len(hashes)):
            return MFAError('factor_unavailable', 503)
        digest = _recovery_hash(subject, factor.revision, code) if isinstance(code, str) else ''
        matched = next((index for index, value in enumerate(hashes) if hmac.compare_digest(value, digest)), None)
        if matched is None:
            return _failed(subject, state, factor, action, at)
        factor.recovery_hashes = [value for index, value in enumerate(hashes) if index != matched]
    factor.failed_attempts = 0
    factor.locked_until = None
    factor.save()
    _event(subject, state, factor, action, True, 'factor_verified')
    return None


def _state_payload(factor, at, identity_revision):
    return {'enabled': factor.enabled, 'revision': factor.revision,
            'pending_expires_at': (factor.candidate_expires_at.isoformat()
                if factor.candidate_expires_at is not None and factor.candidate_expires_at > at
                and factor.candidate_identity_revision == identity_revision else None)}


@transaction.atomic
def mfa_state(actor):
    subject, state, _ = _identity(actor)
    return _state_payload(_material(subject), timezone.now(), state.revision)


@sensitive_variables('password', 'code')
def _authorize(subject, state, factor, password, code, action):
    if (not isinstance(password, str) or not password or len(password) > 4096
            or not subject.check_password(password)):
        return MFAError('invalid_current_password', field='current_password')
    if factor.enabled:
        return consume_factor(subject, state, factor, code, action=action)
    return None


@sensitive_variables('current_password', 'factor', 'secret')
def enroll_mfa(actor, *, current_password, factor=None):
    with transaction.atomic():
        subject, state, _ = _identity(actor)
        material = _material(subject)
        result = _authorize(subject, state, material, current_password, factor, 'enroll')
        if result is None:
            secret = pyotp.random_base32()
            try:
                encrypted = _cipher().encrypt(secret.encode('ascii'))
            except PermissionError as error:
                raise MFAError('factor_unavailable', 503) from error
            material.candidate_secret = encrypted
            material.candidate_revision = max(material.candidate_revision, material.revision) + 1
            material.candidate_identity_revision = state.revision
            material.candidate_expires_at = timezone.now() + timedelta(minutes=10)
            material.save()
            _event(subject, state, material, 'enroll', True, 'candidate_created')
            result = {'revision': material.candidate_revision, 'secret': secret,
                      'provisioning_uri': pyotp.TOTP(secret, digits=6, interval=30).provisioning_uri(
                          name=subject.get_username(), issuer_name='MCP RAG Agent'),
                      'expires_at': material.candidate_expires_at.isoformat()}
    return _finish(result)


def _advance(subject, state, material, action, reason, *, revision=None, actor=None):
    material.revision = revision if revision is not None else material.revision + 1
    material.candidate_revision = max(material.candidate_revision, material.revision)
    material.candidate_secret = b''
    material.candidate_identity_revision = 0
    material.candidate_expires_at = None
    material.failed_attempts = 0
    material.locked_until = None
    _clear_challenge(material)
    state.revision += 1
    state.save(update_fields=['revision'])
    IdentityChange.objects.create(actor=actor or subject, subject=subject, revision=state.revision,
                                  active=True, source='voluntary_mfa', reason=reason)
    _event(subject, state, material, action, True, reason, actor=actor)


def _login(request, subject, state, managed_revision, material, backend):
    if backend not in settings.AUTHENTICATION_BACKENDS:
        raise MFAError('identity_unavailable', 401)
    request._managed_identity_revision = managed_revision
    request._voluntary_mfa_verified = (subject.pk, material.revision, state.revision)
    login(request, subject, backend=backend)
    if (not request.user.is_authenticated
            or request.session.get('identity_revision') != state.revision
            or request.session.get('voluntary_mfa_revision') != material.revision):
        raise MFAError('identity_unavailable', 401)
    request.session.pop(CHALLENGE_KEY, None)
    request.session.cycle_key()
    subject._identity_revision = state.revision
    subject._mfa_revision = managed_revision
    subject._voluntary_mfa_revision = material.revision


@sensitive_variables('code', 'codes')
def confirm_mfa(request, *, revision, code):
    with transaction.atomic():
        subject, state, managed_revision = _identity(request.user)
        material = _material(subject)
        at = timezone.now()
        if (type(revision) is not int or revision < 1 or revision != material.candidate_revision
                or material.candidate_expires_at is None or material.candidate_expires_at <= at
                or material.candidate_identity_revision != state.revision
                or not material.candidate_secret):
            raise MFAError('candidate_changed', 409)
        result = _rate(material, at)
        if result is None:
            try:
                step = _totp_step(material.candidate_secret, code, -1, at)
            except MFAError as error:
                result = error
            else:
                if step is None:
                    result = _failed(subject, state, material, 'confirm', at)
                else:
                    material.encrypted_secret = material.candidate_secret
                    material.enabled = True
                    material.last_used_step = step
                    _advance(subject, state, material, 'confirm', 'User confirmed their own factor',
                             revision=material.candidate_revision + 1)
                    codes = _new_recovery_codes(subject, material)
                    material.save()
                    _login(request, subject, state, managed_revision, material,
                           request.session.get(BACKEND_SESSION_KEY))
                    result = {'enabled': True, 'revision': material.revision, 'recovery_codes': codes}
    return _finish(result)


@sensitive_variables('current_password', 'factor', 'codes')
def change_mfa(request, *, current_password, factor, disable=False):
    with transaction.atomic():
        subject, state, managed_revision = _identity(request.user)
        material = _material(subject)
        if not material.enabled:
            raise MFAError('factor_not_enabled', 409)
        result = _authorize(subject, state, material, current_password, factor,
                            'disable' if disable else 'recovery_codes')
        if result is None:
            _advance(subject, state, material, 'disable' if disable else 'recovery_codes',
                     'User disabled their own factor' if disable else 'User replaced their recovery codes')
            if disable:
                material.enabled = False
                material.encrypted_secret = b''
                material.last_used_step = -1
                material.recovery_hashes = []
                result = {'enabled': False, 'revision': material.revision}
            else:
                codes = _new_recovery_codes(subject, material)
                result = {'enabled': True, 'revision': material.revision, 'recovery_codes': codes}
            material.save()
            _login(request, subject, state, managed_revision, material,
                   request.session.get(BACKEND_SESSION_KEY))
    return _finish(result)


@sensitive_variables('password', 'nonce')
def password_login(request, user, password):
    """Return a challenge expiry or None for a completed password-only login."""
    with transaction.atomic():
        subject, state, managed_revision = _identity(user, session=False, create_state=True)
        if not subject.check_password(password):
            raise MFAError('invalid_credentials', 401)
        material = _material(subject)
        if material.enabled:
            result = _rate(material, timezone.now())
            if result is None:
                nonce = secrets.token_urlsafe(32)
                material.challenge_digest = hashlib.sha256(nonce.encode('ascii')).hexdigest()
                material.challenge_expires_at = timezone.now() + timedelta(minutes=5)
                material.save()
                _event(subject, state, material, 'challenge', True, 'password_verified')
                backend = getattr(user, 'backend', None)
                if backend not in settings.AUTHENTICATION_BACKENDS:
                    raise MFAError('identity_unavailable', 401)
                logout(request)
                request.session.cycle_key()
                request.session[CHALLENGE_KEY] = {
                    'user_id': subject.pk, 'identity_revision': state.revision,
                    'managed_revision': managed_revision, 'factor_revision': material.revision,
                    'nonce': nonce, 'backend': backend,
                }
                result = material.challenge_expires_at.isoformat()
        else:
            _login(request, subject, state, managed_revision, material, getattr(user, 'backend', None))
            result = None
    return _finish(result)


@sensitive_variables('factor', 'challenge', 'digest')
def complete_challenge(request, *, factor):
    challenge = request.session.get(CHALLENGE_KEY)
    if request.user.is_authenticated or not isinstance(challenge, dict) or set(challenge) != {
            'user_id', 'identity_revision', 'managed_revision', 'factor_revision', 'nonce', 'backend'}:
        raise MFAError('challenge_unavailable', 401)
    if (any(type(challenge[key]) is not int or challenge[key] < 1
            for key in ('user_id', 'identity_revision', 'factor_revision'))
            or not isinstance(challenge['nonce'], str) or len(challenge['nonce']) != 43
            or any(character not in 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_'
                   for character in challenge['nonce'])
            or not (challenge['managed_revision'] is None
                    or type(challenge['managed_revision']) is int and challenge['managed_revision'] > 0)
            or challenge['backend'] not in settings.AUTHENTICATION_BACKENDS):
        raise MFAError('challenge_unavailable', 401)
    with transaction.atomic():
        user = get_user_model().objects.filter(pk=challenge['user_id']).first()
        subject, state, managed_revision = _identity(user, session=False)
        material = _material(subject)
        at = timezone.now()
        digest = hashlib.sha256(challenge['nonce'].encode('ascii')).hexdigest()
        if (not material.enabled or state.revision != challenge['identity_revision']
                or material.revision != challenge['factor_revision']
                or managed_revision != challenge['managed_revision']
                or not hmac.compare_digest(material.challenge_digest, digest)
                or material.challenge_expires_at is None or material.challenge_expires_at <= at):
            result = MFAError('challenge_unavailable', 401)
        else:
            result = consume_factor(subject, state, material, factor, action='login', at=at)
            if result is None:
                _clear_challenge(material)
                material.save()
                _login(request, subject, state, managed_revision, material, challenge['backend'])
                result = subject
    return _finish(result)


@transaction.atomic
def recover_mfa(actor, subject_id, *, expected_revision, reason):
    """Controlled CLI only; never revives a lifecycle or changes business permissions."""
    User = get_user_model()
    if (not isinstance(actor, User) or type(subject_id) is not int or subject_id < 1
            or type(expected_revision) is not int or expected_revision < 1
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500):
        raise MFAError('recovery_not_permitted', 403)
    users = {user.pk: user for user in User.objects.select_for_update().filter(
        pk__in={actor.pk, subject_id}).order_by('pk')}
    operator = users.get(actor.pk)
    subject = users.get(subject_id)
    if (operator is None or not operator.is_active
            or not operator.has_perm('identity.manage_managedlocalidentity')
            or not IdentityState.objects.filter(user=operator, revision__gte=1).exists()
            or UserDeletion.objects.filter(user=operator).exists()):
        raise MFAError('recovery_not_permitted', 403)
    operator_managed = ManagedLocalIdentity.objects.filter(user=operator).first()
    if not managed_session_allowed(operator.pk, operator_managed.revision if operator_managed else None):
        raise MFAError('recovery_not_permitted', 403)
    subject, state, _ = _identity(subject, session=False)
    if state.revision != expected_revision:
        raise MFAError('identity_changed', 409)
    material = _material(subject)
    _advance(subject, state, material, 'controlled_recovery', reason.strip(), actor=operator)
    material.enabled = False
    material.encrypted_secret = b''
    material.recovery_hashes = []
    material.last_used_step = -1
    material.save()
    return state.revision
