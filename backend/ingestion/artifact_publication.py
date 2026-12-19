"""Atomic protected native publication through the existing index pipeline."""
import json
import time
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DatabaseError, connections, transaction
from django.utils import timezone

from documents.rls_context import document_read_context
from documents.verification import ObjectVerificationError, verify_private_object
from operations.database_roles import DatabaseRoleError
from .artifact_review import ArtifactReviewUnavailable, _review_snapshot
from .artifact_publication_policy import ARTIFACT_PUBLICATION_RESULT_FIELDS


def _publication_snapshot(value, task_id):
    if type(value) is str:
        value = json.loads(value)
    if (type(value) is not dict or set(value) != ARTIFACT_PUBLICATION_RESULT_FIELDS
            or value['version_status'] not in ('review', 'searchable')
            or type(value['knowledge_base_id']) is not int or not 0 < value['knowledge_base_id'] < 2**63):
        raise ArtifactReviewUnavailable()
    _review_snapshot({key: item for key, item in value.items()
        if key not in ('version_status', 'knowledge_base_id')}, task_id)
    return value


def publish_protected_artifact(actor, task_id, *, using='default'):
    if (using != 'default' or not isinstance(actor, get_user_model()) or not actor.is_active
            or any(type(value) is not int or not 0 < value < 2**63 for value in (
                actor.pk, getattr(actor, '_identity_revision', None),
                getattr(actor, '_mfa_revision', None), task_id))):
        raise ArtifactReviewUnavailable()
    try:
        from .artifact_review_inspection import require_artifact_review
        from .artifact_publication_inspection import artifact_publication_configuration
        from .native_text_execution_policy import NATIVE_EXECUTION_FOREIGN_KEYS
        from documents.rls_context import DOCUMENT_CONTEXT_KEYS
        from operations.authorization_gate import require_authorization_anchor
        from operations.resource_pressure import require_resource_capacity
        from retrieval.models import IndexGeneration
        from retrieval.services import start_generation, build_generation, publish_generation
        binding = artifact_publication_configuration(using=using)
        connection = connections[using]
        if (connection.vendor != 'postgresql' or connection.needs_rollback
                or getattr(settings, 'MCP_RAG_RECOVERY_LOCK', True) is not False
                or getattr(settings, 'MCP_RAG_ARTIFACT_PUBLICATION_ENABLED', False) is not True
                or getattr(settings, 'MCP_RAG_DOCUMENT_RLS_ENABLED', False) is not True):
            raise ArtifactReviewUnavailable()
        deadline = timezone.now() + timedelta(seconds=60)
        monotonic_deadline = time.monotonic() + 45
        with transaction.atomic(using=using):
            with connection.cursor() as cursor:
                cursor.execute("SELECT session_user,current_user,current_database(),"
                    "pg_catalog.current_setting('transaction_isolation'),"
                    "pg_catalog.current_setting('transaction_read_only'),"
                    "pg_catalog.current_setting('row_security'),pg_catalog.current_setting('statement_timeout'),"
                    "pg_catalog.current_setting('lock_timeout')")
                state = cursor.fetchone()
                if (state is None or state[:6] != (binding['runtime_role'], binding['runtime_role'],
                        binding['database_name'], 'read committed', 'off', 'on')):
                    raise ArtifactReviewUnavailable()
                cursor.execute('SELECT pg_catalog.current_setting(name,true) '
                    'FROM pg_catalog.unnest(%s::text[]) keys(name)',
                    [sorted(set((*NATIVE_EXECUTION_FOREIGN_KEYS, *DOCUMENT_CONTEXT_KEYS)))])
                if any(row[0] for row in cursor.fetchall()):
                    raise ArtifactReviewUnavailable()
                cursor.execute("SELECT pg_catalog.set_config('statement_timeout','5s',true),"
                    "pg_catalog.set_config('lock_timeout','5s',true)")
            if require_artifact_review(using=using) != binding:
                raise ArtifactReviewUnavailable()
            def execute(phase, expected=None, generation=None):
                if (artifact_publication_configuration(using=using) != binding or timezone.now() >= deadline
                        or getattr(settings, 'MCP_RAG_RECOVERY_LOCK', True) is not False
                        or getattr(settings, 'MCP_RAG_ARTIFACT_PUBLICATION_ENABLED', False) is not True
                        or getattr(settings, 'MCP_RAG_DOCUMENT_RLS_ENABLED', False) is not True):
                    raise ArtifactReviewUnavailable()
                with connection.cursor() as cursor:
                    cursor.execute('SELECT public.mra_artifact_publication(%s,%s,%s,%s,%s,%s,%s,%s)',
                        [actor.pk, actor._identity_revision, actor._mfa_revision, task_id,
                         phase, expected, generation, deadline])
                    rows = cursor.fetchall()
                    if len(rows) != 1 or len(rows[0]) != 1:
                        raise ArtifactReviewUnavailable()
                    if phase == 'scope':
                        value = json.loads(rows[0][0]) if type(rows[0][0]) is str else rows[0][0]
                        if type(value) is not dict or set(value) != {'scope_valid'} or value['scope_valid'] is not True:
                            raise ArtifactReviewUnavailable()
                        return value
                    return _publication_snapshot(rows[0][0], task_id)
            before = execute('prepare')
            require_resource_capacity('publish')
            require_authorization_anchor('knowledge_base', before['knowledge_base_id'])
            try:
                verify_private_object(before['object_key'], before['sha256'],
                    expected_size=before['size'], max_bytes=settings.MCP_RAG_MAX_UPLOAD_BYTES)
            except ObjectVerificationError:
                raise ValueError('Source integrity failure') from None
            execute('stage', before['immutable_sha256'])
            def guard():
                require_resource_capacity('publish')
                require_authorization_anchor('knowledge_base', before['knowledge_base_id'])
                execute('scope', before['immutable_sha256'])
            with document_read_context(actor, 'read', using=using):
                active = IndexGeneration.objects.filter(knowledge_base_id=before['knowledge_base_id'],
                    status=IndexGeneration.Status.ACTIVE).first()
                if active and ((not active.embedding_configuration and active.embedding_version not in {
                        'local-hash-v1', 'lexical-only-v1'}) or active.context_version != 'deterministic-v1'
                        or active.reranker_version or active.context_template_version):
                    raise ValueError('Configured index pipeline is required')
                if not (before['version_status'] == 'searchable' and active is not None
                        and active.entries.filter(chunk__parse_artifact_id=before['artifact_id']).exists()):
                    generation = start_generation(before['knowledge_base_id'])
                    build_generation(generation.pk, deadline=monotonic_deadline, execution_guard=guard)
                    guard()
                    if not publish_generation(generation.pk):
                        raise ValueError('Index publication failed')
                    active = generation
            after = execute('finalize', before['immutable_sha256'], active.pk)
            if (after['version_status'] != 'searchable' or any(after[key] != before[key] for key in (
                    'artifact_id', 'task_id', 'version_id', 'knowledge_base_id', 'immutable_sha256',
                    'object_key', 'sha256', 'size', 'review_revision', 'quality_status'))
                    or require_artifact_review(using=using) != binding
                    or getattr(settings, 'MCP_RAG_ARTIFACT_PUBLICATION_ENABLED', False) is not True
                    or getattr(settings, 'MCP_RAG_DOCUMENT_RLS_ENABLED', False) is not True):
                raise ArtifactReviewUnavailable()
            with connection.cursor() as cursor:
                cursor.execute('SET CONSTRAINTS mra_artifact_publication_commit IMMEDIATE')
                cursor.execute('SET CONSTRAINTS mra_artifact_publication_commit DEFERRED')
                cursor.execute("SELECT pg_catalog.set_config('statement_timeout',%s,true),"
                    "pg_catalog.set_config('lock_timeout',%s,true)", [state[6], state[7]])
            from documents.models import DocumentVersion
            return DocumentVersion(pk=after['version_id'], status=DocumentVersion.Status.SEARCHABLE)
    except (ImportError, DatabaseRoleError, DatabaseError, json.JSONDecodeError, TypeError, KeyError):
        raise ArtifactReviewUnavailable() from None
