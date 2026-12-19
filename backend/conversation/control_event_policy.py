"""Invoker INSERT guard separating machine control receipts from human events."""
import hashlib

from operations.database_roles import _identifier


def conversation_control_event_function(*, control_role, schema='public'):
    namespace = _identifier(schema)
    _identifier(control_role)
    body = f"""BEGIN
    IF NEW.event_type IS DISTINCT FROM 'control_receipt' THEN RETURN NEW; END IF;
    IF current_user IS DISTINCT FROM '{control_role}'
        OR pg_catalog.jsonb_typeof(NEW.payload) IS DISTINCT FROM 'object'
        OR NEW.payload - ARRAY['format_version','task_id','subject_id','service_account_id',
            'machine_revision','credential_revision','deployment_id','key_id','snapshot_sha256',
            'run_id','action','reason_code','previous_status','status','quota_pending','request_sha256','at']
            IS DISTINCT FROM '{{}}'::jsonb
        OR NEW.payload->'format_version' IS DISTINCT FROM '1'::jsonb
        OR NEW.payload->>'task_id' IS DISTINCT FROM pg_catalog.current_setting('mra.control.task_id',true)
        OR NEW.payload->>'key_id' IS DISTINCT FROM pg_catalog.current_setting('mra.control.key_id',true)
        OR NEW.payload->>'snapshot_sha256' IS DISTINCT FROM pg_catalog.current_setting('mra.control.snapshot_sha256',true)
        OR NEW.payload->>'request_sha256' IS DISTINCT FROM pg_catalog.current_setting('mra.control.request_sha256',true)
        OR NEW.payload->>'deployment_id' IS DISTINCT FROM pg_catalog.current_setting('mra.control.deployment_id',true)
        OR pg_catalog.current_setting('mra.control.task_id',true) IS NULL
        OR pg_catalog.current_setting('mra.control.key_id',true) IS NULL
        OR pg_catalog.current_setting('mra.control.snapshot_sha256',true) IS NULL
        OR pg_catalog.current_setting('mra.control.request_sha256',true) IS NULL
        OR pg_catalog.current_setting('mra.control.deployment_id',true) IS NULL
        OR pg_catalog.jsonb_typeof(NEW.payload->'quota_pending') IS DISTINCT FROM 'boolean'
        OR NEW.payload->'run_id' IS DISTINCT FROM pg_catalog.to_jsonb(NEW.run_id)
        OR COALESCE(NEW.payload->>'status','') NOT IN ('completed','failed','cancelled')
        OR COALESCE(NEW.payload->>'previous_status','') NOT IN ('queued','running','completed','failed','cancelled')
        OR COALESCE(NEW.payload->>'action','') NOT IN ('cancel','fail','settle') THEN
        RAISE EXCEPTION 'conversation_control_receipt_insert_denied' USING ERRCODE='42501';
    END IF;
    RETURN NEW;
END;"""
    definition = (f'CREATE FUNCTION {namespace}.mra_conversation_control_event_guard() '
                  'RETURNS trigger LANGUAGE plpgsql VOLATILE SECURITY INVOKER '
                  'SET search_path TO pg_catalog, pg_temp AS $mra_receipt$\n'
                  + body + '\n$mra_receipt$;')
    return {'body': body, 'definition': definition,
            'sha256': hashlib.sha256(definition.encode()).hexdigest(),
            'installed': False, 'installation_allowed': False, 'production_eligible': False}
