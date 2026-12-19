"""Bind each database statement, never hold a transaction during model I/O."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import re

from django.db import connections

from .rls_context import DocumentContextError, document_read_context, document_rls_enabled


_CURRENT_BINDING = ContextVar('document_read_binding', default=None)
_EXECUTING_BINDING = ContextVar('document_read_binding_execution', default=False)


@contextmanager
def bind_document_reads(user, action='read', *, using='default'):
    if not document_rls_enabled():
        yield
        return
    connection = connections[using]
    binding = object()
    current_token = _CURRENT_BINDING.set(binding)

    def execute_bound(execute, statement, parameters, many, context):
        if _EXECUTING_BINDING.get() or _CURRENT_BINDING.get() is not binding:
            return execute(statement, parameters, many, context)
        # Wrapping SAVEPOINT creates an ancestor savepoint whose release also
        # destroys the caller's new savepoint. Transaction control belongs to
        # the surrounding atomic block, not to a new read transaction. Match
        # a single command only; never exempt a prefix containing more SQL.
        if isinstance(statement, str) and re.fullmatch(
                r'\s*(?:BEGIN|COMMIT|ROLLBACK|(?:SAVEPOINT|RELEASE SAVEPOINT|ROLLBACK TO SAVEPOINT) '
                r'"(?:[^"\x00]|"")+")\s*;?\s*', statement, flags=re.IGNORECASE):
            return execute(statement, parameters, many, context)
        # Named cursors can fetch after this transaction exits, retaining an
        # older snapshot. Read paths here must use bounded eager pages.
        cursor = getattr(context['cursor'], 'cursor', None)
        if getattr(cursor, 'name', None):
            raise DocumentContextError('document_context_named_cursor_rejected')
        execution_token = _EXECUTING_BINDING.set(True)
        try:
            with document_read_context(user, action, using=using):
                return execute(statement, parameters, many, context)
        finally:
            _EXECUTING_BINDING.reset(execution_token)

    try:
        with connection.execute_wrapper(execute_bound):
            yield
    finally:
        _CURRENT_BINDING.reset(current_token)


def bind_read_service(action='read'):
    def decorate(function):
        @wraps(function)
        def bound(user, *args, **kwargs):
            with bind_document_reads(user, action):
                return function(user, *args, **kwargs)
        return bound
    return decorate


def bind_read_view(action='browse'):
    def decorate(function):
        @wraps(function)
        def bound(request, *args, **kwargs):
            with bind_document_reads(request.user, action):
                return function(request, *args, **kwargs)
        return bound
    return decorate


def bind_read_method(action='read'):
    def decorate(function):
        @wraps(function)
        def bound(instance, request, *args, **kwargs):
            with bind_document_reads(request.user, action):
                return function(instance, request, *args, **kwargs)
        return bound
    return decorate
