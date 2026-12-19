"""Fixed human cancellation; metadata only, with no quota authority.

These artifacts have no installation or HTTP enable path. Outstanding quota
reservations remain durable work for the independently scoped machine closer.
"""
import hashlib
import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connections, transaction

from documents.rls_context import DOCUMENT_CONTEXT_KEYS
from operations.database_roles import DatabaseRoleError, _identifier

from .control_binding import CONTROL_CONTEXT_KEYS
from .models import ConversationRun
from .owner_status import OWNER_STATUS_CONTEXT_KEYS
from .rls_context import CONVERSATION_CONTEXT_KEYS


OWNER_CANCEL_CONTEXT_KEY = 'mra.owner_control_action'
OWNER_CANCEL_COLUMNS = {
    'auth_user': ('id',),
    'identity_identitystate': ('id', 'user_id'),
    'identity_managedlocalidentity': ('id', 'user_id'),
    'conversation_conversation': ('id', 'owner_id'),
    'conversation_conversationrun': ('id', 'conversation_id', 'status', 'last_event_sequence'),
}
OWNER_CANCEL_UPDATES = {
    'auth_user': ('id',),
    'identity_identitystate': ('id',),
    'identity_managedlocalidentity': ('id',),
    'conversation_conversationrun': ('status', 'error_code', 'completed_at', 'last_event_sequence'),
}


def owner_cancel_function(*, schema='public'):
    namespace = _identifier(schema)
    body = f"""DECLARE
    principal bigint; target record; next_sequence bigint; authorized jsonb;
BEGIN
    IF pg_catalog.current_setting('mra.owner_control_action',true) IS DISTINCT FROM 'cancel' THEN
        RAISE EXCEPTION 'conversation_owner_cancel_not_authenticated' USING ERRCODE='42501';
    END IF;
    authorized := {namespace}.mra_conversation_owner_status(mra_run);
    IF authorized IS NULL THEN
        RAISE EXCEPTION 'conversation_owner_cancel_unavailable' USING ERRCODE='42501';
    END IF;
    principal := pg_catalog.current_setting('mra.owner_status_subject',true)::bigint;
    -- Match human identity lifecycle ordering; no body column is selected.
    PERFORM id FROM {namespace}.auth_user WHERE id=principal FOR NO KEY UPDATE;
    PERFORM id FROM {namespace}.identity_identitystate WHERE user_id=principal FOR UPDATE;
    PERFORM id FROM {namespace}.identity_managedlocalidentity WHERE user_id=principal FOR UPDATE;
    SELECT r.id,r.status,r.last_event_sequence INTO target
        FROM {namespace}.conversation_conversationrun r
        JOIN {namespace}.conversation_conversation c ON c.id=r.conversation_id
        WHERE r.id=mra_run AND c.owner_id=principal FOR UPDATE OF r;
    IF NOT FOUND OR {namespace}.mra_conversation_owner_status(mra_run) IS NULL THEN
        RAISE EXCEPTION 'conversation_owner_cancel_unavailable' USING ERRCODE='42501';
    END IF;
    IF target.status IN ('queued','running') THEN
        next_sequence := target.last_event_sequence::bigint+1;
        UPDATE {namespace}.conversation_conversationrun
            SET status='cancelled',error_code='cancelled',completed_at=pg_catalog.clock_timestamp(),
                last_event_sequence=next_sequence WHERE id=mra_run;
        INSERT INTO {namespace}.conversation_streamevent(run_id,sequence,event_type,payload,created_at)
            VALUES(mra_run,next_sequence,'cancelled',pg_catalog.jsonb_build_object('reason','user_cancelled'),
                pg_catalog.clock_timestamp());
        target.status := 'cancelled';
        target.last_event_sequence := next_sequence;
    ELSIF target.status NOT IN ('completed','failed','cancelled') THEN
        RAISE EXCEPTION 'conversation_owner_cancel_status_invalid' USING ERRCODE='42501';
    END IF;
    RETURN pg_catalog.jsonb_build_object('id',target.id,'status',target.status,
        'last_event_sequence',target.last_event_sequence,'content_available',false);
END;"""
    definition = (f'CREATE FUNCTION {namespace}.mra_conversation_owner_cancel(mra_run bigint) '
                  'RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER '
                  'SET search_path TO pg_catalog, pg_temp AS $mra_owner_cancel$\n'
                  + body + '\n$mra_owner_cancel$;')
    return {'body': body, 'definition': definition,
            'sha256': hashlib.sha256(definition.encode()).hexdigest(),
            'installation_allowed': False, 'production_eligible': False}


