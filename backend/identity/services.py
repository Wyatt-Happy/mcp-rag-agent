import hashlib
import json
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from .administration import current_administrator
from .models import (
    WORKSPACE_SERVICE_ACCOUNT_BINDINGS,
    IdentityChange,
    IdentityState,
    ServiceAccount,
    ServiceAccountAudit,
    UserDeletion,
)


SERVICE_ACCOUNT_MAX_LIFETIME = timedelta(days=90)


class ServiceAccountDenied(PermissionError):
    """机器身份不存在、过期、停用、代次过期或范围不足。"""


def _active_operator(actor):
    return current_administrator(actor)


def _validate_scopes(scopes):
    if not isinstance(scopes, (list, tuple)) or not scopes or len(scopes) > 32:
        raise ValueError('Invalid service account scopes')
    normalized = []
    for scope in scopes:
        if (not isinstance(scope, str) or not scope.strip() or len(scope) > 128
                or any(character.isspace() for character in scope)):
            raise ValueError('Invalid service account scopes')
        value = scope.strip()
        if value not in normalized:
            normalized.append(value)
    return normalized


def _validate_expiry(expires_at, *, now=None):
    now = now or timezone.now()
    if (not hasattr(expires_at, 'tzinfo') or not timezone.is_aware(expires_at)
            or expires_at <= now
            or expires_at > now + SERVICE_ACCOUNT_MAX_LIFETIME):
        raise ValueError('Invalid service account expiry')
    return expires_at


def _validate_reason(reason):
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
        raise ValueError('Invalid service account reason')
    return reason.strip()


def _audit_payload(*, account_id, actor_id, revision, action, details,
                   previous_digest, created_at):
    return {
        'account_id': account_id,
        'actor_id': actor_id,
        'revision': revision,
        'action': action,
        'details': details,
        'previous_digest': previous_digest,
        'created_at': created_at.isoformat(),
    }


def _audit_digest(**payload):
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _append_service_account_audit(account, actor, action, details):
    previous = account.audit_events.order_by('-revision', '-pk').first()
    previous_digest = previous.event_digest if previous else ''
    created_at = timezone.now()
    digest = _audit_digest(**_audit_payload(
        account_id=account.pk,
        actor_id=actor.pk,
        revision=account.revision,
        action=action,
        details=details,
        previous_digest=previous_digest,
        created_at=created_at,
    ))
    return ServiceAccountAudit.objects.create(
        account=account,
        actor=actor,
        revision=account.revision,
        action=action,
        details=details,
        previous_digest=previous_digest,
        event_digest=digest,
        created_at=created_at,
    )


def _service_account_details(account, reason):
    return {
        'reason': reason,
        'credential_revision': account.credential_revision,
        'scopes': list(account.scopes),
        'expires_at': account.expires_at.isoformat() if account.expires_at is not None else None,
    }


def _is_bound_workspace_service_account(account_id, scopes):
    return any(
        scopes == [scope] and getattr(settings, setting_name, None) == account_id
        for scope, setting_name in WORKSPACE_SERVICE_ACCOUNT_BINDINGS.items()
    )


@transaction.atomic
def issue_service_account(actor, *, name, scopes, expires_at, reason):
    """为可信调度进程建立限期、限域机器身份。"""
    operator = _active_operator(actor)
    now = timezone.now()
    if (operator is None or not isinstance(name, str) or not name.strip()
            or len(name.strip()) > 100):
        raise PermissionError('Service account management is not permitted')
    normalized_scopes = _validate_scopes(scopes)
    expires_at = _validate_expiry(expires_at, now=now)
    reason = _validate_reason(reason)
    account = ServiceAccount.objects.create(
        name=name.strip(), scopes=normalized_scopes, expires_at=expires_at,
        created_by=operator,
    )
    _append_service_account_audit(
        account, operator, ServiceAccountAudit.Action.CREATED,
        _service_account_details(account, reason),
    )
    return account


