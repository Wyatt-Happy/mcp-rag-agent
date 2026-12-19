"""Immutable deletion approval generations; no role, RLS or worker installation."""
import hashlib

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


APPROVAL_ENCODING = 'mra-deletion-reason-v1'
BINDING_COLUMNS = (
    'version_id', 'requested_by_id', 'identity_revision', 'mfa_revision',
    'requested_revision', 'policy_version', 'source_key', 'source_sha256',
    'source_size', 'requested_at', 'reason',
)


def migrate_current_snapshots(apps, schema_editor):
    using = schema_editor.connection.alias
    deletions = apps.get_model('documents', 'DocumentDeletion')
    approvals = apps.get_model('documents', 'DocumentDeletionApproval')
    registered_at = django.utils.timezone.now()
    for operation in deletions.objects.using(using).order_by('pk').iterator():
        prefix = f'{APPROVAL_ENCODING}:{operation.pk}:{operation.requested_revision}:reason:'
        approvals.objects.using(using).create(
            deletion_id=operation.pk, version_id=operation.version_id,
            requested_revision=operation.requested_revision, actor_id=operation.requested_by_id,
            identity_revision=operation.identity_revision, mfa_revision=None,
            policy_version=operation.policy_version, source_key=operation.source_key,
            source_sha256=operation.source_sha256, source_size=operation.source_size,
            requested_at=operation.requested_at, registered_at=registered_at,
            origin='migration_snapshot', previous_revision=None, continue_retirement_id=None,
            reason_encoding=APPROVAL_ENCODING,
            reason_sha256=hashlib.sha256(prefix.encode('ascii') + operation.reason.encode('utf-8')).hexdigest(),
        )


def refuse_protected_reverse(apps, schema_editor):
    history = apps.get_model('documents', 'DocumentDeletionApproval').objects.using(
        schema_editor.connection.alias)
    if history.filter(models.Q(origin='authenticated') | models.Q(continue_retirement__isnull=False)).exists():
        raise RuntimeError('Cannot remove authenticated deletion approval truth')