def owner_cancel_plan(*, runtime_role, cancel_role, predicate_role, owner_role, schema='public'):
    runtime, cancel, predicate, owner, namespace = map(
        _identifier, (runtime_role, cancel_role, predicate_role, owner_role, schema))
    if len({runtime_role, cancel_role, predicate_role, owner_role}) != 4:
        raise DatabaseRoleError('conversation_owner_cancel_roles_must_be_separate')
    function = owner_cancel_function(schema=schema)
    subject = "NULLIF(pg_catalog.current_setting('mra.owner_status_subject',true),'')::bigint"
    run = "NULLIF(pg_catalog.current_setting('mra.owner_status_run',true),'')::bigint"
    cancellation = "pg_catalog.current_setting('mra.owner_control_action',true)='cancel'"
    predicates = {
        'auth_user': f'id={subject}',
        'identity_identitystate': f'user_id={subject}',
        'identity_managedlocalidentity': f'user_id={subject}',
        'conversation_conversation': f'owner_id={subject}',
        'conversation_conversationrun': f'id={run} AND EXISTS (SELECT 1 '
            f'FROM {namespace}.conversation_conversation c WHERE c.id=conversation_id AND c.owner_id={subject})',
    }
    statements = [f'CREATE ROLE {cancel} NOLOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS '
                  'NOCREATEDB NOCREATEROLE NOREPLICATION;', f'GRANT USAGE ON SCHEMA {namespace} TO {cancel};',
                  f'GRANT EXECUTE ON FUNCTION {namespace}.mra_conversation_owner_status(bigint) TO {cancel};']
    for table, columns in OWNER_CANCEL_COLUMNS.items():
        relation = f'{namespace}.{_identifier(table)}'
        predicate_sql = f'({cancellation}) AND ({predicates[table]})'
        statements.extend([
            f'GRANT SELECT ({",".join(_identifier(column) for column in columns)}) ON {relation} TO {cancel};',
            f'CREATE POLICY mra_owner_cancel_metadata ON {relation} FOR SELECT TO {cancel} USING ({predicate_sql});',
        ])
        if table in OWNER_CANCEL_UPDATES:
            statements.extend([
                f'GRANT UPDATE ({",".join(_identifier(column) for column in OWNER_CANCEL_UPDATES[table])}) '
                    f'ON {relation} TO {cancel};',
                f'CREATE POLICY mra_owner_cancel_update ON {relation} FOR UPDATE TO {cancel} '
                    f'USING ({predicate_sql}) WITH CHECK ({predicate_sql});',
            ])
    event = f'{namespace}.conversation_streamevent'
    event_check = f"({cancellation}) AND run_id={run} AND event_type='cancelled' "
    event_check += "AND payload=pg_catalog.jsonb_build_object('reason','user_cancelled')"
    statements.extend([
        f'GRANT INSERT (run_id,sequence,event_type,payload,created_at) ON {event} TO {cancel};',
        f'CREATE POLICY mra_owner_cancel_event ON {event} FOR INSERT TO {cancel} WITH CHECK ({event_check});',
        # Resolve the actual identity sequence instead of trusting a guessed name.
        f"""DO $mra_owner_cancel_sequence$
DECLARE sequence_name text;
BEGIN
    sequence_name := pg_catalog.pg_get_serial_sequence('{schema}.conversation_streamevent','id');
    IF sequence_name IS NULL THEN RAISE EXCEPTION 'conversation_owner_cancel_sequence_missing'; END IF;
    EXECUTE pg_catalog.format('GRANT USAGE ON SEQUENCE %s TO %I',sequence_name,'{cancel_role}');
END $mra_owner_cancel_sequence$;""",
        function['definition'],
        f'ALTER FUNCTION {namespace}.mra_conversation_owner_cancel(bigint) OWNER TO {cancel};',
        f'REVOKE ALL ON FUNCTION {namespace}.mra_conversation_owner_cancel(bigint) FROM PUBLIC;',
        f'GRANT EXECUTE ON FUNCTION {namespace}.mra_conversation_owner_cancel(bigint) TO {runtime};',
    ])
    source = '\n'.join(statements)+'\n'
    return {**function, 'sql': source, 'sha256': hashlib.sha256(source.encode()).hexdigest(),
            'runtime_role': runtime_role, 'cancel_role': cancel_role, 'predicate_role': predicate_role,
            'owner_role': owner_role, 'schema': schema, 'dependency_rls_verified': False,
            'execution_verified': False, 'quota_settlement_verified': False}


