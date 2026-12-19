"""Offline fixed control procedure; installation stays gated on full review.

The trusted backend must authenticate original worker bytes in the same short
transaction before binding mra.control.*. Those assertions are not credentials
against a compromised application DB login. The procedure exposes only a
content-free receipt and never grants worker access to ordinary Run SELECT.
"""
import hashlib

from operations.database_roles import DatabaseRoleError, _identifier
from .control_event_policy import conversation_control_event_function


CONTROL_PROCEDURE_COLUMNS = {
    'conversation_conversationcontroltask': (
        'id', 'run_id', 'service_account_id', 'machine_revision', 'credential_revision',
        'deployment_id', 'scope', 'action', 'reason_code', 'snapshot', 'snapshot_sha256', 'expires_at'),
    'conversation_conversationrun': (
        'id', 'conversation_id', 'status', 'last_event_sequence', 'creation_binding', 'policy_version',
        'source_state', 'source_version_ids', 'started_at', 'completed_at', 'content_retired_at', 'token_budget'),
    'conversation_conversation': ('id', 'owner_id', 'knowledge_base_id'),
    'knowledge_bases_knowledgebase': ('id', 'project_id'),
    'knowledge_bases_project': ('id', 'organization_id'),
    'identity_serviceaccount': ('id', 'revision', 'credential_revision', 'active', 'expires_at', 'scopes'),
    'conversation_streamevent': ('id', 'run_id', 'sequence', 'event_type', 'payload', 'created_at'),
    'operations_quotareservation': (
        'id', 'idempotency_key', 'metric', 'amount', 'actual_amount', 'state', 'bucket_ids', 'settled_at'),
    'operations_quotabucket': ('id', 'metric', 'enabled', 'limit', 'reserved', 'consumed', 'updated_at'),
}


