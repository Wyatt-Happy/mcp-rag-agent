"""受管身份有效性与历史TOTP；密码登录不验证第二因素。"""
from datetime import timedelta

import pyotp
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists
from django.db.models.functions import Now
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from .models import IdentityChange, IdentityState, ManagedLocalIdentity, MFAAuthenticationEvent


def _cipher():
    key = settings.MCP_RAG_MFA_ENCRYPTION_KEY
    if not isinstance(key, str) or not key:
        raise PermissionError('Managed authentication unavailable')
    try:
        return Fernet(key.encode('ascii'))
    except (ValueError, UnicodeError) as error:
        raise PermissionError('Managed authentication unavailable') from error


def _current(identity, at):
    return (identity.active and identity.user.is_active and identity.responsible.is_active
            and identity.expires_at > at and identity.review_due_at > at)


@sensitive_variables('secret', 'cipher', 'encrypted')
@transaction.atomic
def provision_local_identity(actor, subject_id, *, responsible_id, secret,
                             expires_at, review_due_at, expected_revision, reason):
    if not isinstance(actor, get_user_model()):
        raise PermissionError('Human identity administrator required')
    if (type(subject_id) is not int or subject_id < 1
            or type(responsible_id) is not int or responsible_id < 1
            or type(expected_revision) is not int or expected_revision < 1
            or not isinstance(secret, str) or not 32 <= len(secret) <= 128
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500
            or any(not isinstance(moment, timezone.datetime) or not timezone.is_aware(moment)
                   for moment in (expires_at, review_due_at))
            or not timezone.now() < review_due_at <= expires_at <= timezone.now() + timedelta(days=90)):
        raise ValueError('Invalid managed local identity')
    users = {user.pk: user for user in get_user_model().objects.select_for_update().filter(
        pk__in={subject_id, responsible_id, getattr(actor, 'pk', None)}).order_by('pk')}
    operator = users.get(getattr(actor, 'pk', None))
    subject = users.get(subject_id)
    responsible = users.get(responsible_id)
    if (operator is None or not operator.is_active
            or not operator.has_perm('identity.manage_managedlocalidentity')
            or operator.pk == subject_id or responsible_id == subject_id
            or subject is None or not subject.is_active or responsible is None or not responsible.is_active):
        raise PermissionError('Managed identity provisioning is not permitted')
    if hasattr(actor, '_identity_revision') and not IdentityState.objects.filter(
            user=operator, revision=actor._identity_revision).exists():
        raise PermissionError('Managed identity provisioning is not permitted')
    # The library validates Base32 material without ever persisting its output.
    try:
        pyotp.TOTP(secret).at(0)
        cipher = _cipher()
        encrypted = cipher.encrypt(secret.encode('ascii'))
    except (ValueError, TypeError, UnicodeError) as error:
        raise ValueError('Invalid second factor material') from error
    state, _ = IdentityState.objects.select_for_update().get_or_create(user=subject)
    if state.revision != expected_revision:
        raise ValueError('Identity revision changed')
    identity = ManagedLocalIdentity.objects.select_for_update().filter(user=subject).first()
    return _store_local_identity(operator, subject, responsible, identity=identity, state=state,
        encrypted=encrypted, expires_at=expires_at, review_due_at=review_due_at, reason=reason.strip())


def _store_local_identity(operator, subject, responsible, *, identity, state, encrypted,
                          expires_at, review_due_at, reason):
    """Lock-held lifecycle persistence shared by controlled provisioning callers."""
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError('Managed identity requires an identity transaction')
    if identity is None:
        identity = ManagedLocalIdentity(user=subject, responsible=responsible)
    else:
        identity.revision += 1
    identity.responsible = responsible
    identity.encrypted_secret = encrypted
    identity.active = True
    identity.expires_at = expires_at
    identity.review_due_at = review_due_at
    identity.last_used_step = -1
    identity.failed_attempts = 0
    identity.locked_until = None
    identity.save()
    state.revision += 1
    state.save(update_fields=['revision'])
    IdentityChange.objects.create(actor=operator, subject=subject, revision=state.revision,
                                  active=True, source='managed_mfa', reason=reason)
    return identity