def owner_cancel_run(user, run_id, *, schema='public', using='default'):
    """Cancel one own run using original session claims; never accept a reason or amount."""
    if (not isinstance(user, get_user_model()) or not user.is_active
            or any(type(value) is not int or not 0<value<2**63 for value in (
                user.pk, getattr(user, '_identity_revision', None),
                getattr(user, '_mfa_revision', None), run_id))):
        raise PermissionError('Run not found')
    namespace = _identifier(schema)
    connection = connections[using]
    if connection.vendor != 'postgresql':
        raise PermissionError('Conversation owner cancellation requires PostgreSQL')
    keys = OWNER_STATUS_CONTEXT_KEYS + (OWNER_CANCEL_CONTEXT_KEY,)
    values = [str(user.pk), str(user._identity_revision), str(user._mfa_revision), str(run_id),
              '1' if settings.MCP_RAG_RECOVERY_LOCK else '0', 'cancel']
    with transaction.atomic(using=using):
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_catalog.current_setting(key,true) '
                           'FROM pg_catalog.unnest(%s::text[]) AS key',
                           [list(keys + CONTROL_CONTEXT_KEYS + CONVERSATION_CONTEXT_KEYS + DOCUMENT_CONTEXT_KEYS)])
            if any(row[0] for row in cursor.fetchall()):
                raise PermissionError('Conversation owner cancellation connection has an existing context')
            cursor.execute('SELECT pg_catalog.set_config(key,value,true) '
                           'FROM ROWS FROM (pg_catalog.unnest(%s::text[]), '
                           'pg_catalog.unnest(%s::text[])) AS binding(key,value)', [list(keys), values])
            cursor.execute(f'SELECT {namespace}.mra_conversation_owner_cancel(%s)', [run_id])
            value = cursor.fetchone()[0]
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    raise PermissionError('Run not found') from None
            if (not isinstance(value, dict) or set(value) != {
                    'id', 'status', 'last_event_sequence', 'content_available'}
                    or type(value['id']) is not int or value['id'] != run_id
                    or value['status'] not in {'completed', 'failed', 'cancelled'}
                    or type(value['last_event_sequence']) is not int or value['last_event_sequence']<0
                    or value['content_available'] is not False):
                raise PermissionError('Run not found')
            cursor.execute('SELECT pg_catalog.set_config(key,value,true) '
                           'FROM ROWS FROM (pg_catalog.unnest(%s::text[]), '
                           'pg_catalog.unnest(%s::text[])) AS binding(key,value)',
                           [list(keys), ['']*len(keys)])
        return value