def approval_guard_sql():
    binding = 'ARRAY[' + ','.join("'" + name + "'" for name in BINDING_COLUMNS) + ']'
    return """CREATE FUNCTION mra_deletion_approval_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path TO pg_catalog, pg_temp AS $approval$
    DECLARE
        claims bigint[] := ARRAY[]::bigint[];
        field_name text; raw text; deadline timestamptz;
        operation record; source record; approval record; previous_revision bigint;
        receipt_count bigint; receipt_id bigint; cleanup_owner oid;
        valid_identity boolean; target_deletion bigint;
        controls text[] := ARRAY['version_id','request_revision','actor_id','policy_version'];
        binding_columns text[] := """ + binding + """;
    BEGIN
        IF TG_TABLE_NAME='documents_documentdeletionapproval' THEN
            IF TG_OP<>'INSERT' THEN
                RAISE EXCEPTION 'deletion_approval_history_immutable' USING ERRCODE='42501';
            END IF;
        ELSIF TG_TABLE_NAME='documents_documentdeletion' THEN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'deletion_approval_request_delete_denied' USING ERRCODE='42501';
            END IF;
            IF TG_OP='UPDATE' THEN
                IF NEW.id IS DISTINCT FROM OLD.id THEN
                    RAISE EXCEPTION 'deletion_approval_request_identity_changed' USING ERRCODE='42501';
                END IF;
                -- Control-state changes alone are handled by the worker contract.
                IF NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_each(pg_catalog.to_jsonb(NEW)) n
                    JOIN pg_catalog.jsonb_each(pg_catalog.to_jsonb(OLD)) o USING(key)
                    WHERE n.key=ANY(binding_columns) AND n.value IS DISTINCT FROM o.value) THEN
                    RETURN NEW;
                END IF;
                IF OLD.status='core_purged' OR NEW.requested_revision<=OLD.requested_revision
                    OR NEW.version_id IS DISTINCT FROM OLD.version_id
                    OR NEW.source_key IS DISTINCT FROM OLD.source_key
                    OR NEW.source_sha256 IS DISTINCT FROM OLD.source_sha256
                    OR NEW.source_size IS DISTINCT FROM OLD.source_size
                    OR NEW.requested_at IS DISTINCT FROM OLD.requested_at
                    OR NEW.status IS DISTINCT FROM 'pending' THEN
                    RAISE EXCEPTION 'deletion_approval_transition_invalid' USING ERRCODE='42501';
                END IF;
                EXECUTE pg_catalog.format('SELECT EXISTS(SELECT 1 FROM %I.documents_documentdeletionapproval '
                    'WHERE deletion_id=$1 AND requested_revision=$2 AND version_id=$3 AND actor_id=$4 '
                    'AND identity_revision=$5 AND (origin=''migration_snapshot'' AND mfa_revision IS NULL '
                    'OR origin=''authenticated'' AND mfa_revision IS NOT DISTINCT FROM $6) AND policy_version=$7 '
                    'AND source_key=$8 AND source_sha256=$9 AND source_size=$10 AND requested_at=$11 '
                    'AND reason_encoding=''mra-deletion-reason-v1'' '
                    'AND reason_sha256=pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to('
                        '''mra-deletion-reason-v1:'' || $1::text || '':'' || $2::text || '':reason:'' || $12,''UTF8'')),''hex''))',
                    TG_TABLE_SCHEMA) INTO valid_identity USING OLD.id,OLD.requested_revision,OLD.version_id,
                        OLD.requested_by_id,OLD.identity_revision,OLD.mfa_revision,OLD.policy_version,
                        OLD.source_key,OLD.source_sha256,OLD.source_size,OLD.requested_at,OLD.reason;
                IF NOT valid_identity THEN
                    RAISE EXCEPTION 'deletion_approval_previous_generation_missing' USING ERRCODE='42501';
                END IF;
            ELSIF NEW.status IS DISTINCT FROM 'pending' THEN
                RAISE EXCEPTION 'deletion_approval_transition_invalid' USING ERRCODE='42501';
            END IF;
        ELSIF TG_TABLE_NAME='documents_documentevent' THEN
            IF TG_OP='DELETE' THEN
                IF OLD.event_type='document.version.delete_core' THEN
                    RAISE EXCEPTION 'deletion_approval_notification_delete_denied' USING ERRCODE='42501';
                END IF;
                RETURN OLD;
            END IF;
            IF NEW.event_type<>'document.version.delete_core'
                AND (TG_OP='INSERT' OR OLD.event_type<>'document.version.delete_core') THEN
                RETURN NEW;
            END IF;
            FOREACH field_name IN ARRAY controls LOOP
                raw := NEW.payload->>field_name;
                IF pg_catalog.jsonb_typeof(NEW.payload->field_name) IS DISTINCT FROM 'number'
                    OR COALESCE(raw,'') !~ '^[1-9][0-9]{0,18}$' THEN
                    RAISE EXCEPTION 'deletion_approval_notification_integer_invalid' USING ERRCODE='42501';
                END IF;
                IF raw::numeric>9223372036854775807 THEN
                    RAISE EXCEPTION 'deletion_approval_notification_integer_invalid' USING ERRCODE='42501';
                END IF;
            END LOOP;
            IF TG_OP='UPDATE' THEN
                IF NEW.id IS DISTINCT FROM OLD.id OR NEW.version_id IS DISTINCT FROM OLD.version_id
                    OR NEW.event_type IS DISTINCT FROM OLD.event_type OR NEW.event_key IS DISTINCT FROM OLD.event_key THEN
                    RAISE EXCEPTION 'deletion_approval_notification_identity_changed' USING ERRCODE='42501';
                END IF;
                IF NEW.payload IS NOT DISTINCT FROM OLD.payload THEN
                    RETURN NEW;
                END IF;
                SELECT p.proowner INTO cleanup_owner FROM pg_catalog.pg_proc p
                    JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
                    WHERE n.nspname=TG_TABLE_SCHEMA AND p.proname='mra_standard_proof_retire'
                        AND p.proargtypes='20 20'::oidvector AND p.prorettype=20 AND p.prosecdef;
                IF cleanup_owner IS NULL OR current_user::regrole::oid<>cleanup_owner
                    OR pg_catalog.jsonb_typeof(OLD.payload) IS DISTINCT FROM 'object'
                    OR NOT OLD.payload?'reason' OR NEW.payload IS DISTINCT FROM OLD.payload-'reason'
                    OR pg_catalog.current_setting('mra.standard_cleanup.version_id',true) IS DISTINCT FROM OLD.version_id::text
                    OR pg_catalog.current_setting('mra.standard_cleanup.recovery_locked',true) IS DISTINCT FROM '0'
                    OR COALESCE(pg_catalog.current_setting('mra.standard_cleanup.deletion_id',true),'') !~ '^[1-9][0-9]{0,18}$'
                    OR COALESCE(pg_catalog.current_setting('mra.standard_cleanup.deletion_revision',true),'') !~ '^[1-9][0-9]{0,18}$' THEN
                    RAISE EXCEPTION 'deletion_approval_notification_control_changed' USING ERRCODE='42501';
                END IF;
                target_deletion := pg_catalog.current_setting('mra.standard_cleanup.deletion_id',true)::bigint;
                EXECUTE pg_catalog.format('SELECT id FROM %I.documents_documentdeletion WHERE id=$1 '
                    'AND version_id=$2 AND requested_revision=$3',TG_TABLE_SCHEMA)
                    INTO receipt_id USING target_deletion,OLD.version_id,
                        pg_catalog.current_setting('mra.standard_cleanup.deletion_revision',true)::bigint;
                IF receipt_id IS NULL THEN
                    RAISE EXCEPTION 'deletion_approval_notification_cleanup_changed' USING ERRCODE='42501';
                END IF;
                RETURN NEW;
            END IF;
        ELSE
            RAISE EXCEPTION 'deletion_approval_table_invalid' USING ERRCODE='42501';
        END IF;

        FOREACH field_name IN ARRAY ARRAY['subject_id','identity_revision','mfa_revision','version_id','requested_revision'] LOOP
            raw := pg_catalog.current_setting('mra.deletion_approval.' || field_name,true);
            IF COALESCE(raw,'') !~ '^[1-9][0-9]{0,18}$' THEN
                RAISE EXCEPTION 'deletion_approval_context_invalid' USING ERRCODE='42501';
            END IF;
            IF raw::numeric>9223372036854775807 THEN
                RAISE EXCEPTION 'deletion_approval_context_invalid' USING ERRCODE='42501';
            END IF;
            claims := claims || raw::bigint;
        END LOOP;
        BEGIN
            deadline := NULLIF(pg_catalog.current_setting('mra.deletion_approval.authenticated_until',true),'')::timestamptz;
        EXCEPTION WHEN invalid_datetime_format OR datetime_field_overflow THEN
            RAISE EXCEPTION 'deletion_approval_context_invalid' USING ERRCODE='42501';
        END;
        IF deadline IS NULL OR deadline<=pg_catalog.clock_timestamp()
            OR deadline>pg_catalog.clock_timestamp()+interval '65 seconds'
            OR pg_catalog.current_setting('mra.deletion_approval.recovery_locked',true) IS DISTINCT FROM '0' THEN
            RAISE EXCEPTION 'deletion_approval_context_expired' USING ERRCODE='42501';
        END IF;
        EXECUTE pg_catalog.format('SELECT EXISTS(SELECT 1 FROM %I.auth_user u '
            'JOIN %I.identity_identitystate s ON s.user_id=u.id '
            'JOIN %I.identity_managedlocalidentity f ON f.user_id=u.id '
            'JOIN %I.auth_user responsible ON responsible.id=f.responsible_id '
            'WHERE u.id=$1 AND u.is_active AND s.revision=$2 AND f.revision=$3 AND f.active '
            'AND responsible.is_active AND f.expires_at>pg_catalog.clock_timestamp() '
            'AND f.review_due_at>pg_catalog.clock_timestamp())',
            TG_TABLE_SCHEMA,TG_TABLE_SCHEMA,TG_TABLE_SCHEMA,TG_TABLE_SCHEMA)
            INTO valid_identity USING claims[1],claims[2],claims[3];
        IF NOT valid_identity THEN
            RAISE EXCEPTION 'deletion_approval_identity_changed' USING ERRCODE='42501';
        END IF;
        EXECUTE pg_catalog.format('SELECT v.id,v.status,v.governance_revision,v.object_key,v.sha256,v.size,k.policy_version '
            'FROM %I.documents_documentversion v JOIN %I.documents_document d ON d.id=v.document_id '
            'JOIN %I.knowledge_bases_knowledgebase k ON k.id=d.knowledge_base_id WHERE v.id=$1',
            TG_TABLE_SCHEMA,TG_TABLE_SCHEMA,TG_TABLE_SCHEMA) INTO source USING claims[4];
        IF source.id IS NULL THEN
            RAISE EXCEPTION 'deletion_approval_source_missing' USING ERRCODE='42501';
        END IF;

        IF TG_TABLE_NAME='documents_documentdeletion' THEN
            IF NEW.version_id IS DISTINCT FROM claims[4] OR NEW.requested_by_id IS DISTINCT FROM claims[1]
                OR NEW.identity_revision IS DISTINCT FROM claims[2] OR NEW.mfa_revision IS DISTINCT FROM claims[3]
                OR NEW.requested_revision IS DISTINCT FROM claims[5]
                OR NEW.requested_revision>=9223372036854775807
                OR NEW.requested_revision IS DISTINCT FROM source.governance_revision
                OR NEW.policy_version IS DISTINCT FROM source.policy_version
                OR NEW.source_key IS DISTINCT FROM source.object_key OR NEW.source_sha256 IS DISTINCT FROM source.sha256
                OR NEW.source_size IS DISTINCT FROM source.size OR pg_catalog.btrim(NEW.reason)=''
                OR pg_catalog.length(NEW.reason)>500
                OR TG_OP='INSERT' AND source.status NOT IN ('received','processing','review','searchable','failed','withdrawn')
                OR TG_OP='UPDATE' AND source.status IS DISTINCT FROM 'withdrawn' THEN
                RAISE EXCEPTION 'deletion_approval_request_binding_invalid' USING ERRCODE='42501';
            END IF;
            RETURN NEW;
        END IF;

        EXECUTE pg_catalog.format('SELECT id,version_id,requested_by_id,identity_revision,mfa_revision,requested_revision,'
            'policy_version,source_key,source_sha256,source_size,requested_at,reason,status '
            'FROM %I.documents_documentdeletion WHERE version_id=$1',TG_TABLE_SCHEMA)
            INTO operation USING claims[4];
        IF operation.id IS NULL OR operation.requested_by_id IS DISTINCT FROM claims[1]
            OR operation.identity_revision IS DISTINCT FROM claims[2] OR operation.mfa_revision IS DISTINCT FROM claims[3]
            OR operation.requested_revision IS DISTINCT FROM claims[5] OR operation.status IS DISTINCT FROM 'pending'
            OR operation.policy_version IS DISTINCT FROM source.policy_version
            OR operation.source_key IS DISTINCT FROM source.object_key OR operation.source_sha256 IS DISTINCT FROM source.sha256
            OR operation.source_size IS DISTINCT FROM source.size THEN
            RAISE EXCEPTION 'deletion_approval_current_binding_invalid' USING ERRCODE='42501';
        END IF;
        IF TG_TABLE_NAME='documents_documentdeletionapproval' THEN
            IF NEW.origin IS DISTINCT FROM 'authenticated' OR NEW.deletion_id IS DISTINCT FROM operation.id
                OR NEW.version_id IS DISTINCT FROM operation.version_id OR NEW.requested_revision IS DISTINCT FROM operation.requested_revision
                OR NEW.actor_id IS DISTINCT FROM operation.requested_by_id OR NEW.identity_revision IS DISTINCT FROM operation.identity_revision
                OR NEW.mfa_revision IS DISTINCT FROM operation.mfa_revision OR NEW.policy_version IS DISTINCT FROM operation.policy_version
                OR NEW.source_key IS DISTINCT FROM operation.source_key OR NEW.source_sha256 IS DISTINCT FROM operation.source_sha256
                OR NEW.source_size IS DISTINCT FROM operation.source_size OR NEW.requested_at IS DISTINCT FROM operation.requested_at
                OR NEW.reason_encoding IS DISTINCT FROM 'mra-deletion-reason-v1'
                OR NEW.reason_sha256 IS DISTINCT FROM pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(
                    'mra-deletion-reason-v1:' || operation.id::text || ':' || operation.requested_revision::text || ':reason:' || operation.reason,
                    'UTF8')),'hex') THEN
                RAISE EXCEPTION 'deletion_approval_history_binding_invalid' USING ERRCODE='42501';
            END IF;
            EXECUTE pg_catalog.format('SELECT max(requested_revision) FROM %I.documents_documentdeletionapproval '
                'WHERE deletion_id=$1 AND requested_revision<$2',TG_TABLE_SCHEMA)
                INTO previous_revision USING operation.id,operation.requested_revision;
            IF NEW.previous_revision IS DISTINCT FROM previous_revision THEN
                RAISE EXCEPTION 'deletion_approval_previous_generation_changed' USING ERRCODE='42501';
            END IF;
            EXECUTE pg_catalog.format('SELECT count(*),min(id) FROM %I.documents_standardproofretirement '
                'WHERE deletion_id=$1 AND version_id=$2',TG_TABLE_SCHEMA)
                INTO receipt_count,receipt_id USING operation.id,operation.version_id;
            IF receipt_count>1 OR NEW.continue_retirement_id IS DISTINCT FROM receipt_id THEN
                RAISE EXCEPTION 'deletion_approval_retirement_binding_changed' USING ERRCODE='42501';
            END IF;
            IF receipt_id IS NOT NULL THEN
                EXECUTE pg_catalog.format('SELECT EXISTS(SELECT 1 FROM %I.documents_standardproofretirement '
                    'WHERE id=$1 AND deletion_id=$2 AND version_id=$3 AND deletion_revision<$4 '
                    'AND result=''retired'')',TG_TABLE_SCHEMA) INTO valid_identity
                    USING receipt_id,operation.id,operation.version_id,operation.requested_revision;
                IF NOT valid_identity THEN
                    RAISE EXCEPTION 'deletion_approval_retirement_binding_changed' USING ERRCODE='42501';
                END IF;
            END IF;
            RETURN NEW;
        END IF;

        EXECUTE pg_catalog.format('SELECT * FROM %I.documents_documentdeletionapproval '
            'WHERE deletion_id=$1 AND requested_revision=$2',TG_TABLE_SCHEMA)
            INTO approval USING operation.id,operation.requested_revision;
        IF approval.id IS NULL OR approval.origin IS DISTINCT FROM 'authenticated'
            OR NEW.version_id IS DISTINCT FROM operation.version_id
            OR NEW.event_key IS DISTINCT FROM 'delete-core:' || operation.version_id::text || ':' || operation.requested_revision::text
            OR pg_catalog.jsonb_typeof(NEW.payload) IS DISTINCT FROM 'object'
            OR NOT NEW.payload?&controls OR NEW.payload-ARRAY['version_id','request_revision','actor_id','policy_version','reason']<>'{}'::jsonb
            OR NEW.payload->'version_id' IS DISTINCT FROM pg_catalog.to_jsonb(operation.version_id)
            OR NEW.payload->'request_revision' IS DISTINCT FROM pg_catalog.to_jsonb(operation.requested_revision)
            OR NEW.payload->'actor_id' IS DISTINCT FROM pg_catalog.to_jsonb(operation.requested_by_id)
            OR NEW.payload->'policy_version' IS DISTINCT FROM pg_catalog.to_jsonb(operation.policy_version)
            OR approval.continue_retirement_id IS NOT NULL AND NEW.payload?'reason'
            OR approval.continue_retirement_id IS NULL AND (
                NOT NEW.payload?'reason' OR pg_catalog.jsonb_typeof(NEW.payload->'reason') IS DISTINCT FROM 'string'
                OR pg_catalog.length(NEW.payload->>'reason') NOT BETWEEN 1 AND 500
                OR pg_catalog.btrim(NEW.payload->>'reason')=''
                OR NEW.payload->'reason' IS DISTINCT FROM pg_catalog.to_jsonb(operation.reason)
                OR approval.reason_sha256 IS DISTINCT FROM pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(
                    'mra-deletion-reason-v1:' || operation.id::text || ':' || operation.requested_revision::text || ':reason:'
                    || (NEW.payload->>'reason'),'UTF8')),'hex')) THEN
            RAISE EXCEPTION 'deletion_approval_notification_binding_invalid' USING ERRCODE='42501';
        END IF;
        RETURN NEW;
    END $approval$"""


