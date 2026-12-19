"""Trusted backend bindings for one short PostgreSQL read transaction.

Custom GUCs are not credentials. This prevents accidental missing bindings and
pool leakage, not impersonation after compromise of the application DB login.
"""
from contextlib import contextmanager
from functools import wraps

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connections, transaction


class DocumentContextError(PermissionError):
    pass


DOCUMENT_READ_ACTIONS = ('read', 'browse', 'download', 'export')
DOCUMENT_CONTEXT_KEYS = ('mra.user_id', 'mra.identity_revision', 'mra.mfa_revision',
                         'mra.document_action', 'mra.recovery_locked')


def document_rls_enabled():
    return getattr(settings, 'MCP_RAG_DOCUMENT_RLS_ENABLED', False)


@contextmanager
def document_read_context(user, action='read', *, using='default'):
    if not document_rls_enabled():
        yield
        return
    if (not isinstance(user, get_user_model()) or not user.is_active
            or action not in DOCUMENT_READ_ACTIONS
            or any(type(value) is not int or value < 1 for value in (
                user.pk, getattr(user, '_identity_revision', None), getattr(user, '_mfa_revision', None)))):
        raise DocumentContextError('document_context_invalid')
    connection = connections[using]
    if connection.vendor != 'postgresql':
        raise DocumentContextError('document_context_requires_postgresql')
    values = (str(user.pk), str(user._identity_revision), str(user._mfa_revision), action,
              '1' if settings.MCP_RAG_RECOVERY_LOCK else '0')
    nested = connection.in_atomic_block
    with transaction.atomic(using=using):
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_setting(key, true) FROM unnest(%s::text[]) AS key',
                           [list(DOCUMENT_CONTEXT_KEYS)])
            previous = [row[0] or '' for row in cursor.fetchall()]
            if not nested and any(previous):
                raise DocumentContextError('document_context_connection_dirty')
            cursor.execute('SELECT set_config(key, value, true) '
                           'FROM unnest(%s::text[], %s::text[]) AS binding(key,value)',
                           [list(DOCUMENT_CONTEXT_KEYS), list(values)])
        try:
            yield
        except BaseException:
            # Exit atomic first: PostgreSQL rejects any restoration statement
            # after a failed SQL command until the savepoint is rolled back.
            raise
        else:
            # If SQL failed, atomic/savepoint rollback restores SET LOCAL.
            # Normal nested exit restores its enclosing action/identity.
            if not connection.needs_rollback:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT set_config(key, value, true) '
                                   'FROM unnest(%s::text[], %s::text[]) AS binding(key,value)',
                                   [list(DOCUMENT_CONTEXT_KEYS), previous])


def document_read(action='read'):
    """Wrap eager user-first service functions, never lazy querysets/streams."""
    def decorate(function):
        @wraps(function)
        def bound(user, *args, **kwargs):
            with document_read_context(user, action):
                return function(user, *args, **kwargs)
        return bound
    return decorate
