"""Approve content-free control work against current metadata and quota rows.

No worker action is executed here. The later fixed database procedure must
verify and consume this record together with a signed worker request, without
granting that worker SELECT on ordinary conversation contents.
"""
import hashlib
import json
import re
from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from identity.models import ServiceAccount
from identity.services import authorize_service_account, verify_service_account_audit_chain
from knowledge_bases.models import KnowledgeBase, Project
from knowledge_bases.services import visible_to
from operations.authorization_gate import require_authorization_anchor
from operations.models import QuotaBucket, QuotaReservation

from .asset_access import CREATION_BINDING_FIELDS, current_session_matches
from .control_authentication import CONTROL_REASON_CODES, _control_task_metadata, authenticate_control_worker
from .models import ConversationControlTask, ConversationRun


CONTROL_RUN_METADATA = (
    'id', 'conversation_id', 'conversation__owner_id', 'conversation__knowledge_base_id',
    'conversation__knowledge_base__project_id',
    'conversation__knowledge_base__project__organization_id', 'status', 'last_event_sequence',
    'creation_binding', 'policy_version', 'source_state', 'source_version_ids',
    'started_at', 'completed_at', 'content_retired_at', 'token_budget',
    'scope_mode', 'scope_snapshot',
)


def _control_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                    allow_nan=False).encode('utf-8')).hexdigest()


def control_task_auth_metadata(task):
    """Shape used for signing; only the persisted record is an execution authority."""
    expected = {'task_id': str(task.pk), 'deployment_id': task.deployment_id,
                'service_account_id': task.service_account_id, 'machine_revision': task.machine_revision,
                'credential_revision': task.credential_revision, 'scope': task.scope,
                'action': task.action, 'reason_code': task.reason_code, 'snapshot_sha256': task.snapshot_sha256}
    _control_task_metadata(expected)
    return expected


def authenticate_control_task(raw, task_id):
    """Resolve expected claims from the locked task, never a request-supplied dict.

    This remains inside the caller's transaction until the fixed procedure has
    consumed the task. A returned dictionary is not a transferable credential.
    """
    if not transaction.get_connection().in_atomic_block:
        raise PermissionError('Conversation control requires a transaction')
    try:
        if not isinstance(task_id, str) or str(UUID(task_id)) != task_id:
            raise ValueError
    except (ValueError, AttributeError):
        raise PermissionError('Conversation control task unavailable') from None
    # Read only the control task, which contains no run正文. Lock the account
    # in authenticate_control_worker before locking any target Run later.
    task = ConversationControlTask.objects.select_for_update().filter(pk=task_id).first()
    if (task is None or task.expires_at <= timezone.now()
            or task.scope != f'conversation:run:{task.run_id}:control'
            or not isinstance(task.snapshot, dict)
            or type(task.snapshot.get('run_id')) is not int or task.snapshot['run_id'] != task.run_id
            or task.snapshot_sha256 != _control_digest(task.snapshot)):
        raise PermissionError('Conversation control task unavailable')
    authenticated = authenticate_control_worker(raw, expected=control_task_auth_metadata(task))
    from operations.authorization_anchor import _utc
    if _utc(authenticated['authenticated_until']) > task.expires_at:
        raise PermissionError('Conversation control request exceeds task lifetime')
    return authenticated


