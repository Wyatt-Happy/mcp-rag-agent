"""Offline mutation invariants for the conversation RLS work in progress.

This does not grant row access, install triggers, or enable a pilot. The
separate INSERT/SELECT/UPDATE policies and constrained retention cleanup must
be completed together before installation outside isolated reviewer proofs.
"""
import hashlib

from operations.database_roles import DatabaseRoleError, _identifier


CONVERSATION_WRITE_TABLES = (
    'conversation_conversation', 'conversation_conversationrun',
    'conversation_conversationmessage', 'conversation_streamevent',
    'conversation_runreplay',
)


def conversation_write_function(*, schema='public'):
    """Generate an invoker trigger with no identity/GUC/maintenance bypass."""
    namespace = _identifier(schema)
    body = """DECLARE
    old_row jsonb;
    new_row jsonb;
    allowed_columns text[];
BEGIN
    IF TG_OP <> 'UPDATE' THEN
        RAISE EXCEPTION 'conversation_asset_delete_denied' USING ERRCODE='42501';
    END IF;
    old_row := pg_catalog.to_jsonb(OLD);
    new_row := pg_catalog.to_jsonb(NEW);
    IF TG_TABLE_NAME = 'conversation_conversation' THEN
        IF (old_row - 'updated_at') IS DISTINCT FROM (new_row - 'updated_at')
            OR NEW.updated_at IS NULL OR NEW.updated_at < OLD.updated_at THEN
            RAISE EXCEPTION 'conversation_parent_immutable' USING ERRCODE='42501';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_TABLE_NAME <> 'conversation_conversationrun' THEN
        RAISE EXCEPTION 'conversation_asset_append_only' USING ERRCODE='42501';
    END IF;

    -- Enumerate every transition. All other columns, including future ones,
    -- are immutable unless explicitly included by the selected transition.
    allowed_columns := ARRAY['last_event_sequence', 'content_retired_at'];
    IF OLD.status = 'queued' AND NEW.status = 'running' THEN
        allowed_columns := allowed_columns || ARRAY['status', 'started_at'];
        IF OLD.started_at IS NOT NULL OR NEW.started_at IS NULL
            OR OLD.content_retired_at IS NOT NULL THEN
            RAISE EXCEPTION 'conversation_start_invalid' USING ERRCODE='42501';
        END IF;
    ELSIF OLD.status IN ('queued', 'running') AND NEW.status IN ('cancelled', 'failed') THEN
        allowed_columns := allowed_columns || ARRAY['status', 'error_code', 'completed_at'];
        IF OLD.completed_at IS NOT NULL OR NEW.completed_at IS NULL
            OR NEW.error_code NOT IN ('cancelled', 'identity_disabled', 'access_revoked',
                'client_disconnected', 'source_deleted', 'budget_unavailable',
                'model_unavailable', 'invalid_model_response', 'generation_failed', 'worker_timeout') THEN
            RAISE EXCEPTION 'conversation_close_invalid' USING ERRCODE='42501';
        END IF;
    ELSIF OLD.status = 'running' AND NEW.status = 'completed' THEN
        allowed_columns := allowed_columns || ARRAY['status', 'answer', 'citations', 'completed_at'];
        IF OLD.source_state NOT IN ('empty', 'bound') OR OLD.content_retired_at IS NOT NULL
            OR NEW.content_retired_at IS NOT NULL OR OLD.completed_at IS NOT NULL
            OR NEW.completed_at IS NULL THEN
            RAISE EXCEPTION 'conversation_complete_invalid' USING ERRCODE='42501';
        END IF;
    ELSIF OLD.status IS DISTINCT FROM NEW.status
        OR OLD.status NOT IN ('queued', 'running', 'completed', 'cancelled', 'failed') THEN
        RAISE EXCEPTION 'conversation_transition_denied' USING ERRCODE='42501';
    END IF;

    IF OLD.source_state = 'pending' AND NEW.source_state IN ('empty', 'bound') THEN
        IF OLD.status <> 'running' OR NEW.status <> 'running'
            OR OLD.content_retired_at IS NOT NULL OR NEW.content_retired_at IS NOT NULL
            OR OLD.source_version_ids IS NOT NULL
            OR OLD.standard_source_contexts IS DISTINCT FROM '{}'::jsonb
            OR OLD.answer IS DISTINCT FROM '' OR OLD.citations IS DISTINCT FROM '[]'::jsonb THEN
            RAISE EXCEPTION 'conversation_source_freeze_invalid' USING ERRCODE='42501';
        END IF;
        IF pg_catalog.jsonb_typeof(NEW.source_version_ids) IS DISTINCT FROM 'array' THEN
            RAISE EXCEPTION 'conversation_source_shape_invalid' USING ERRCODE='42501';
        END IF;
        IF NEW.source_state = 'empty' THEN
            IF NEW.source_version_ids IS DISTINCT FROM '[]'::jsonb
                OR NEW.standard_source_contexts IS DISTINCT FROM '{}'::jsonb THEN
                RAISE EXCEPTION 'conversation_empty_source_invalid' USING ERRCODE='42501';
            END IF;
        ELSE
            IF pg_catalog.jsonb_array_length(NEW.source_version_ids) = 0
                OR EXISTS (SELECT 1 FROM pg_catalog.jsonb_array_elements(NEW.source_version_ids) AS source(value)
                    WHERE pg_catalog.jsonb_typeof(value) <> 'number'
                        OR value::text !~ '^[1-9][0-9]{0,18}$'
                        OR value::numeric > 9223372036854775807)
                OR (SELECT count(*) <> count(DISTINCT value)
                    FROM pg_catalog.jsonb_array_elements(NEW.source_version_ids) AS source(value)) THEN
                RAISE EXCEPTION 'conversation_bound_source_invalid' USING ERRCODE='42501';
            END IF;
        END IF;
        allowed_columns := allowed_columns || ARRAY['source_state', 'source_version_ids', 'standard_source_contexts'];
    END IF;

    IF (old_row - allowed_columns) IS DISTINCT FROM (new_row - allowed_columns) THEN
        RAISE EXCEPTION 'conversation_run_fields_immutable' USING ERRCODE='42501';
    END IF;
    IF NEW.last_event_sequence IS NULL
        OR NEW.last_event_sequence::bigint NOT IN
            (OLD.last_event_sequence::bigint, OLD.last_event_sequence::bigint + 1) THEN
        RAISE EXCEPTION 'conversation_sequence_invalid' USING ERRCODE='42501';
    END IF;
    IF OLD.content_retired_at IS NOT NULL
        AND OLD.content_retired_at IS DISTINCT FROM NEW.content_retired_at THEN
        RAISE EXCEPTION 'conversation_retirement_immutable' USING ERRCODE='42501';
    END IF;
    IF NEW.content_retired_at IS NOT NULL AND NEW.status IN ('queued', 'running') THEN
        RAISE EXCEPTION 'conversation_retirement_requires_close' USING ERRCODE='42501';
    END IF;
    RETURN NEW;
END;"""
    definition = (f'CREATE FUNCTION {namespace}.mra_conversation_write_guard() '
                  'RETURNS trigger LANGUAGE plpgsql VOLATILE SECURITY INVOKER '
                  'SET search_path TO pg_catalog, pg_temp AS $mra_write$\n'
                  + body + '\n$mra_write$;')
    return {'body': body, 'definition': definition,
            'sha256': hashlib.sha256(definition.encode()).hexdigest()}


