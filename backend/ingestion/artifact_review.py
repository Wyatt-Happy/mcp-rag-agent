"""Trusted human wrapper; never grants database rights or changes parser state."""
import json
import re
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DatabaseError, connections, transaction
from django.utils import timezone
from rest_framework.exceptions import APIException

from documents.verification import ObjectVerificationError, verify_private_object
from operations.database_roles import DatabaseRoleError
from .artifact_review_policy import ARTIFACT_REVIEW_LIMIT, ARTIFACT_REVIEW_RESULT_FIELDS


class ArtifactReviewUnavailable(APIException):
    status_code = 503
    default_detail = 'Parse review is unavailable'
    default_code = 'parse_review_unavailable'


def _review_snapshot(value, task_id):
    if type(value) is str:
        value = json.loads(value)
    if (type(value) is not dict or set(value) != ARTIFACT_REVIEW_RESULT_FIELDS
            or any(type(value[key]) is not int or not 0 < value[key] < 2**63 for key in (
                'artifact_id', 'task_id', 'version_id', 'size'))
            or value['task_id'] != task_id
            or type(value['review_revision']) is not int or not 0 <= value['review_revision'] <= ARTIFACT_REVIEW_LIMIT
            or value['quality_status'] not in ('ready', 'review', 'approved', 'rejected')
            or type(value['object_key']) is not str or not 0 < len(value['object_key']) <= 500
            or any(type(value[key]) is not str or re.fullmatch(r'[0-9a-f]{64}', value[key]) is None
                for key in ('sha256', 'immutable_sha256'))):
        raise ArtifactReviewUnavailable()
    return value


def review_protected_artifact(actor, task_id, *, approved, notes='', using='default'):
    if type(approved) is not bool or type(notes) is not str or len(notes) > 500:
        raise ValueError('Invalid parse review')
    try:
        notes.encode('utf-8')
    except UnicodeError:
        raise ValueError('Invalid parse review') from None
    if (using != 'default' or not isinstance(actor, get_user_model()) or not actor.is_active
            or any(type(value) is not int or not 0 < value < 2**63 for value in (
                actor.pk, getattr(actor, '_identity_revision', None),
                getattr(actor, '_mfa_revision', None), task_id))):
        raise ArtifactReviewUnavailable()
    try:
        from .artifact_review_inspection import artifact_review_configuration, require_artifact_review
        from .native_text_execution_policy import NATIVE_EXECUTION_FOREIGN_KEYS
        from documents.rls_context import DOCUMENT_CONTEXT_KEYS
        foreign_keys = sorted(set((*NATIVE_EXECUTION_FOREIGN_KEYS, *DOCUMENT_CONTEXT_KEYS)))
        binding = artifact_review_configuration(using=using)
        connection = connections[using]
        if (connection.vendor != 'postgresql' or connection.needs_rollback
                or getattr(settings, 'MCP_RAG_RECOVERY_LOCK', True) is not False
                or getattr(settings, 'MCP_RAG_ARTIFACT_REVIEW_ENABLED', False) is not True):
            raise ArtifactReviewUnavailable()
        deadline = timezone.now() + timedelta(seconds=60)
        with transaction.atomic(using=using):
            with connection.cursor() as cursor:
                cursor.execute("SELECT session_user,current_user,current_database(),"
                    "pg_catalog.current_setting('transaction_isolation'),"
                    "pg_catalog.current_setting('transaction_read_only'),"
                    "pg_catalog.current_setting('row_security'),"
                    "pg_catalog.current_setting('statement_timeout'),pg_catalog.current_setting('lock_timeout')")
                state = cursor.fetchone()
                if (state is None or state[:6] != (binding['runtime_role'], binding['runtime_role'],
                        binding['database_name'], 'read committed', 'off', 'on')):
                    raise ArtifactReviewUnavailable()
                cursor.execute('SELECT pg_catalog.current_setting(name,true) '
                    'FROM pg_catalog.unnest(%s::text[]) keys(name)', [foreign_keys])
                if any(row[0] for row in cursor.fetchall()):
                    raise ArtifactReviewUnavailable()
                cursor.execute("SELECT pg_catalog.set_config('statement_timeout','5s',true),"
                    "pg_catalog.set_config('lock_timeout','5s',true)")
            if require_artifact_review(using=using) != binding:
                raise ArtifactReviewUnavailable()
            def execute(decision, review_notes, expected):
                with connection.cursor() as cursor:
                    cursor.execute('SELECT public.mra_artifact_review(%s,%s,%s,%s,%s,%s,%s,%s)',
                        [actor.pk, actor._identity_revision, actor._mfa_revision, task_id,
                         decision, review_notes, expected, deadline])
                    rows = cursor.fetchall()
                    if len(rows) != 1 or len(rows[0]) != 1:
                        raise ArtifactReviewUnavailable()
                    return _review_snapshot(rows[0][0], task_id)
            before = execute(None, '', None)
            try:
                verify_private_object(before['object_key'], before['sha256'],
                    expected_size=before['size'], max_bytes=settings.MCP_RAG_MAX_UPLOAD_BYTES)
            except ObjectVerificationError:
                raise ValueError('Source integrity failure') from None
            if (timezone.now() >= deadline or getattr(settings, 'MCP_RAG_RECOVERY_LOCK', True) is not False
                    or artifact_review_configuration(using=using) != binding):
                raise ArtifactReviewUnavailable()
            after = execute(approved, notes, before['immutable_sha256'])
            if (any(after[key] != before[key] for key in (
                    'artifact_id', 'task_id', 'version_id', 'object_key', 'sha256', 'size', 'immutable_sha256'))
                    or after['quality_status'] != ('approved' if approved else 'rejected')
                    or after['review_revision'] not in (before['review_revision'], before['review_revision'] + 1)
                    or after['review_revision'] < 1 or require_artifact_review(using=using) != binding
                    or artifact_review_configuration(using=using) != binding
                    or getattr(settings, 'MCP_RAG_RECOVERY_LOCK', True) is not False or timezone.now() >= deadline):
                raise ArtifactReviewUnavailable()
            with connection.cursor() as cursor:
                cursor.execute('SELECT pg_catalog.current_setting(name,true) '
                    'FROM pg_catalog.unnest(%s::text[]) keys(name)', [foreign_keys])
                if any(row[0] for row in cursor.fetchall()):
                    raise ArtifactReviewUnavailable()
                cursor.execute("SELECT pg_catalog.set_config('statement_timeout',%s,true),"
                    "pg_catalog.set_config('lock_timeout',%s,true)", [state[6], state[7]])
            from .models import ParseArtifact
            return ParseArtifact(pk=after['artifact_id'], task_id=task_id, quality_status=after['quality_status'])
    except (ImportError, DatabaseRoleError, DatabaseError, json.JSONDecodeError, TypeError, KeyError):
        raise ArtifactReviewUnavailable() from None