@sensitive_variables('code', 'secret', 'totp')
@transaction.atomic
def authenticate_second_factor(user, code, *, at=None):
    at = at or timezone.now()
    subject = get_user_model().objects.select_for_update().get(pk=user.pk)
    identity = ManagedLocalIdentity.objects.select_for_update().select_related('responsible', 'user').filter(user=subject).first()
    if identity is None:
        return None if settings.LOCAL_MODE else False
    accepted = None
    reason = 'invalid_factor'
    from .break_glass import break_glass_identity_allowed
    if not _current(identity, at) or not break_glass_identity_allowed(subject.pk):
        reason = 'managed_identity_expired'
    elif identity.locked_until is not None and identity.locked_until > at:
        reason = 'factor_rate_limited'
    elif isinstance(code, str) and len(code) == 6 and code.isascii() and code.isdecimal():
        try:
            secret = _cipher().decrypt(bytes(identity.encrypted_secret)).decode('ascii')
            totp = pyotp.TOTP(secret)
            step = int(at.timestamp()) // totp.interval
            accepted = next((candidate for candidate in (step - 1, step, step + 1)
                             if candidate > identity.last_used_step
                             and pyotp.utils.strings_equal(totp.at(candidate * totp.interval), code)), None)
        except (PermissionError, InvalidToken, ValueError, UnicodeError):
            reason = 'factor_unavailable'
    successful = accepted is not None
    if successful:
        identity.last_used_step = accepted
        identity.failed_attempts = 0
        identity.locked_until = None
    elif reason != 'factor_rate_limited':
        identity.failed_attempts += 1
        if identity.failed_attempts >= 5:
            identity.failed_attempts = 0
            identity.locked_until = at + timedelta(minutes=5)
    identity.save(update_fields=['last_used_step', 'failed_attempts', 'locked_until', 'updated_at'])
    MFAAuthenticationEvent.objects.create(identity=identity, successful=successful,
                                          reason='factor_verified' if successful else reason)
    return (subject.pk, identity.revision) if successful else False


@transaction.atomic
def managed_login_revision(user):
    """Admit a password-authenticated subject without processing factor material."""
    subject = get_user_model().objects.select_for_update().filter(pk=user.pk).first()
    if subject is None or not subject.is_active:
        return False
    identity = ManagedLocalIdentity.objects.filter(user=subject).first()
    revision = identity.revision if identity is not None else None
    return revision if managed_session_allowed(subject.pk, revision) else False


def managed_session_allowed(user_id, revision, *, at=None):
    """Check the bound managed lifecycle revision, independently of TOTP."""
    at = at or timezone.now()
    from .break_glass import break_glass_identity_allowed
    if not break_glass_identity_allowed(user_id):
        return False
    identity = ManagedLocalIdentity.objects.select_related('user', 'responsible').filter(user_id=user_id).first()
    if identity is None:
        return bool(settings.LOCAL_MODE)
    return type(revision) is int and revision == identity.revision and _current(identity, at)


def guard_managed_identity(queryset, user, *, allow_break_glass=False):
    identity = ManagedLocalIdentity.objects.filter(user_id=getattr(user, 'pk', None))
    valid = identity.filter(active=True, user__is_active=True, responsible__is_active=True,
                            expires_at__gt=Now(), review_due_at__gt=Now())
    # HTTP subjects carry the captured managed lifecycle revision; background
    # jobs still require the managed identity to be current, plus their own
    # frozen IdentityState and independent machine identity checks.
    if hasattr(user, '_mfa_revision'):
        if type(user._mfa_revision) is not int:
            valid = valid.none()
        else:
            valid = valid.filter(revision=user._mfa_revision)
    queryset = queryset.filter((~Exists(identity) | Exists(valid)) if settings.LOCAL_MODE else Exists(valid))
    if not allow_break_glass:
        from .break_glass import break_glass_subject_accounts
        queryset = queryset.filter(~Exists(break_glass_subject_accounts(getattr(user, 'pk', None))))
    return queryset
