"""Owner-only status through a fixed, read-only, metadata-column interface.

The SQL is an offline artifact until its role, RLS and exact installation are
independently verified. The entry is deliberately not wired into HTTP yet.
It never loads a Run body and never terminates a timed-out run as a side effect.
"""
import hashlib
import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connections, transaction
from django.db.models import BigIntegerField, DateTimeField, Exists
from django.db.models.expressions import RawSQL

from documents.rls_context import DOCUMENT_CONTEXT_KEYS
from documents.rls_policy import READ_POLICY_COLUMNS, _compiled_query
from identity.break_glass import break_glass_subject_accounts
from identity.models import ManagedLocalIdentity
from operations.database_roles import DatabaseRoleError, _identifier

from .control_binding import CONTROL_CONTEXT_KEYS
from .models import ConversationRun
from .rls_context import CONVERSATION_CONTEXT_KEYS


OWNER_STATUS_CONTEXT_KEYS = (
    'mra.owner_status_subject', 'mra.owner_status_identity_revision',
    'mra.owner_status_mfa_revision', 'mra.owner_status_run', 'mra.owner_status_recovery_locked',
)
OWNER_STATUS_COLUMNS = {
    'conversation_conversationrun': ('id', 'conversation_id', 'status', 'last_event_sequence'),
    'conversation_conversation': ('id', 'owner_id'),
    **{table: READ_POLICY_COLUMNS[table] for table in (
        'auth_user', 'identity_identitystate', 'identity_managedlocalidentity',
        'identity_breakglassaccount', 'identity_breakglassevent')},
}


def owner_status_function(*, schema='public', using='default'):
    """Compile current managed-session truth, without a library ACL branch."""
    namespace = _identifier(schema)
    subject = RawSQL('mra_subject', (), output_field=BigIntegerField())
    revision = RawSQL('mra_identity_revision', (), output_field=BigIntegerField())
    factor = RawSQL('mra_factor_revision', (), output_field=BigIntegerField())
    resource = RawSQL('mra_run', (), output_field=BigIntegerField())
    # A cancellation can wait on identity locks within its calling SQL
    # statement. Expiry after that wait must not use statement_timestamp().
    current_time = RawSQL('pg_catalog.clock_timestamp()', (), output_field=DateTimeField())
    identity = ManagedLocalIdentity.objects.filter(
        user_id=subject, revision=factor, active=True, user__is_active=True,
        responsible__is_active=True, expires_at__gt=current_time, review_due_at__gt=current_time)
    rows = ConversationRun.objects.filter(
        pk=resource, conversation__owner_id=subject, conversation__owner__is_active=True,
        conversation__owner__identitystate__revision=revision).filter(
            Exists(identity), ~Exists(break_glass_subject_accounts(subject)))
    dependencies = set()
    query = _compiled_query(rows.values('id', 'status', 'last_event_sequence'),
                            schema=schema, using=using, dependencies=dependencies)
    if dependencies != OWNER_STATUS_COLUMNS.keys():
        raise DatabaseRoleError('conversation_owner_status_dependency_unreviewed')
    body = """DECLARE
    mra_subject bigint; mra_identity_revision bigint; mra_factor_revision bigint;
    raw_subject text := pg_catalog.current_setting('mra.owner_status_subject',true);
    raw_identity text := pg_catalog.current_setting('mra.owner_status_identity_revision',true);
    raw_factor text := pg_catalog.current_setting('mra.owner_status_mfa_revision',true);
    raw_run text := pg_catalog.current_setting('mra.owner_status_run',true);
    result record;
BEGIN
    IF mra_run IS NULL OR mra_run<1
        OR pg_catalog.current_setting('mra.owner_status_recovery_locked',true) IS DISTINCT FROM '0'
        OR raw_run IS DISTINCT FROM mra_run::text
        OR raw_subject IS NULL OR raw_identity IS NULL OR raw_factor IS NULL THEN
        RETURN NULL;
    END IF;
    IF raw_subject !~ '^[1-9][0-9]{0,18}$'
        OR raw_identity !~ '^[1-9][0-9]{0,18}$' OR raw_factor !~ '^[1-9][0-9]{0,18}$' THEN
        RETURN NULL;
    END IF;
    IF raw_subject::numeric>9223372036854775807
        OR raw_identity::numeric>9223372036854775807 OR raw_factor::numeric>9223372036854775807 THEN
        RETURN NULL;
    END IF;
    mra_subject := raw_subject::bigint;
    mra_identity_revision := raw_identity::bigint;
    mra_factor_revision := raw_factor::bigint;
"""
    # The fixed interface also rejects direct invocation from a borrowed
    # machine/content context. GUCs remain trusted backend assertions.
    for key in CONTROL_CONTEXT_KEYS + CONVERSATION_CONTEXT_KEYS + DOCUMENT_CONTEXT_KEYS:
        body += f"    IF COALESCE(pg_catalog.current_setting('{key}',true),'')<>'' THEN RETURN NULL; END IF;\n"
    body += f"""    SELECT * INTO result FROM ({query}) AS permitted;
    IF NOT FOUND THEN RETURN NULL; END IF;
    RETURN pg_catalog.jsonb_build_object('id',result.id,'status',result.status,
        'last_event_sequence',result.last_event_sequence,'content_available',false);
END;"""
    definition = (f'CREATE FUNCTION {namespace}.mra_conversation_owner_status(mra_run bigint) '
                  'RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER '
                  'SET search_path TO pg_catalog, pg_temp AS $mra_owner_status$\n'
                  + body + '\n$mra_owner_status$;')
    return {'body': body, 'definition': definition, 'dependencies': sorted(dependencies),
            'sha256': hashlib.sha256(definition.encode()).hexdigest(),
            'installation_allowed': False, 'production_eligible': False}