@transaction.atomic
def rotate_service_account(actor, account_id, expected_revision, *, expires_at=None,
                           scopes=None, reason):
    """轮换范围或凭证代次；旧代次随事务失效。"""
    operator = _active_operator(actor)
    if (operator is None or type(account_id) is not int or account_id < 1
            or type(expected_revision) is not int or expected_revision < 1):
        raise PermissionError('Service account management is not permitted')
    reason = _validate_reason(reason)
    account = ServiceAccount.objects.select_for_update().filter(pk=account_id).first()
    if account is None:
        raise ServiceAccountDenied('Service account is not available')
    if account.revision != expected_revision:
        raise ValueError('Service account revision changed')
    now = timezone.now()
    if not account.active:
        raise ServiceAccountDenied('Service account is not available')
    next_scopes = account.scopes if scopes is None else _validate_scopes(scopes)
    if expires_at is not None:
        next_expiry = _validate_expiry(expires_at, now=now)
    else:
        next_expiry = account.expires_at
        if next_expiry is None:
            if not _is_bound_workspace_service_account(account.pk, next_scopes):
                raise ValueError('Invalid service account expiry')
        elif next_expiry <= now:
            raise ValueError('Invalid service account expiry')
    account.credential_revision += 1
    account.revision += 1
    account.expires_at = next_expiry
    account.scopes = list(next_scopes)
    account.save(update_fields=[
        'credential_revision', 'revision', 'expires_at', 'scopes', 'updated_at',
    ])
    _append_service_account_audit(
        account, operator, ServiceAccountAudit.Action.ROTATED,
        _service_account_details(account, reason),
    )
    return account


@transaction.atomic
def set_workspace_service_account_expiry(actor, account_id, expected_revision, *, expires_at, reason):
    """调整已绑定的归属或解析账号期限，沿用其当前凭证。"""
    operator = _active_operator(actor)
    if (operator is None or type(account_id) is not int or account_id < 1
            or type(expected_revision) is not int or expected_revision < 1):
        raise PermissionError('Service account management is not permitted')
    reason = _validate_reason(reason)
    account = ServiceAccount.objects.select_for_update().filter(pk=account_id, active=True).first()
    if account is None or not _is_bound_workspace_service_account(account_id, account.scopes):
        raise ServiceAccountDenied('Workspace service account is not available')
    if account.revision != expected_revision:
        raise ValueError('Service account revision changed')
    if expires_at is not None:
        _validate_expiry(expires_at)
    if account.expires_at == expires_at:
        return account
    account.expires_at = expires_at
    account.revision += 1
    account.save(update_fields=['expires_at', 'revision', 'updated_at'])
    _append_service_account_audit(
        account, operator, ServiceAccountAudit.Action.EXPIRY_CHANGED,
        _service_account_details(account, reason),
    )
    return account


@transaction.atomic
def disable_service_account(actor, account_id, expected_revision, *, reason):
    """停用机器身份并追加不可变状态事件。"""
    operator = _active_operator(actor)
    if (operator is None or type(account_id) is not int or account_id < 1
            or type(expected_revision) is not int or expected_revision < 1):
        raise PermissionError('Service account management is not permitted')
    reason = _validate_reason(reason)
    account = ServiceAccount.objects.select_for_update().filter(pk=account_id).first()
    if account is None:
        raise ServiceAccountDenied('Service account is not available')
    if account.revision != expected_revision:
        raise ValueError('Service account revision changed')
    if not account.active:
        return account
    account.active = False
    account.revision += 1
    account.disabled_at = timezone.now()
    account.disabled_reason = reason
    account.save(update_fields=['active', 'revision', 'disabled_at', 'disabled_reason', 'updated_at'])
    _append_service_account_audit(
        account, operator, ServiceAccountAudit.Action.DISABLED,
        _service_account_details(account, reason),
    )
    return account


def authorize_service_account(account_id, *, credential_revision, scope, at=None, lock=False):
    """在任务认领/回取边界验证机器身份、代次、期限和明确范围。"""
    if (type(account_id) is not int or account_id < 1
            or type(credential_revision) is not int or credential_revision < 1
            or not isinstance(scope, str) or not scope.strip()):
        raise ServiceAccountDenied('Service account is not authorized')
    at = at or timezone.now()
    accounts = ServiceAccount.objects.select_for_update() if lock else ServiceAccount.objects
    account = accounts.filter(pk=account_id, active=True).first()
    if (account is None or account.credential_revision != credential_revision
            or scope.strip() not in account.scopes):
        raise ServiceAccountDenied('Service account is not authorized')
    if account.expires_at is None:
        valid_expiry = _is_bound_workspace_service_account(account_id, account.scopes)
    else:
        valid_expiry = account.expires_at > at
    if not valid_expiry:
        raise ServiceAccountDenied('Service account is not authorized')
    return account