def approval_consistency_sql():
    comparisons = ' AND '.join('h.' + ('actor_id' if name == 'requested_by_id' else name)
        + ' IS NOT DISTINCT FROM d.' + name for name in BINDING_COLUMNS if name != 'reason')
    binding = 'ARRAY[' + ','.join("'" + name + "'" for name in BINDING_COLUMNS) + ']'
    return """CREATE FUNCTION mra_deletion_approval_consistency() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path TO pg_catalog, pg_temp AS $consistent$
    DECLARE
        operation_id bigint; operation_revision bigint; valid boolean; previous_target text;
        binding_columns text[] := """ + binding + """;
    BEGIN
        IF TG_TABLE_NAME='documents_documentdeletion' THEN
            IF TG_OP='UPDATE' AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_each(pg_catalog.to_jsonb(NEW)) n
                JOIN pg_catalog.jsonb_each(pg_catalog.to_jsonb(OLD)) o USING(key)
                WHERE n.key=ANY(binding_columns) AND n.value IS DISTINCT FROM o.value) THEN
                RETURN NULL;
            END IF;
            operation_id:=NEW.id;
            operation_revision:=NEW.requested_revision;
        ELSIF TG_TABLE_NAME='documents_documentdeletionapproval' THEN
            operation_id:=NEW.deletion_id;
            operation_revision:=NEW.requested_revision;
        ELSE
            RAISE EXCEPTION 'deletion_approval_table_invalid' USING ERRCODE='42501';
        END IF;
        -- Only this trigger's NOLOGIN owner receives target-bound history access.
        previous_target:=pg_catalog.current_setting('mra.deletion_commit.deletion_id',true);
        IF COALESCE(previous_target,'')<>'' THEN
            RAISE EXCEPTION 'deletion_approval_commit_context_invalid' USING ERRCODE='42501';
        END IF;
        PERFORM pg_catalog.set_config('mra.deletion_commit.deletion_id',operation_id::text,true);
        EXECUTE pg_catalog.format('SELECT EXISTS(SELECT 1 FROM %I.documents_documentdeletion d '
            'JOIN %I.documents_documentdeletionapproval h ON h.deletion_id=d.id AND h.requested_revision=d.requested_revision '
            'JOIN %I.documents_documentversion v ON v.id=d.version_id '
            'JOIN %I.documents_document doc ON doc.id=v.document_id '
            'JOIN %I.knowledge_bases_knowledgebase k ON k.id=doc.knowledge_base_id '
            'WHERE d.id=$1 AND d.requested_revision=$2 AND h.origin=''authenticated'' '
            'AND h.mfa_revision IS NOT NULL AND d.status IN (''pending'',''blocked'') '
            'AND v.status=''withdrawn'' AND v.governance_revision=d.requested_revision+1 '
            'AND d.policy_version=k.policy_version AND d.source_key=v.object_key AND d.source_sha256=v.sha256 AND d.source_size=v.size '
            'AND """ + comparisons + """ AND h.reason_encoding=''mra-deletion-reason-v1'' '
            'AND h.reason_sha256=pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to('
                '''mra-deletion-reason-v1:'' || d.id::text || '':'' || d.requested_revision::text || '':reason:'' || d.reason,''UTF8'')),''hex'') '
            'AND (SELECT count(*) FROM %I.documents_documentevent n WHERE n.version_id=d.version_id '
                'AND n.event_type=''document.version.delete_core'' '
                'AND n.event_key=''delete-core:'' || d.version_id::text || '':'' || d.requested_revision::text)=1 '
            'AND EXISTS(SELECT 1 FROM %I.documents_documentevent n WHERE n.version_id=d.version_id '
                'AND n.event_type=''document.version.delete_core'' '
                'AND n.event_key=''delete-core:'' || d.version_id::text || '':'' || d.requested_revision::text '
                'AND pg_catalog.jsonb_typeof(n.payload)=''object'' '
                'AND n.payload?&ARRAY[''version_id'',''request_revision'',''actor_id'',''policy_version''] '
                'AND n.payload-ARRAY[''version_id'',''request_revision'',''actor_id'',''policy_version'',''reason'']=''{}''::jsonb '
                'AND NOT EXISTS(SELECT 1 FROM pg_catalog.unnest('
                    'ARRAY[''version_id'',''request_revision'',''actor_id'',''policy_version'']) AS control(field_name) '
                    'WHERE CASE WHEN pg_catalog.jsonb_typeof(n.payload->control.field_name)=''number'' '
                        'AND n.payload->>control.field_name ~ ''^[1-9][0-9]{0,18}$'' '
                        'THEN (n.payload->>control.field_name)::numeric>9223372036854775807 ELSE true END) '
                'AND n.payload->''version_id''=pg_catalog.to_jsonb(d.version_id) '
                'AND n.payload->''request_revision''=pg_catalog.to_jsonb(d.requested_revision) '
                'AND n.payload->''actor_id''=pg_catalog.to_jsonb(d.requested_by_id) '
                'AND n.payload->''policy_version''=pg_catalog.to_jsonb(d.policy_version) '
                'AND (h.continue_retirement_id IS NULL AND n.payload?''reason'' '
                    'AND pg_catalog.jsonb_typeof(n.payload->''reason'')=''string'' '
                    'AND pg_catalog.length(n.payload->>''reason'') BETWEEN 1 AND 500 '
                    'AND pg_catalog.btrim(n.payload->>''reason'')<>'''' '
                    'AND n.payload->''reason''=pg_catalog.to_jsonb(d.reason) '
                    'AND h.reason_sha256=pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to('
                        '''mra-deletion-reason-v1:'' || d.id::text || '':'' || d.requested_revision::text || '':reason:'' '
                        '|| (n.payload->>''reason''),''UTF8'')),''hex'') '
                    'OR h.continue_retirement_id IS NOT NULL AND NOT n.payload?''reason'')))',
            TG_TABLE_SCHEMA,TG_TABLE_SCHEMA,TG_TABLE_SCHEMA,TG_TABLE_SCHEMA,TG_TABLE_SCHEMA,
            TG_TABLE_SCHEMA,TG_TABLE_SCHEMA) INTO valid USING operation_id,operation_revision;
        PERFORM pg_catalog.set_config('mra.deletion_commit.deletion_id',COALESCE(previous_target,''),true);
        IF NOT valid THEN
            RAISE EXCEPTION 'deletion_approval_commit_binding_invalid' USING ERRCODE='23514';
        END IF;
        RETURN NULL;
    END $consistent$"""