def owner_status_plan(*, runtime_role, predicate_role, owner_role, schema='public', using='default'):
    """Offline column grants and explicit SELECT policies; no runtime writes."""
    runtime, predicate, owner, namespace = map(
        _identifier, (runtime_role, predicate_role, owner_role, schema))
    if len({runtime_role, predicate_role, owner_role}) != 3:
        raise DatabaseRoleError('conversation_owner_status_roles_must_be_separate')
    function = owner_status_function(schema=schema, using=using)
    statements = [f'CREATE ROLE {predicate} NOLOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS '
                  'NOCREATEDB NOCREATEROLE NOREPLICATION;',
                  f'GRANT USAGE ON SCHEMA {namespace} TO {predicate};']
    for table, columns in OWNER_STATUS_COLUMNS.items():
        relation = f'{namespace}.{_identifier(table)}'
        statements.extend([
            f'GRANT SELECT ({",".join(_identifier(column) for column in columns)}) ON {relation} TO {predicate};',
            f'CREATE POLICY mra_owner_status_metadata ON {relation} FOR SELECT TO {predicate} USING (true);',
        ])
    statements.extend([
        function['definition'],
        f'ALTER FUNCTION {namespace}.mra_conversation_owner_status(bigint) OWNER TO {predicate};',
        f'REVOKE ALL ON FUNCTION {namespace}.mra_conversation_owner_status(bigint) FROM PUBLIC;',
        f'GRANT EXECUTE ON FUNCTION {namespace}.mra_conversation_owner_status(bigint) TO {runtime};',
    ])
    source = '\n'.join(statements) + '\n'
    return {**function, 'sql': source, 'sha256': hashlib.sha256(source.encode()).hexdigest(),
            'runtime_role': runtime_role, 'predicate_role': predicate_role, 'owner_role': owner_role,
            'schema': schema, 'verified_scope': 'owner_status_source_only',
            'dependency_rls_verified': False, 'execution_verified': False}


def owner_run_status(user, run_id, *, schema='public', using='default'):
    """Original authenticated human only, querying the fixed function in one transaction."""
    if (not isinstance(user, get_user_model()) or not user.is_active
            or any(type(value) is not int or not 0<value<2**63 for value in (
                user.pk, getattr(user, '_identity_revision', None),
                getattr(user, '_mfa_revision', None), run_id))):
        raise PermissionError('Run not found')
    namespace = _identifier(schema)
    connection = connections[using]
    if connection.vendor != 'postgresql':
        raise PermissionError('Conversation owner status requires PostgreSQL')
    values = [str(user.pk), str(user._identity_revision), str(user._mfa_revision), str(run_id),
              '1' if settings.MCP_RAG_RECOVERY_LOCK else '0']
    with transaction.atomic(using=using):
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_catalog.current_setting(key,true) '
                           'FROM pg_catalog.unnest(%s::text[]) AS key',
                           [list(OWNER_STATUS_CONTEXT_KEYS + ('mra.owner_control_action',) + CONTROL_CONTEXT_KEYS
                                 + CONVERSATION_CONTEXT_KEYS + DOCUMENT_CONTEXT_KEYS)])
            if any(row[0] for row in cursor.fetchall()):
                raise PermissionError('Conversation owner status connection has an existing context')
            cursor.execute('SELECT pg_catalog.set_config(key,value,true) '
                           'FROM ROWS FROM (pg_catalog.unnest(%s::text[]), '
                           'pg_catalog.unnest(%s::text[])) AS binding(key,value)',
                           [list(OWNER_STATUS_CONTEXT_KEYS), values])
            cursor.execute(f'SELECT {namespace}.mra_conversation_owner_status(%s)', [run_id])
            value = cursor.fetchone()[0]
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    raise PermissionError('Run not found') from None
            if (not isinstance(value, dict) or set(value) != {
                    'id', 'status', 'last_event_sequence', 'content_available'}
                    or type(value['id']) is not int or value['id'] != run_id
                    or value['status'] not in ConversationRun.Status.values
                    or type(value['last_event_sequence']) is not int or value['last_event_sequence']<0
                    or value['content_available'] is not False):
                raise PermissionError('Run not found')
            cursor.execute('SELECT pg_catalog.set_config(key,value,true) '
                           'FROM ROWS FROM (pg_catalog.unnest(%s::text[]), '
                           'pg_catalog.unnest(%s::text[])) AS binding(key,value)',
                           [list(OWNER_STATUS_CONTEXT_KEYS), [''] * len(OWNER_STATUS_CONTEXT_KEYS)])
        return value
