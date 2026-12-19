"""Bind a freshly authenticated control request for one short SQL transaction.

No procedure is called or installed here. The control function and dependency
RLS must pass independent review before a worker execution entry is enabled.
"""
from contextlib import contextmanager

from django.conf import settings
from django.db import connection, transaction

from documents.rls_context import DOCUMENT_CONTEXT_KEYS
from .control_tasks import authenticate_control_task
from .rls_context import CONVERSATION_CONTEXT_KEYS


CONTROL_CONTEXT_KEYS = (
    'mra.control.task_id', 'mra.control.request_sha256', 'mra.control.authenticated_until',
    'mra.control.snapshot_sha256', 'mra.control.deployment_id',
    'mra.control.key_id', 'mra.control.dev_quota_disabled',
)


@contextmanager
def authenticated_control_context(raw, task_id):
    """Original signed bytes only; no caller-supplied authenticated principal.

    Machine work has its own connection context. Human/document bindings must
    be absent, so a nested worker callback cannot borrow their read authority.
    Signing keys stay in the deployment trust files read by authentication.
    """
    if connection.vendor != 'postgresql':
        raise PermissionError('Conversation control requires PostgreSQL')
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_catalog.current_setting(key,true) '
                           'FROM pg_catalog.unnest(%s::text[]) AS key',
                           [list(CONTROL_CONTEXT_KEYS + CONVERSATION_CONTEXT_KEYS + DOCUMENT_CONTEXT_KEYS)])
            previous = [row[0] or '' for row in cursor.fetchall()]
            if any(previous):
                raise PermissionError('Conversation control connection has an existing identity context')
        authenticated = authenticate_control_task(raw, task_id)
        values = [authenticated['task_id'], authenticated['request_sha256'],
                  authenticated['authenticated_until'], authenticated['snapshot_sha256'],
                  authenticated['deployment_id'], authenticated['key_id'],
                  '1' if settings.LOCAL_MODE and getattr(
                      settings, 'MCP_RAG_CONVERSATION_CONTROL_DEV_QUOTA_DISABLED', False) is True else '0']
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_catalog.set_config(key,value,true) '
                           'FROM ROWS FROM (pg_catalog.unnest(%s::text[]), '
                           'pg_catalog.unnest(%s::text[])) AS binding(key,value)',
                           [list(CONTROL_CONTEXT_KEYS), values])
        try:
            yield authenticated
        except BaseException:
            # Rollback/savepoint restores SET LOCAL before any further SQL.
            raise
        else:
            if not connection.needs_rollback:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_catalog.set_config(key,value,true) '
                                   'FROM ROWS FROM (pg_catalog.unnest(%s::text[]), '
                                   'pg_catalog.unnest(%s::text[])) AS binding(key,value)',
                                   [list(CONTROL_CONTEXT_KEYS), [''] * len(CONTROL_CONTEXT_KEYS)])