def install_approval_guards(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    schema_editor.execute(approval_guard_sql(), params=None)
    schema_editor.execute(approval_consistency_sql(), params=None)
    schema_editor.execute("""CREATE FUNCTION mra_deletion_approval_truncate_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path TO pg_catalog, pg_temp AS $truncate$
    BEGIN
        RAISE EXCEPTION 'deletion_approval_truncate_denied' USING ERRCODE='42501';
    END $truncate$""", params=None)
    for name in ('mra_deletion_approval_guard', 'mra_deletion_approval_consistency', 'mra_deletion_approval_truncate_guard'):
        schema_editor.execute(f'REVOKE ALL ON FUNCTION {name}() FROM PUBLIC')
    for table in ('documents_documentdeletion', 'documents_documentdeletionapproval', 'documents_documentevent'):
        schema_editor.execute(f'CREATE TRIGGER mra_deletion_approval_guard BEFORE INSERT OR UPDATE OR DELETE ON {table} '
                              'FOR EACH ROW EXECUTE FUNCTION mra_deletion_approval_guard()')
        schema_editor.execute(f'ALTER TABLE {table} ENABLE ALWAYS TRIGGER mra_deletion_approval_guard')
    for table in ('documents_documentdeletion', 'documents_documentdeletionapproval'):
        schema_editor.execute(f'CREATE CONSTRAINT TRIGGER mra_deletion_approval_consistency AFTER INSERT OR UPDATE ON {table} '
            'DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION mra_deletion_approval_consistency()')
        schema_editor.execute(f'ALTER TABLE {table} ENABLE ALWAYS TRIGGER mra_deletion_approval_consistency')
        schema_editor.execute(f'CREATE TRIGGER mra_deletion_approval_truncate_guard BEFORE TRUNCATE ON {table} '
                              'FOR EACH STATEMENT EXECUTE FUNCTION mra_deletion_approval_truncate_guard()')
        schema_editor.execute(f'ALTER TABLE {table} ENABLE ALWAYS TRIGGER mra_deletion_approval_truncate_guard')
    # A notification truncation would destroy the protected generation binding.
    schema_editor.execute('CREATE TRIGGER mra_deletion_approval_truncate_guard BEFORE TRUNCATE ON documents_documentevent '
                          'FOR EACH STATEMENT EXECUTE FUNCTION mra_deletion_approval_truncate_guard()')
    schema_editor.execute('ALTER TABLE documents_documentevent ENABLE ALWAYS TRIGGER mra_deletion_approval_truncate_guard')


def remove_approval_guards(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    for table in ('documents_documentdeletion', 'documents_documentdeletionapproval', 'documents_documentevent'):
        schema_editor.execute(f'DROP TRIGGER mra_deletion_approval_guard ON {table}')
        schema_editor.execute(f'DROP TRIGGER mra_deletion_approval_truncate_guard ON {table}')
        if table != 'documents_documentevent':
            schema_editor.execute(f'DROP TRIGGER mra_deletion_approval_consistency ON {table}')
    for name in ('mra_deletion_approval_guard', 'mra_deletion_approval_consistency', 'mra_deletion_approval_truncate_guard'):
        schema_editor.execute(f'DROP FUNCTION {name}()')


class Migration(migrations.Migration):
    dependencies = [('documents', '0018_documentdeletion_mfa_revision'),
                    migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name='DocumentDeletionApproval', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('requested_revision', models.PositiveBigIntegerField()),
            ('identity_revision', models.PositiveBigIntegerField()),
            ('mfa_revision', models.PositiveBigIntegerField(blank=True, null=True)),
            ('policy_version', models.PositiveBigIntegerField()),
            ('source_key', models.CharField(max_length=500)),
            ('source_sha256', models.CharField(max_length=64)),
            ('source_size', models.PositiveBigIntegerField()),
            ('requested_at', models.DateTimeField()),
            ('registered_at', models.DateTimeField(default=django.utils.timezone.now)),
            ('origin', models.CharField(choices=[('authenticated', 'authenticated'), ('migration_snapshot', 'migration_snapshot')], max_length=24)),
            ('previous_revision', models.PositiveBigIntegerField(blank=True, null=True)),
            ('reason_encoding', models.CharField(default=APPROVAL_ENCODING, max_length=32)),
            ('reason_sha256', models.CharField(max_length=64)),
            ('deletion', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='approvals', to='documents.documentdeletion')),
            ('version', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.documentversion')),
            ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ('continue_retirement', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                                     to='documents.standardproofretirement')),
        ], options={'constraints': [
            models.UniqueConstraint(fields=['deletion', 'requested_revision'], name='deletion_approval_generation_unique'),
            models.CheckConstraint(condition=models.Q(requested_revision__gte=1, identity_revision__gte=1, policy_version__gte=1),
                                   name='deletion_approval_revisions_positive'),
            models.CheckConstraint(condition=models.Q(mfa_revision__isnull=True) | models.Q(mfa_revision__gte=1),
                                   name='deletion_approval_mfa_positive'),
            models.CheckConstraint(condition=models.Q(previous_revision__isnull=True)
                | models.Q(previous_revision__gte=1, previous_revision__lt=models.F('requested_revision')),
                name='deletion_approval_previous_earlier'),
            models.CheckConstraint(condition=models.Q(reason_encoding=APPROVAL_ENCODING, reason_sha256__regex=r'^[0-9a-f]{64}$'),
                                   name='deletion_approval_reason_encoding_known'),
            models.CheckConstraint(condition=models.Q(origin='authenticated', mfa_revision__isnull=False)
                | models.Q(origin='migration_snapshot', mfa_revision__isnull=True,
                           previous_revision__isnull=True, continue_retirement__isnull=True),
                name='deletion_approval_origin_known'),
        ]}),
        migrations.RunPython(migrate_current_snapshots, migrations.RunPython.noop),
        migrations.RunPython(install_approval_guards, remove_approval_guards),
        migrations.RunPython(migrations.RunPython.noop, refuse_protected_reverse),
    ]