def verify_service_account_audit_chain(account_id):
    """验证从创建事件到当前版本的连续哈希；失败时只返回 False。"""
    if type(account_id) is not int or account_id < 1:
        return False
    account = ServiceAccount.objects.filter(pk=account_id).first()
    if account is None:
        return False
    expected_previous = ''
    expected_revision = 1
    events = ServiceAccountAudit.objects.filter(account_id=account_id).order_by('revision', 'pk')
    found = False
    for event in events:
        if event.revision != expected_revision or event.previous_digest != expected_previous:
            return False
        expected = _audit_digest(**_audit_payload(
            account_id=event.account_id,
            actor_id=event.actor_id,
            revision=event.revision,
            action=event.action,
            details=event.details,
            previous_digest=event.previous_digest,
            created_at=event.created_at,
        ))
        if event.event_digest != expected:
            return False
        expected_previous = event.event_digest
        expected_revision += 1
        found = True
    return found and expected_revision - 1 == account.revision


@transaction.atomic
def change_identity(actor, subject_id, *, active, expected_revision, reason):
    """受管本地身份变更；外部身份源需独立验证签名与事件顺序。"""
    if not isinstance(actor, get_user_model()):
        raise PermissionError('Human identity administrator required')
    if (type(subject_id) is not int or subject_id < 1 or type(active) is not bool
            or type(expected_revision) is not int or expected_revision < 1
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500):
        raise ValueError('Invalid identity change')
    operator = current_administrator(actor)
    if operator is None or operator.pk == subject_id:
        raise PermissionError('Identity change is not permitted')
    if hasattr(actor, '_identity_revision') and not IdentityState.objects.filter(
            user=operator, revision=actor._identity_revision).exists():
        raise PermissionError('Identity change is not permitted')
    subject = get_user_model().objects.select_for_update().filter(pk=subject_id).first()
    if subject is None:
        raise PermissionError('Identity change is not permitted')
    if active and UserDeletion.objects.filter(user=subject).exists():
        raise PermissionError('Application deleted identity cannot be reactivated')
    from .break_glass import break_glass_subject_accounts
    if active and break_glass_subject_accounts(subject.pk).exists():
        raise PermissionError('Emergency identity requires independent dual approval')
    state, _ = IdentityState.objects.get_or_create(user=subject)
    if state.revision != expected_revision:
        raise ValueError('Identity revision changed')
    if subject.is_active == active:
        return state
    if not active:
        from conversation.models import ConversationRun
        from conversation.services import cancel_run
        # cancel_run acquires the shared knowledge-base -> run lock order;
        # enumerate IDs without holding a run lock to avoid Run -> KB inversion.
        for run_id in ConversationRun.objects.filter(
                conversation__owner=subject, status__in=['queued', 'running', 'awaiting_input']).values_list('pk', flat=True):
            try:
                cancel_run(subject, run_id, reason='identity_disabled', defer_quota=True)
            except ValueError:
                if not ConversationRun.objects.filter(pk=run_id, conversation__owner=subject,
                        status__in=['completed', 'failed', 'cancelled']).exists():
                    raise
            except PermissionError:
                if not ConversationRun.objects.filter(pk=run_id, conversation__owner=subject,
                        status__in=['completed', 'failed', 'cancelled'],
                        content_retired_at__isnull=False).exists():
                    raise
        from agents.models import AgentRun
        from agents.services import cancel_run as cancel_agent_run
        for run_id in AgentRun.objects.filter(user=subject,
                status__in=['pending', 'running', 'paused']).values_list('pk', flat=True):
            try:
                cancel_agent_run(run_id, subject, defer_quota=True)
            except ValueError:
                if not AgentRun.objects.filter(pk=run_id, user=subject,
                        status__in=['completed', 'failed', 'cancelled']).exists():
                    raise
    subject.is_active = active
    subject.save(update_fields=['is_active'])
    state.revision += 1
    state.save(update_fields=['revision'])
    IdentityChange.objects.create(actor=operator, subject=subject, revision=state.revision,
                                  active=active, reason=reason.strip())
    return state