def _control_snapshot(row, *, allow_unbound):
    if (row.get('scope_mode') != 'single' or row.get('scope_snapshot') != {}
            or type(row.get('conversation__knowledge_base_id')) is not int
            or not 0 < row['conversation__knowledge_base_id'] < 2**63):
        raise PermissionError('Conversation control scope unavailable')
    binding = row['creation_binding']
    missing = binding == {} and isinstance(binding, dict)
    if missing:
        if not allow_unbound:
            raise PermissionError('Historical control requires explicit approval')
    elif (not isinstance(binding, dict) or set(binding) != set(CREATION_BINDING_FIELDS)
          or any(type(binding[name]) is not int or not 0 < binding[name] < 2**63
                 for name in CREATION_BINDING_FIELDS)
          or any(binding[name] != expected for name, expected in {
              'subject_id': row['conversation__owner_id'],
              'knowledge_base_id': row['conversation__knowledge_base_id'],
              'project_id': row['conversation__knowledge_base__project_id'],
              'organization_id': row['conversation__knowledge_base__project__organization_id'],
              'policy_version': row['policy_version'],
          }.items())):
        raise PermissionError('Conversation control provenance is inconsistent')
    run_id = row['id']
    quota_keys = [f'conversation:run:{run_id}:generation:1:{metric}'
                  for metric in ('model_tokens', 'qa_concurrency')]
    # Serialize with existing accounting. Do not create a parallel balance or
    # accept an amount provided by the requester.
    quotas = list(QuotaReservation.objects.select_for_update().filter(
        idempotency_key__in=quota_keys).order_by('pk').values(
            'id', 'idempotency_key', 'metric', 'amount', 'actual_amount', 'state', 'bucket_ids'))
    for quota in quotas:
        amount = row['token_budget'] if quota['metric'] == 'model_tokens' else 1
        if (quota['metric'] not in ('model_tokens', 'qa_concurrency')
                or quota['idempotency_key'] != f"conversation:run:{run_id}:generation:1:{quota['metric']}"
                or quota['amount'] != amount):
            raise PermissionError('Conversation quota ownership is inconsistent')
    dev_quota_disabled = (settings.LOCAL_MODE
                          and getattr(settings, 'MCP_RAG_CONVERSATION_CONTROL_DEV_QUOTA_DISABLED', False) is True
                          and not QuotaBucket.objects.filter(metric__in=('model_tokens', 'qa_concurrency')).exists())
    return {
        'format_version': 1, 'run_id': run_id, 'conversation_id': row['conversation_id'],
        'subject_id': row['conversation__owner_id'],
        'knowledge_base_id': row['conversation__knowledge_base_id'],
        'project_id': row['conversation__knowledge_base__project_id'],
        'organization_id': row['conversation__knowledge_base__project__organization_id'],
        'creation_binding_missing': missing, 'creation_binding_sha256': None if missing else _control_digest(binding),
        'historical_control_approved': allow_unbound,
        'quota_required': not dev_quota_disabled, 'dev_quota_disabled': dev_quota_disabled,
        'expected_status': row['status'], 'expected_event_sequence': row['last_event_sequence'],
        'source_state': row['source_state'], 'source_version_ids_sha256': _control_digest(row['source_version_ids']),
        'started_at': row['started_at'].isoformat() if row['started_at'] else None,
        'completed_at': row['completed_at'].isoformat() if row['completed_at'] else None,
        'content_retired_at': row['content_retired_at'].isoformat() if row['content_retired_at'] else None,
        'quota_reservations': quotas,
    }