def conversation_control_function(*, schema='public'):
    namespace = _identifier(schema)
    body = fr"""DECLARE
    task record; machine record; target record; previous_receipt record;
    reservation record; bucket record; frozen_quota jsonb; quota_id bigint;
    previous_status text; next_status text; request_digest text; authenticated_until timestamptz;
    key_id text; quota_fault text; receipt_count bigint;
    receipt_id bigint; receipt_payload jsonb; next_sequence bigint;
    bucket_count bigint; quota_actual_amount bigint; quota_pending boolean := false;
    dev_quota_disabled boolean; successful_receipt boolean := false;
BEGIN
    request_digest := pg_catalog.current_setting('mra.control.request_sha256',true);
    key_id := pg_catalog.current_setting('mra.control.key_id',true);
    IF mra_task IS NULL OR pg_catalog.current_setting('mra.control.task_id',true) IS DISTINCT FROM mra_task::text
        OR request_digest IS NULL OR request_digest !~ '^[0-9a-f]{{64}}$'
        OR key_id IS NULL OR key_id !~ '^[A-Za-z0-9_-]{{1,64}}$'
        OR pg_catalog.current_setting('mra.control.authenticated_until',true) IS NULL THEN
        RAISE EXCEPTION 'conversation_control_not_authenticated' USING ERRCODE='42501';
    END IF;
    authenticated_until := pg_catalog.current_setting('mra.control.authenticated_until',true)::timestamptz;
    SELECT id,run_id,service_account_id,machine_revision,credential_revision,deployment_id,
        scope,action,reason_code,snapshot,snapshot_sha256,expires_at INTO task
        FROM {namespace}.conversation_conversationcontroltask WHERE id=mra_task FOR UPDATE;
    IF NOT FOUND OR task.expires_at <= pg_catalog.clock_timestamp()
        OR authenticated_until <= pg_catalog.clock_timestamp() OR authenticated_until > task.expires_at
        OR authenticated_until > pg_catalog.clock_timestamp() + interval '65 seconds'
        OR pg_catalog.current_setting('mra.control.snapshot_sha256',true) IS DISTINCT FROM task.snapshot_sha256
        OR pg_catalog.current_setting('mra.control.deployment_id',true) IS DISTINCT FROM task.deployment_id
        OR task.scope IS DISTINCT FROM 'conversation:run:' || task.run_id::text || ':control'
        OR task.action NOT IN ('cancel','fail','settle') THEN
        RAISE EXCEPTION 'conversation_control_task_invalid' USING ERRCODE='42501';
    END IF;
    dev_quota_disabled := COALESCE(task.snapshot->'quota_required'='false'::jsonb
        AND task.snapshot->'dev_quota_disabled'='true'::jsonb
        AND pg_catalog.current_setting('mra.control.dev_quota_disabled',true)='1'
        AND NOT EXISTS (SELECT 1 FROM {namespace}.operations_quotabucket
            WHERE metric IN ('model_tokens','qa_concurrency'))
        AND NOT EXISTS (SELECT 1 FROM {namespace}.operations_quotareservation
            WHERE idempotency_key IN ('conversation:run:' || task.run_id::text || ':generation:1:model_tokens',
                'conversation:run:' || task.run_id::text || ':generation:1:qa_concurrency')),false);
    SELECT id,revision,credential_revision,active,expires_at,scopes INTO machine
        FROM {namespace}.identity_serviceaccount WHERE id=task.service_account_id FOR UPDATE;
    IF NOT FOUND OR NOT machine.active OR machine.expires_at <= pg_catalog.clock_timestamp()
        OR machine.revision IS DISTINCT FROM task.machine_revision
        OR machine.credential_revision IS DISTINCT FROM task.credential_revision
        OR pg_catalog.jsonb_typeof(machine.scopes) IS DISTINCT FROM 'array'
        OR NOT machine.scopes @> pg_catalog.jsonb_build_array(task.scope) THEN
        RAISE EXCEPTION 'conversation_control_machine_changed' USING ERRCODE='42501';
    END IF;
    SELECT r.id,r.conversation_id,r.status,r.last_event_sequence,r.started_at,r.token_budget,
        r.creation_binding,r.policy_version,r.source_state,r.source_version_ids,r.content_retired_at,
        c.owner_id,c.knowledge_base_id,k.project_id,p.organization_id INTO target
        FROM {namespace}.conversation_conversationrun r
        JOIN {namespace}.conversation_conversation c ON c.id=r.conversation_id
        JOIN {namespace}.knowledge_bases_knowledgebase k ON k.id=c.knowledge_base_id
        JOIN {namespace}.knowledge_bases_project p ON p.id=k.project_id
        WHERE r.id=task.run_id FOR UPDATE OF r;
    IF NOT FOUND OR task.snapshot->'run_id' IS DISTINCT FROM pg_catalog.to_jsonb(target.id)
        OR task.snapshot->'conversation_id' IS DISTINCT FROM pg_catalog.to_jsonb(target.conversation_id)
        OR task.snapshot->'subject_id' IS DISTINCT FROM pg_catalog.to_jsonb(target.owner_id)
        OR task.snapshot->'knowledge_base_id' IS DISTINCT FROM pg_catalog.to_jsonb(target.knowledge_base_id)
        OR task.snapshot->'project_id' IS DISTINCT FROM pg_catalog.to_jsonb(target.project_id)
        OR task.snapshot->'organization_id' IS DISTINCT FROM pg_catalog.to_jsonb(target.organization_id) THEN
        RAISE EXCEPTION 'conversation_control_parent_changed' USING ERRCODE='42501';
    END IF;
    IF task.snapshot->'creation_binding_missing'='true'::jsonb THEN
        IF task.snapshot->'historical_control_approved' IS DISTINCT FROM 'true'::jsonb
            OR target.creation_binding IS DISTINCT FROM '{{}}'::jsonb THEN
            RAISE EXCEPTION 'conversation_control_historical_proof_invalid' USING ERRCODE='42501';
        END IF;
    ELSE
        IF pg_catalog.jsonb_typeof(target.creation_binding) IS DISTINCT FROM 'object' THEN
            RAISE EXCEPTION 'conversation_control_creation_changed' USING ERRCODE='42501';
        END IF;
        IF (SELECT count(*) FROM pg_catalog.jsonb_each(target.creation_binding))<>7
            OR EXISTS (SELECT 1 FROM pg_catalog.jsonb_each(target.creation_binding) AS item(key,value)
                WHERE key<>ALL(ARRAY['subject_id','identity_revision','mfa_revision','organization_id',
                    'project_id','knowledge_base_id','policy_version'])
                    OR pg_catalog.jsonb_typeof(value)<>'number' OR value::text !~ '^[1-9][0-9]{{0,18}}$'
                    OR value::numeric>9223372036854775807)
            OR task.snapshot->>'creation_binding_sha256' IS DISTINCT FROM
                (SELECT pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(
                    '{{' || pg_catalog.string_agg(pg_catalog.to_jsonb(key)::text || ':' || value::text,
                        ',' ORDER BY key COLLATE "C") || '}}','UTF8')),'hex')
                    FROM pg_catalog.jsonb_each(target.creation_binding) AS item(key,value))
            OR target.creation_binding->'policy_version' IS DISTINCT FROM pg_catalog.to_jsonb(target.policy_version) THEN
            RAISE EXCEPTION 'conversation_control_creation_changed' USING ERRCODE='42501';
        END IF;
    END IF;
    IF task.snapshot->>'source_state' IS DISTINCT FROM target.source_state
        OR task.snapshot->>'source_version_ids_sha256' IS DISTINCT FROM
            pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(CASE WHEN target.source_version_ids IS NULL
                THEN 'null' ELSE pg_catalog.replace(target.source_version_ids::text,' ','') END,'UTF8')),'hex') THEN
        RAISE EXCEPTION 'conversation_control_sources_changed' USING ERRCODE='42501';
    END IF;
    -- Never fetch question/answer/citations, even when the owner is disabled.
    SELECT id,payload INTO previous_receipt FROM {namespace}.conversation_streamevent
        WHERE run_id=task.run_id AND event_type='control_receipt'
        AND payload->>'task_id'=mra_task::text ORDER BY sequence DESC LIMIT 1;
    IF FOUND AND (
        pg_catalog.jsonb_typeof(previous_receipt.payload) IS DISTINCT FROM 'object'
        OR previous_receipt.payload - ARRAY['format_version','task_id','subject_id','service_account_id',
            'machine_revision','credential_revision','deployment_id','run_id','action','reason_code',
            'previous_status','status','quota_pending','request_sha256','key_id','snapshot_sha256','at']
            IS DISTINCT FROM '{{}}'::jsonb
        OR previous_receipt.payload->'format_version' IS DISTINCT FROM '1'::jsonb
        OR previous_receipt.payload->'subject_id' IS DISTINCT FROM pg_catalog.to_jsonb(target.owner_id)
        OR previous_receipt.payload->'service_account_id' IS DISTINCT FROM pg_catalog.to_jsonb(task.service_account_id)
        OR previous_receipt.payload->'machine_revision' IS DISTINCT FROM pg_catalog.to_jsonb(task.machine_revision)
        OR previous_receipt.payload->'credential_revision' IS DISTINCT FROM pg_catalog.to_jsonb(task.credential_revision)
        OR previous_receipt.payload->'run_id' IS DISTINCT FROM pg_catalog.to_jsonb(task.run_id)
        OR previous_receipt.payload->>'deployment_id' IS DISTINCT FROM task.deployment_id
        OR previous_receipt.payload->>'action' IS DISTINCT FROM task.action
        OR previous_receipt.payload->>'reason_code' IS DISTINCT FROM task.reason_code
        OR previous_receipt.payload->>'snapshot_sha256' IS DISTINCT FROM task.snapshot_sha256
        OR COALESCE(previous_receipt.payload->>'key_id','') !~ '^[A-Za-z0-9_-]{{1,64}}$'
        OR COALESCE(previous_receipt.payload->>'previous_status','') NOT IN
            ('queued','running','completed','cancelled','failed')
        OR COALESCE(previous_receipt.payload->>'status','') NOT IN ('completed','cancelled','failed')
        OR pg_catalog.jsonb_typeof(previous_receipt.payload->'quota_pending') IS DISTINCT FROM 'boolean'
        OR COALESCE(previous_receipt.payload->>'request_sha256','') !~ '^[0-9a-f]{{64}}$'
        OR COALESCE(previous_receipt.payload->>'at','') !~
            '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}T[0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}(\.[0-9]{{1,6}})?\+00:00$') THEN
        RAISE EXCEPTION 'conversation_control_receipt_invalid' USING ERRCODE='42501';
    END IF;
    IF FOUND AND previous_receipt.payload->'quota_pending'='false'::jsonb THEN
        successful_receipt := true;
        IF target.status IS DISTINCT FROM previous_receipt.payload->>'status'
            OR target.status NOT IN ('completed','cancelled','failed')
            OR NOT dev_quota_disabled AND (SELECT count(*) FROM {namespace}.operations_quotareservation
                WHERE idempotency_key IN ('conversation:run:' || task.run_id::text || ':generation:1:model_tokens',
                    'conversation:run:' || task.run_id::text || ':generation:1:qa_concurrency'))<>2
            OR EXISTS (SELECT 1 FROM {namespace}.operations_quotareservation
                WHERE idempotency_key IN ('conversation:run:' || task.run_id::text || ':generation:1:model_tokens',
                    'conversation:run:' || task.run_id::text || ':generation:1:qa_concurrency')
                AND state NOT IN ('settled','released')) THEN
            RAISE EXCEPTION 'conversation_control_completed_receipt_inconsistent' USING ERRCODE='42501';
        END IF;
    END IF;
    SELECT count(*) INTO receipt_count FROM {namespace}.conversation_streamevent
        WHERE run_id=task.run_id AND event_type='control_receipt' AND payload->>'task_id'=mra_task::text;
    IF receipt_count>=3 THEN
        IF previous_receipt.id IS NULL OR target.status IS DISTINCT FROM previous_receipt.payload->>'status' THEN
            RAISE EXCEPTION 'conversation_control_retry_receipt_inconsistent' USING ERRCODE='42501';
        END IF;
    END IF;
    previous_status := target.status;
    next_status := target.status;
    IF target.status IN ('queued','running') THEN
        IF task.action='settle' OR task.snapshot->>'expected_status' IS DISTINCT FROM target.status
            OR task.snapshot->'expected_event_sequence' IS DISTINCT FROM pg_catalog.to_jsonb(target.last_event_sequence)
            OR previous_receipt.id IS NOT NULL THEN
            RAISE EXCEPTION 'conversation_control_concurrent_change' USING ERRCODE='42501';
        END IF;
        IF task.action='cancel' AND task.reason_code IN
            ('cancelled','identity_disabled','access_revoked','client_disconnected','source_deleted') THEN
            next_status := 'cancelled';
        ELSIF task.action='fail' AND task.reason_code IN
            ('budget_unavailable','model_unavailable','invalid_model_response','generation_failed','worker_timeout') THEN
            next_status := 'failed';
        ELSE
            RAISE EXCEPTION 'conversation_control_reason_invalid' USING ERRCODE='42501';
        END IF;
        UPDATE {namespace}.conversation_conversationrun SET status=next_status,error_code=task.reason_code,
            completed_at=pg_catalog.clock_timestamp() WHERE id=task.run_id;
        next_sequence := target.last_event_sequence::bigint + 1;
        INSERT INTO {namespace}.conversation_streamevent(run_id,sequence,event_type,payload,created_at)
            VALUES(task.run_id,next_sequence,CASE WHEN next_status='cancelled' THEN 'cancelled' ELSE 'error' END,
                CASE WHEN next_status='cancelled' THEN pg_catalog.jsonb_build_object('reason',task.reason_code)
                    ELSE pg_catalog.jsonb_build_object('code',task.reason_code) END,pg_catalog.clock_timestamp());
        UPDATE {namespace}.conversation_conversationrun SET last_event_sequence=next_sequence WHERE id=task.run_id;
        target.last_event_sequence := next_sequence;
    ELSIF target.status NOT IN ('completed','cancelled','failed') THEN
        RAISE EXCEPTION 'conversation_control_status_invalid' USING ERRCODE='42501';
    END IF;

    -- Quota validation failures roll back only the accounting subtransaction;
    -- durable terminal status and a retry receipt survive. Other SQL/audit
    -- faults propagate, rather than reporting a successful security action.
    BEGIN
        IF pg_catalog.jsonb_typeof(task.snapshot->'quota_reservations') IS DISTINCT FROM 'array'
            OR pg_catalog.jsonb_array_length(task.snapshot->'quota_reservations') > 2 THEN
            RAISE EXCEPTION 'conversation_control_quota_invalid' USING ERRCODE='BSQ01';
        END IF;
        IF NOT dev_quota_disabled AND (pg_catalog.jsonb_array_length(task.snapshot->'quota_reservations')<>2
                OR (SELECT count(DISTINCT value->>'metric') FROM pg_catalog.jsonb_array_elements(
                    task.snapshot->'quota_reservations') AS item(value)
                    WHERE value->>'metric' IN ('model_tokens','qa_concurrency'))<>2
                OR (SELECT count(*) FROM {namespace}.operations_quotareservation
                    WHERE idempotency_key IN ('conversation:run:' || task.run_id::text || ':generation:1:model_tokens',
                        'conversation:run:' || task.run_id::text || ':generation:1:qa_concurrency'))<>2) THEN
            RAISE EXCEPTION 'conversation_control_quota_missing' USING ERRCODE='BSQ01';
        END IF;
        IF (SELECT count(*) FROM {namespace}.operations_quotareservation
                WHERE idempotency_key IN ('conversation:run:' || task.run_id::text || ':generation:1:model_tokens',
                    'conversation:run:' || task.run_id::text || ':generation:1:qa_concurrency'))
            <> pg_catalog.jsonb_array_length(task.snapshot->'quota_reservations') THEN
            RAISE EXCEPTION 'conversation_control_quota_inventory_changed' USING ERRCODE='BSQ01';
        END IF;
        FOR frozen_quota IN SELECT value FROM pg_catalog.jsonb_array_elements(task.snapshot->'quota_reservations') LOOP
            quota_id := (frozen_quota->>'id')::bigint;
            SELECT q.id,q.idempotency_key,q.metric,q.amount,q.actual_amount,q.state,q.bucket_ids INTO reservation
                FROM {namespace}.operations_quotareservation q WHERE q.id=quota_id FOR UPDATE;
            IF NOT FOUND OR reservation.metric NOT IN ('model_tokens','qa_concurrency')
                OR reservation.idempotency_key IS DISTINCT FROM 'conversation:run:' || task.run_id::text
                    || ':generation:1:' || reservation.metric
                OR frozen_quota->'idempotency_key' IS DISTINCT FROM pg_catalog.to_jsonb(reservation.idempotency_key)
                OR frozen_quota->'metric' IS DISTINCT FROM pg_catalog.to_jsonb(reservation.metric)
                OR frozen_quota->'amount' IS DISTINCT FROM pg_catalog.to_jsonb(reservation.amount)
                OR frozen_quota->'bucket_ids' IS DISTINCT FROM reservation.bucket_ids
                OR reservation.amount IS DISTINCT FROM
                    (CASE WHEN reservation.metric='model_tokens' THEN target.token_budget::bigint ELSE 1::bigint END) THEN
                RAISE EXCEPTION 'conversation_control_quota_changed' USING ERRCODE='BSQ01';
            END IF;
            quota_actual_amount := CASE WHEN reservation.metric='model_tokens'
                AND (target.started_at IS NOT NULL OR next_status='completed') THEN reservation.amount ELSE 0 END;
            IF reservation.state IN ('settled','released') THEN
                IF reservation.actual_amount IS DISTINCT FROM quota_actual_amount
                    OR reservation.state IS DISTINCT FROM
                        (CASE WHEN quota_actual_amount=0 THEN 'released' ELSE 'settled' END) THEN
                    RAISE EXCEPTION 'conversation_control_quota_changed' USING ERRCODE='BSQ01';
                END IF;
                CONTINUE;
            END IF;
            IF reservation.state<>'reserved'
                OR pg_catalog.jsonb_typeof(reservation.bucket_ids) IS DISTINCT FROM 'array'
                OR pg_catalog.jsonb_array_length(reservation.bucket_ids)=0
                OR EXISTS (SELECT 1 FROM pg_catalog.jsonb_array_elements(reservation.bucket_ids) AS item(value)
                    WHERE pg_catalog.jsonb_typeof(value)<>'number' OR value::text !~ '^[1-9][0-9]{{0,18}}$'
                        OR value::numeric>9223372036854775807)
                OR (SELECT count(*)<>count(DISTINCT value)
                    FROM pg_catalog.jsonb_array_elements(reservation.bucket_ids) AS item(value)) THEN
                RAISE EXCEPTION 'conversation_control_quota_unavailable' USING ERRCODE='BSQ01';
            END IF;
            bucket_count := 0;
            FOR bucket IN SELECT id,metric,enabled,reserved,consumed,"limit"
                FROM {namespace}.operations_quotabucket WHERE id IN
                    (SELECT value::bigint FROM pg_catalog.jsonb_array_elements_text(reservation.bucket_ids) AS item(value))
                ORDER BY id FOR UPDATE LOOP
                bucket_count := bucket_count+1;
                IF bucket.metric<>reservation.metric OR NOT bucket.enabled OR bucket.reserved<reservation.amount
                    OR bucket.consumed+quota_actual_amount>bucket."limit" THEN
                    RAISE EXCEPTION 'conversation_control_quota_unavailable' USING ERRCODE='BSQ01';
                END IF;
                UPDATE {namespace}.operations_quotabucket SET reserved=reserved-reservation.amount,
                    consumed=consumed+quota_actual_amount,updated_at=pg_catalog.clock_timestamp() WHERE id=bucket.id;
            END LOOP;
            IF bucket_count<>pg_catalog.jsonb_array_length(reservation.bucket_ids) THEN
                RAISE EXCEPTION 'conversation_control_quota_unavailable' USING ERRCODE='BSQ01';
            END IF;
            UPDATE {namespace}.operations_quotareservation SET
                state=CASE WHEN quota_actual_amount=0 THEN 'released' ELSE 'settled' END,
                actual_amount=quota_actual_amount,settled_at=pg_catalog.clock_timestamp() WHERE id=reservation.id;
        END LOOP;
    EXCEPTION WHEN SQLSTATE 'BSQ01' THEN
        GET STACKED DIAGNOSTICS quota_fault = MESSAGE_TEXT;
        IF quota_fault NOT IN ('conversation_control_quota_invalid','conversation_control_quota_missing',
            'conversation_control_quota_inventory_changed','conversation_control_quota_changed',
            'conversation_control_quota_unavailable') THEN RAISE; END IF;
        quota_pending := true;
    END;
    IF successful_receipt THEN
        IF quota_pending THEN
            RAISE EXCEPTION 'conversation_control_completed_receipt_inconsistent' USING ERRCODE='42501';
        END IF;
        RETURN previous_receipt.payload || pg_catalog.jsonb_build_object('receipt_event_id',previous_receipt.id);
    END IF;
    -- Bound duplicate pending receipts, not recovery. Accounting above must
    -- still run so a repaired bucket can produce the final immutable receipt.
    IF quota_pending AND receipt_count>=3 THEN
        RETURN previous_receipt.payload || pg_catalog.jsonb_build_object('receipt_event_id',previous_receipt.id,
            'retry_exhausted',true);
    END IF;
    receipt_payload := pg_catalog.jsonb_build_object('format_version',1,'task_id',mra_task::text,
        'subject_id',target.owner_id,'service_account_id',task.service_account_id,
        'machine_revision',task.machine_revision,'credential_revision',task.credential_revision,
        'deployment_id',task.deployment_id,'run_id',task.run_id,'action',task.action,
        'key_id',key_id,'snapshot_sha256',task.snapshot_sha256,
        'reason_code',task.reason_code,'previous_status',previous_status,'status',next_status,
        'quota_pending',quota_pending,'request_sha256',request_digest,'at',pg_catalog.clock_timestamp());
    next_sequence := target.last_event_sequence::bigint+1;
    INSERT INTO {namespace}.conversation_streamevent(run_id,sequence,event_type,payload,created_at)
        VALUES(task.run_id,next_sequence,'control_receipt',receipt_payload,pg_catalog.clock_timestamp())
        RETURNING id INTO receipt_id;
    UPDATE {namespace}.conversation_conversationrun SET last_event_sequence=next_sequence WHERE id=task.run_id;
    RETURN receipt_payload || pg_catalog.jsonb_build_object('receipt_event_id',receipt_id);
END;"""
    definition = (f'CREATE FUNCTION {namespace}.mra_conversation_control(mra_task uuid) '
                  'RETURNS jsonb LANGUAGE plpgsql VOLATILE SECURITY DEFINER '
                  "SET search_path TO pg_catalog, pg_temp SET timezone TO 'UTC' AS $mra_control$\n"
                  + body + '\n$mra_control$;')
    return {'body': body, 'definition': definition,
            'sha256': hashlib.sha256(definition.encode()).hexdigest()}