def conversation_write_plan(*, runtime_role, owner_role, schema='public'):
    """Return review fragments only; no execution or production enable path."""
    runtime, owner, namespace = map(_identifier, (runtime_role, owner_role, schema))
    if runtime_role == owner_role:
        raise DatabaseRoleError('conversation_write_roles_must_be_separate')
    function = conversation_write_function(schema=schema)
    statements = [function['definition'],
                  f'ALTER FUNCTION {namespace}.mra_conversation_write_guard() OWNER TO {owner};',
                  f'REVOKE ALL ON FUNCTION {namespace}.mra_conversation_write_guard() FROM PUBLIC, {runtime};']
    for table in CONVERSATION_WRITE_TABLES:
        relation = f'{namespace}.{_identifier(table)}'
        statements.extend([
            f'CREATE TRIGGER mra_conversation_write_guard BEFORE UPDATE OR DELETE ON {relation} '
            f'FOR EACH ROW EXECUTE FUNCTION {namespace}.mra_conversation_write_guard();',
            f'ALTER TABLE {relation} ENABLE ALWAYS TRIGGER mra_conversation_write_guard;',
            f'REVOKE DELETE, TRUNCATE, TRIGGER, REFERENCES ON {relation} FROM PUBLIC, {runtime};',
        ])
        if table not in CONVERSATION_WRITE_TABLES[:2]:
            statements.append(f'REVOKE UPDATE ON {relation} FROM PUBLIC, {runtime};')
    source = '\n'.join(statements) + '\n'
    return {**function, 'format_version': 1, 'sql': source,
            'sha256': hashlib.sha256(source.encode()).hexdigest(),
            'protected_tables': list(CONVERSATION_WRITE_TABLES),
            'runtime_role': runtime_role, 'owner_role': owner_role, 'schema': schema,
            'installed': False, 'production_eligible': False,
            'installation_allowed': False,
            'remaining_gates': ['exact_role_and_trigger_inspection', 'row_action_rls',
                                'trusted_control_scope', 'constrained_retention_cleanup',
                                'independent_limited_role_proofs']}