@transaction.atomic
def approve_control_task(actor, run_id, *, service_account_id, credential_revision,
                         deployment_id, action, reason_code, expires_at, idempotency_key,
                         allow_unbound=False):
    """An authenticated operations approver freezes one explicit machine task.

    Original subject identity/content permissions may be revoked; the approver
    needs their own current managed session and operations scope on this KB.
    No public endpoint or automatic identity-disable integration is enabled.
    """
    now = timezone.now()
    if (not current_session_matches(actor)
            or any(type(value) is not int or not 0 < value < 2**63
                   for value in (run_id, service_account_id, credential_revision))
            or not isinstance(deployment_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', deployment_id)
            or not isinstance(action, str) or action not in CONTROL_REASON_CODES
            or reason_code not in CONTROL_REASON_CODES[action]
            or type(allow_unbound) is not bool
            or not isinstance(idempotency_key, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', idempotency_key)
            or not hasattr(expires_at, 'tzinfo') or not timezone.is_aware(expires_at)
            or not now < expires_at <= now + timedelta(minutes=15)):
        raise PermissionError('Conversation control approval is invalid')
    # Lock the approver's existing identity rows using the same ordering as
    # creation; original owner remains metadata and may already be disabled.
    from django.contrib.auth import get_user_model
    from identity.models import IdentityState, ManagedLocalIdentity
    get_user_model().objects.select_for_update(no_key=True).get(pk=actor.pk)
    IdentityState.objects.select_for_update().filter(user_id=actor.pk).first()
    ManagedLocalIdentity.objects.select_for_update().filter(user_id=actor.pk).first()
    if not current_session_matches(actor):
        raise PermissionError('Conversation control approval identity changed')
    candidate = ConversationRun.objects.filter(pk=run_id).values(
        'conversation__knowledge_base_id', 'conversation__knowledge_base__project_id',
        'scope_mode', 'scope_snapshot').first()
    if (candidate is None or candidate['scope_mode'] != 'single'
            or candidate['scope_snapshot'] != {}
            or candidate['conversation__knowledge_base_id'] is None):
        raise PermissionError('Conversation control target unavailable')
    Project.objects.select_for_update().get(pk=candidate['conversation__knowledge_base__project_id'])
    library = KnowledgeBase.objects.select_for_update().get(pk=candidate['conversation__knowledge_base_id'])
    if (library.project_id != candidate['conversation__knowledge_base__project_id']
            or not visible_to(actor, 'operate').filter(pk=library.pk).exists()):
        raise PermissionError('Conversation control target unavailable')
    require_authorization_anchor('knowledge_base', library.pk)
    # Account before Run is also the order used by worker authentication.
    ServiceAccount.objects.select_for_update().filter(pk=service_account_id).first()
    scope = f'conversation:run:{run_id}:control'
    machine = authorize_service_account(service_account_id, credential_revision=credential_revision, scope=scope)
    if expires_at > machine.expires_at or not verify_service_account_audit_chain(machine.pk):
        raise PermissionError('Conversation control machine unavailable')
    row = ConversationRun.objects.select_for_update(of=('self',)).filter(pk=run_id).values(*CONTROL_RUN_METADATA).first()
    if row is None or row['conversation__knowledge_base_id'] != library.pk:
        raise PermissionError('Conversation control target changed')
    prior = ConversationControlTask.objects.filter(idempotency_key=idempotency_key).first()
    if prior is not None:
        if (prior.approved_by_id != actor.pk or prior.identity_revision != actor._identity_revision
                or prior.mfa_revision != actor._mfa_revision or prior.run_id != run_id
                or prior.service_account_id != machine.pk or prior.machine_revision != machine.revision
                or prior.credential_revision != credential_revision or prior.deployment_id != deployment_id
                or prior.action != action or prior.reason_code != reason_code or prior.expires_at != expires_at
                or prior.snapshot.get('historical_control_approved') is not allow_unbound
                or prior.snapshot_sha256 != _control_digest(prior.snapshot)):
            raise ValueError('Conversation control idempotency conflict')
        return prior
    if (action in ('cancel', 'fail') and row['status'] not in ('queued', 'running')
            or action == 'settle' and row['status'] not in ('completed', 'failed', 'cancelled')):
        raise ValueError('Conversation control action does not match current state')
    snapshot = _control_snapshot(row, allow_unbound=allow_unbound)
    if action == 'settle' and not any(item['state'] == 'reserved' for item in snapshot['quota_reservations']):
        raise ValueError('Conversation has no outstanding quota reservation')
    return ConversationControlTask.objects.create(
        run_id=run_id, approved_by=actor, identity_revision=actor._identity_revision, mfa_revision=actor._mfa_revision,
        service_account=machine, machine_revision=machine.revision, credential_revision=credential_revision,
        deployment_id=deployment_id, scope=scope, action=action, reason_code=reason_code,
        snapshot=snapshot, snapshot_sha256=_control_digest(snapshot),
        idempotency_key=idempotency_key, expires_at=expires_at)