def conversation_control_plan(*, runtime_role, control_role, owner_role, schema='public'):
    runtime, control, owner, namespace = map(_identifier, (runtime_role, control_role, owner_role, schema))
    if len({runtime_role, control_role, owner_role}) != 3:
        raise DatabaseRoleError('conversation_control_roles_must_be_separate')
    function = conversation_control_function(schema=schema)
    event_guard = conversation_control_event_function(control_role=control_role, schema=schema)
    statements = [f'CREATE ROLE {control} NOLOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS '
                  'NOCREATEDB NOCREATEROLE NOREPLICATION;', f'GRANT USAGE ON SCHEMA {namespace} TO {control};']
    for table, columns in CONTROL_PROCEDURE_COLUMNS.items():
        statements.append(f'GRANT SELECT ({",".join(_identifier(column) for column in columns)}) '
                          f'ON {namespace}.{_identifier(table)} TO {control};')
    for table, columns in {
            # PostgreSQL row locking needs UPDATE privilege on at least one
            # column. These keys are never changed by the fixed procedure;
            # Task UPDATE is also rejected by the append-only row trigger.
            'conversation_conversationcontroltask': ('id',),
            'identity_serviceaccount': ('id',),
            'conversation_conversationrun': ('status', 'error_code', 'completed_at', 'last_event_sequence'),
            'operations_quotareservation': ('state', 'actual_amount', 'settled_at'),
            'operations_quotabucket': ('reserved', 'consumed', 'updated_at')}.items():
        statements.append(f'GRANT UPDATE ({",".join(_identifier(column) for column in columns)}) '
                          f'ON {namespace}.{_identifier(table)} TO {control};')
    statements.extend([
        event_guard['definition'],
        f'ALTER FUNCTION {namespace}.mra_conversation_control_event_guard() OWNER TO {owner};',
        f'REVOKE ALL ON FUNCTION {namespace}.mra_conversation_control_event_guard() FROM PUBLIC, {runtime}, {control};',
        f'CREATE TRIGGER mra_conversation_control_event_guard BEFORE INSERT '
        f'ON {namespace}.conversation_streamevent FOR EACH ROW '
        f'EXECUTE FUNCTION {namespace}.mra_conversation_control_event_guard();',
        f'ALTER TABLE {namespace}.conversation_streamevent ENABLE ALWAYS TRIGGER mra_conversation_control_event_guard;',
        f'CREATE TRIGGER mra_conversation_write_guard BEFORE UPDATE OR DELETE '
        f'ON {namespace}.conversation_conversationcontroltask FOR EACH ROW '
        f'EXECUTE FUNCTION {namespace}.mra_conversation_write_guard();',
        f'ALTER TABLE {namespace}.conversation_conversationcontroltask '
        'ENABLE ALWAYS TRIGGER mra_conversation_write_guard;',
        f'GRANT INSERT (run_id,sequence,event_type,payload,created_at) '
        f'ON {namespace}.conversation_streamevent TO {control};',
        f"""DO $mra_sequence$
DECLARE sequence_oid regclass;
BEGIN
    sequence_oid := pg_catalog.pg_get_serial_sequence('{namespace}.conversation_streamevent','id')::regclass;
    IF sequence_oid IS NULL OR NOT EXISTS (SELECT 1 FROM pg_catalog.pg_class s
        JOIN pg_catalog.pg_namespace n ON n.oid=s.relnamespace
        WHERE s.oid=sequence_oid AND s.relkind='S' AND n.nspname='{schema}'
        AND s.relowner=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname='{owner_role}')) THEN
        RAISE EXCEPTION 'conversation_control_sequence_binding_invalid';
    END IF;
    EXECUTE pg_catalog.format('GRANT USAGE ON SEQUENCE %s TO %I',sequence_oid,'{control_role}');
END $mra_sequence$;""",
        function['definition'], f'ALTER FUNCTION {namespace}.mra_conversation_control(uuid) OWNER TO {control};',
        f'REVOKE ALL ON FUNCTION {namespace}.mra_conversation_control(uuid) FROM PUBLIC;',
        f'GRANT EXECUTE ON FUNCTION {namespace}.mra_conversation_control(uuid) TO {runtime};',
    ])
    source = '\n'.join(statements)+'\n'
    return {**function, 'sql': source, 'sha256': hashlib.sha256(source.encode()).hexdigest(),
            'runtime_role': runtime_role, 'control_role': control_role, 'owner_role': owner_role,
            'schema': schema, 'installed': False, 'installation_allowed': False, 'production_eligible': False,
            'remaining_gates': ['authenticated_transaction_binding_and_current_provenance',
                                'exact_control_definer_and_role_inspection', 'rls_for_control_dependencies',
                                'exact_stream_event_sequence_usage_binding', 'task_and_receipt_immutability',
                                'independent_control_and_retry_proofs', 'constrained_retention_cleanup']}
