"""Explicit human request bindings for short conversation SQL transactions.

This context has no enable switch and is not wired into services until the
five-asset policies and control/cleanup paths pass independent review. GUCs
are backend assertions, not credentials against a compromised DB login.
"""
from contextlib import contextmanager

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connections, transaction


CONVERSATION_ACTIONS = ('read', 'create', 'generate', 'control')
CONVERSATION_CONTEXT_KEYS = (
    'mra.conversation_subject', 'mra.conversation_identity_revision',
    'mra.conversation_mfa_revision', 'mra.conversation_action',
    'mra.conversation_library', 'mra.conversation_id', 'mra.conversation_run',
    'mra.conversation_recovery_locked',
)


class ConversationContextError(PermissionError):
    pass


@contextmanager
def conversation_request_context(user, action, *, knowledge_base_id,
                                 conversation_id=None, run_id=None, using='default'):
    """Bind original session revisions and an explicit target, never refresh them.

    Target IDs constrain the future policies; they are not an authorization
    decision. Those policies must join current ownership, ACL and provenance.
    Create may target a new conversation; read may target a library listing.
    Generate/control always require a concrete conversation and run.
    """
    if (not isinstance(user, get_user_model()) or not user.is_active
            or action not in CONVERSATION_ACTIONS
            or any(type(value) is not int or not 0 < value < 2**63 for value in (
                user.pk, getattr(user, '_identity_revision', None),
                getattr(user, '_mfa_revision', None), knowledge_base_id))
            or any(value is not None and (type(value) is not int or not 0 < value < 2**63)
                   for value in (conversation_id, run_id))
            or run_id is not None and conversation_id is None
            or action in ('generate', 'control') and run_id is None
            or action == 'create' and run_id is not None):
        raise ConversationContextError('conversation_context_invalid')
    connection = connections[using]
    if connection.vendor != 'postgresql':
        raise ConversationContextError('conversation_context_requires_postgresql')
    values = [str(user.pk), str(user._identity_revision), str(user._mfa_revision),
              action, str(knowledge_base_id), str(conversation_id or ''), str(run_id or ''),
              '1' if settings.MCP_RAG_RECOVERY_LOCK else '0']
    nested = connection.in_atomic_block
    with transaction.atomic(using=using):
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_catalog.current_setting(key,true) '
                           'FROM pg_catalog.unnest(%s::text[]) AS key',
                           [list(CONVERSATION_CONTEXT_KEYS)])
            previous = [row[0] or '' for row in cursor.fetchall()]
            if not nested and any(previous):
                raise ConversationContextError('conversation_context_connection_dirty')
            cursor.execute('SELECT pg_catalog.set_config(key,value,true) '
                           'FROM ROWS FROM (pg_catalog.unnest(%s::text[]), '
                           'pg_catalog.unnest(%s::text[])) AS binding(key,value)',
                           [list(CONVERSATION_CONTEXT_KEYS), values])
        try:
            if run_id is not None:
                from .models import ConversationRun
                if not ConversationRun.objects.using(using).filter(
                        pk=run_id, conversation_id=conversation_id,
                        conversation__knowledge_base_id=knowledge_base_id,
                        scope_mode='single', scope_snapshot={}).exists():
                    raise ConversationContextError('conversation_context_scope_unavailable')
            yield
        except BaseException:
            # A failed SQL statement requires savepoint/transaction rollback
            # before any restoration SQL. Atomic restores SET LOCAL as well.
            raise
        else:
            if not connection.needs_rollback:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT pg_catalog.set_config(key,value,true) '
                                   'FROM ROWS FROM (pg_catalog.unnest(%s::text[]), '
                                   'pg_catalog.unnest(%s::text[])) AS binding(key,value)',
                                   [list(CONVERSATION_CONTEXT_KEYS), previous])
