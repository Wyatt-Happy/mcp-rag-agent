"""Execute approved control from original signed bytes in one short transaction.

No HTTP, scheduler or worker is enabled by this entry. Deployment still needs
dependency RLS, exact installed verification, audit linkage and limited cleanup.
"""
import json
import re

from django.db import connection

from operations.authorization_anchor import AnchorVerificationError, _utc
from operations.database_roles import _identifier

from .control_binding import authenticated_control_context
from .models import ConversationRun
from .owner_status import OWNER_STATUS_CONTEXT_KEYS


CONTROL_RECEIPT_FIELDS = frozenset((
    'format_version', 'task_id', 'subject_id', 'service_account_id', 'machine_revision',
    'credential_revision', 'deployment_id', 'run_id', 'action', 'reason_code',
    'previous_status', 'status', 'quota_pending', 'request_sha256', 'key_id',
    'snapshot_sha256', 'at', 'receipt_event_id',
))


def execute_control_task(raw, task_id, *, schema='public'):
    """Never accept a previously authenticated dictionary as worker authority."""
    namespace = _identifier(schema)
    with authenticated_control_context(raw, task_id) as authenticated:
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_catalog.current_setting(key,true) '
                           'FROM pg_catalog.unnest(%s::text[]) AS key',
                           [list(OWNER_STATUS_CONTEXT_KEYS + ('mra.owner_control_action',))])
            if any(row[0] for row in cursor.fetchall()):
                raise PermissionError('Conversation control connection has an existing owner context')
            cursor.execute(f'SELECT {namespace}.mra_conversation_control(%s)', [task_id])
            receipt = cursor.fetchone()[0]
        if isinstance(receipt, str):
            try:
                receipt = json.loads(receipt)
            except (ValueError, RecursionError):
                raise PermissionError('Conversation control receipt invalid') from None
        if (not isinstance(receipt, dict)
                or set(receipt) not in (CONTROL_RECEIPT_FIELDS, CONTROL_RECEIPT_FIELDS | {'retry_exhausted'})
                or type(receipt['format_version']) is not int or receipt['format_version'] != 1
                or any(type(receipt[name]) is not int or not 0<receipt[name]<2**63 for name in (
                    'subject_id', 'run_id', 'service_account_id', 'machine_revision',
                    'credential_revision', 'receipt_event_id'))
                or receipt['run_id'] != int(authenticated['scope'].split(':')[2])
                or any(type(receipt[name]) is not type(authenticated[name])
                       or receipt[name] != authenticated[name] for name in (
                           'task_id', 'service_account_id', 'machine_revision', 'credential_revision',
                           'deployment_id', 'action', 'reason_code', 'snapshot_sha256'))
                or type(receipt['quota_pending']) is not bool
                or not isinstance(receipt['status'], str) or not isinstance(receipt['previous_status'], str)
                or receipt['status'] not in {'completed', 'failed', 'cancelled'}
                or receipt['previous_status'] not in ConversationRun.Status.values
                or not isinstance(receipt['request_sha256'], str)
                or re.fullmatch(r'[0-9a-f]{64}', receipt['request_sha256']) is None
                or not isinstance(receipt['key_id'], str)
                or re.fullmatch(r'[A-Za-z0-9_-]{1,64}', receipt['key_id']) is None
                or 'retry_exhausted' in receipt and (
                    receipt['retry_exhausted'] is not True or receipt['quota_pending'] is not True)):
            raise PermissionError('Conversation control receipt invalid')
        try:
            _utc(receipt['at'])
        except AnchorVerificationError:
            raise PermissionError('Conversation control receipt invalid') from None
        # Cached success intentionally returns the original signing key and
        # request hash; a freshly signed retry is not a new accounting action.
        return receipt
