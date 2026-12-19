"""Retirement skeletons and receipt protection; no cleanup role installation."""
from importlib import import_module

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


def install_standard_asset_guard(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    schema_editor.execute("""CREATE FUNCTION mra_standard_asset_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path TO pg_catalog, pg_temp AS $asset$
    DECLARE
        old_row jsonb; new_row jsonb; permitted text[];
        cleanup_owner oid; target_version bigint; source_version bigint;
        operation_id bigint; operation_revision bigint; source_state text;
    BEGIN
        SELECT p.proowner INTO cleanup_owner FROM pg_catalog.pg_proc p
            JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname=TG_TABLE_SCHEMA AND p.proname='mra_standard_proof_retire'
            AND p.proargtypes='20 20'::oidvector AND p.prorettype=20 AND p.prosecdef;
        IF cleanup_owner IS NOT NULL AND current_user::regrole::oid=cleanup_owner THEN
            IF COALESCE(pg_catalog.current_setting('mra.standard_cleanup.deletion_id',true),'') !~ '^[1-9][0-9]{0,18}$'
                OR COALESCE(pg_catalog.current_setting('mra.standard_cleanup.deletion_revision',true),'') !~ '^[1-9][0-9]{0,18}$' THEN
                RAISE EXCEPTION 'standard_retirement_context_invalid' USING ERRCODE='42501';
            END IF;
            operation_id := pg_catalog.current_setting('mra.standard_cleanup.deletion_id',true)::bigint;
            operation_revision := pg_catalog.current_setting('mra.standard_cleanup.deletion_revision',true)::bigint;
            EXECUTE pg_catalog.format('SELECT version_id FROM %I.documents_documentdeletion WHERE id=$1 '
                'AND requested_revision=$2',TG_TABLE_SCHEMA) INTO target_version USING operation_id,operation_revision;
            IF TG_TABLE_NAME='documents_standardproofretirement' AND TG_OP='INSERT' THEN
                IF target_version IS NULL OR NEW.version_id IS DISTINCT FROM target_version
                    OR NEW.deletion_id IS DISTINCT FROM operation_id OR NEW.deletion_revision IS DISTINCT FROM operation_revision
                    OR NEW.result IS DISTINCT FROM 'retired' OR NEW.manifest_encoding IS DISTINCT FROM 'pg-jsonb-utf8-v1'
                    OR NEW.manifest_sha256 !~ '^[0-9a-f]{64}$'
                    OR pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(NEW.manifest::text,'UTF8')),'hex')
                        IS DISTINCT FROM NEW.manifest_sha256 THEN
                    RAISE EXCEPTION 'standard_retirement_receipt_invalid' USING ERRCODE='23514';
                END IF;
                RETURN NEW;
            END IF;
            IF TG_OP<>'UPDATE' OR OLD.retired_at IS NOT NULL OR NEW.retired_at IS NULL THEN
                RAISE EXCEPTION 'standard_retirement_transition_invalid' USING ERRCODE='42501';
            END IF;
            IF TG_TABLE_NAME='documents_standardgovernancerevision' THEN
                source_version := OLD.version_id;
                permitted := ARRAY['retired_at','source_snapshot','proposed_standard','approved_snapshot',
                    'reason','decision_reason','revocation_reason'];
                IF NEW.source_snapshot IS DISTINCT FROM '{}'::jsonb OR NEW.proposed_standard IS DISTINCT FROM '{}'::jsonb
                    OR NEW.approved_snapshot IS NOT NULL OR NEW.reason IS DISTINCT FROM ''
                    OR NEW.decision_reason IS DISTINCT FROM '' OR NEW.revocation_reason IS DISTINCT FROM '' THEN
                    RAISE EXCEPTION 'standard_retirement_payload_invalid' USING ERRCODE='42501';
                END IF;
            ELSIF TG_TABLE_NAME='documents_projectstandardadoption' THEN
                EXECUTE pg_catalog.format('SELECT version_id FROM %I.documents_standardgovernancerevision WHERE id=$1',
                    TG_TABLE_SCHEMA) INTO source_version USING OLD.standard_revision_id;
                permitted := ARRAY['retired_at','project_snapshot','reason','decision_reason','revocation_reason'];
                IF NEW.project_snapshot IS DISTINCT FROM '{}'::jsonb OR NEW.reason IS DISTINCT FROM ''
                    OR NEW.decision_reason IS DISTINCT FROM '' OR NEW.revocation_reason IS DISTINCT FROM '' THEN
                    RAISE EXCEPTION 'standard_retirement_payload_invalid' USING ERRCODE='42501';
                END IF;
            ELSIF TG_TABLE_NAME='documents_standardproofprojection' THEN
                IF OLD.standard_revision_id IS NOT NULL THEN
                    EXECUTE pg_catalog.format('SELECT version_id FROM %I.documents_standardgovernancerevision WHERE id=$1',
                        TG_TABLE_SCHEMA) INTO source_version USING OLD.standard_revision_id;
                ELSE
                    EXECUTE pg_catalog.format('SELECT r.version_id FROM %I.documents_projectstandardadoption a '
                        'JOIN %I.documents_standardgovernancerevision r ON r.id=a.standard_revision_id WHERE a.id=$1',
                        TG_TABLE_SCHEMA,TG_TABLE_SCHEMA) INTO source_version USING OLD.adoption_id;
                END IF;
                permitted := ARRAY['retired_at','canonical_text'];
                IF NEW.canonical_text IS DISTINCT FROM '' THEN
                    RAISE EXCEPTION 'standard_retirement_payload_invalid' USING ERRCODE='42501';
                END IF;
            ELSE
                RAISE EXCEPTION 'standard_retirement_table_invalid' USING ERRCODE='42501';
            END IF;
            IF source_version IS DISTINCT FROM target_version OR target_version IS NULL
                OR pg_catalog.convert_to((pg_catalog.to_jsonb(OLD)-permitted)::text,'UTF8')
                    IS DISTINCT FROM pg_catalog.convert_to((pg_catalog.to_jsonb(NEW)-permitted)::text,'UTF8') THEN
                RAISE EXCEPTION 'standard_retirement_identity_changed' USING ERRCODE='42501';
            END IF;
            RETURN NEW;
        END IF;
        IF TG_TABLE_NAME='documents_standardproofretirement' OR TG_OP='DELETE' THEN
            RAISE EXCEPTION 'standard_asset_immutable' USING ERRCODE='42501';
        END IF;
        IF TG_OP='INSERT' THEN
            IF NEW.retired_at IS NOT NULL THEN
                RAISE EXCEPTION 'standard_retired_insert_denied' USING ERRCODE='23514';
            END IF;
            IF TG_TABLE_NAME='documents_standardgovernancerevision' THEN
                source_version := NEW.version_id;
            ELSIF TG_TABLE_NAME='documents_projectstandardadoption' THEN
                EXECUTE pg_catalog.format('SELECT version_id FROM %I.documents_standardgovernancerevision '
                    'WHERE id=$1 AND retired_at IS NULL',TG_TABLE_SCHEMA)
                    INTO source_version USING NEW.standard_revision_id;
            END IF;
            IF TG_TABLE_NAME IN ('documents_standardgovernancerevision','documents_projectstandardadoption') THEN
                EXECUTE pg_catalog.format('SELECT v.status FROM %I.documents_documentversion v WHERE v.id=$1 '
                    'AND NOT EXISTS(SELECT 1 FROM %I.documents_documentdeletion d WHERE d.version_id=v.id)',
                    TG_TABLE_SCHEMA,TG_TABLE_SCHEMA) INTO source_state USING source_version;
                IF source_state IS NULL OR source_state NOT IN ('received','review','searchable') THEN
                    RAISE EXCEPTION 'standard_source_unavailable' USING ERRCODE='42501';
                END IF;
            END IF;
            IF TG_TABLE_NAME='documents_standardproofprojection' THEN
                IF NEW.standard_revision_id IS NOT NULL THEN
                    EXECUTE pg_catalog.format('SELECT version_id FROM %I.documents_standardgovernancerevision '
                        'WHERE id=$1 AND retired_at IS NULL',TG_TABLE_SCHEMA)
                        INTO source_version USING NEW.standard_revision_id;
                ELSE
                    EXECUTE pg_catalog.format('SELECT r.version_id FROM %I.documents_projectstandardadoption a '
                        'JOIN %I.documents_standardgovernancerevision r ON r.id=a.standard_revision_id '
                        'WHERE a.id=$1 AND a.retired_at IS NULL AND r.retired_at IS NULL',
                        TG_TABLE_SCHEMA,TG_TABLE_SCHEMA) INTO source_version USING NEW.adoption_id;
                END IF;
                IF source_version IS NULL THEN
                    RAISE EXCEPTION 'standard_source_unavailable' USING ERRCODE='42501';
                END IF;
                EXECUTE pg_catalog.format('SELECT status FROM %I.documents_documentversion WHERE id=$1 FOR UPDATE',
                    TG_TABLE_SCHEMA) INTO source_state USING source_version;
                -- Serialize late input inserts with retirement, then refresh
                -- the parent markers after the version lock has been acquired.
                IF NEW.standard_revision_id IS NOT NULL THEN
                    EXECUTE pg_catalog.format('SELECT version_id FROM %I.documents_standardgovernancerevision '
                        'WHERE id=$1 AND retired_at IS NULL',TG_TABLE_SCHEMA)
                        INTO source_version USING NEW.standard_revision_id;
                ELSE
                    EXECUTE pg_catalog.format('SELECT r.version_id FROM %I.documents_projectstandardadoption a '
                        'JOIN %I.documents_standardgovernancerevision r ON r.id=a.standard_revision_id '
                        'WHERE a.id=$1 AND a.retired_at IS NULL AND r.retired_at IS NULL',
                        TG_TABLE_SCHEMA,TG_TABLE_SCHEMA) INTO source_version USING NEW.adoption_id;
                END IF;
                IF source_version IS NULL THEN
                    RAISE EXCEPTION 'standard_source_unavailable' USING ERRCODE='42501';
                END IF;
                IF pg_catalog.octet_length(NEW.canonical_text) NOT BETWEEN 1 AND 131072
                    OR NEW.sha256 !~ '^[0-9a-f]{64}$'
                    OR pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(NEW.canonical_text,'UTF8')),'hex')
                        IS DISTINCT FROM NEW.sha256
                    OR pg_catalog.jsonb_typeof(NEW.canonical_text::jsonb) IS DISTINCT FROM 'object' THEN
                    RAISE EXCEPTION 'standard_projection_digest_invalid' USING ERRCODE='23514';
                END IF;
                IF NEW.origin='retirement_reconstructed' THEN
                    EXECUTE pg_catalog.format('SELECT version_id FROM %I.documents_documentdeletion '
                        'WHERE id=$1 AND requested_revision=$2 AND status IN (''pending'',''blocked'')',TG_TABLE_SCHEMA)
                        INTO target_version USING NEW.deletion_id,NEW.deletion_revision;
                    IF target_version IS NULL OR source_version IS DISTINCT FROM target_version THEN
                        RAISE EXCEPTION 'standard_projection_deletion_binding_invalid' USING ERRCODE='23514';
                    END IF;
                ELSE
                    EXECUTE pg_catalog.format('SELECT v.status FROM %I.documents_documentversion v WHERE v.id=$1 '
                        'AND NOT EXISTS(SELECT 1 FROM %I.documents_documentdeletion d WHERE d.version_id=v.id)',
                        TG_TABLE_SCHEMA,TG_TABLE_SCHEMA) INTO source_state USING source_version;
                    IF source_state IS NULL OR source_state NOT IN ('received','review','searchable') THEN
                        RAISE EXCEPTION 'standard_source_unavailable' USING ERRCODE='42501';
                    END IF;
                END IF;
            END IF;
            RETURN NEW;
        END IF;
        IF TG_TABLE_NAME='documents_standardproofprojection' OR OLD.retired_at IS NOT NULL OR NEW.retired_at IS NOT NULL THEN
            RAISE EXCEPTION 'standard_asset_immutable' USING ERRCODE='42501';
        END IF;
        permitted := ARRAY['status','record_revision'];
        IF OLD.status='pending' AND NEW.status IN ('approved','rejected') THEN
            permitted := permitted || ARRAY['decided_by_id','decided_at','decision_reason'];
            IF OLD.decided_by_id IS NOT NULL OR NEW.decided_by_id IS NULL OR NEW.decided_at IS NULL
                OR NEW.decided_by_id=OLD.requested_by_id THEN
                RAISE EXCEPTION 'standard_decision_invalid' USING ERRCODE='42501';
            END IF;
            IF TG_TABLE_NAME='documents_standardgovernancerevision' AND NEW.status='approved' THEN
                permitted := permitted || ARRAY['approved_snapshot','approved_metadata_sha256','applied_revision'];
            END IF;
        ELSIF OLD.status='approved' AND NEW.status='revoked' THEN
            permitted := permitted || ARRAY['revoked_by_id','revoked_at','revocation_reason'];
            IF OLD.revoked_by_id IS NOT NULL OR NEW.revoked_by_id IS NULL OR NEW.revoked_at IS NULL THEN
                RAISE EXCEPTION 'standard_revocation_invalid' USING ERRCODE='42501';
            END IF;
        ELSE
            RAISE EXCEPTION 'standard_lifecycle_invalid' USING ERRCODE='42501';
        END IF;
        IF NEW.record_revision IS DISTINCT FROM OLD.record_revision+1
            OR pg_catalog.convert_to((pg_catalog.to_jsonb(OLD)-permitted)::text,'UTF8')
                IS DISTINCT FROM pg_catalog.convert_to((pg_catalog.to_jsonb(NEW)-permitted)::text,'UTF8') THEN
            RAISE EXCEPTION 'standard_source_immutable' USING ERRCODE='42501';
        END IF;
        RETURN NEW;
    END $asset$""", params=None)
    schema_editor.execute('REVOKE ALL ON FUNCTION mra_standard_asset_guard() FROM PUBLIC')
    for table in ('documents_standardgovernancerevision', 'documents_projectstandardadoption',
                  'documents_standardproofprojection', 'documents_standardproofretirement'):
        schema_editor.execute(f'CREATE TRIGGER mra_standard_asset_guard BEFORE INSERT OR UPDATE OR DELETE ON {table} '
                              'FOR EACH ROW EXECUTE FUNCTION mra_standard_asset_guard()')
        schema_editor.execute(f'ALTER TABLE {table} ENABLE ALWAYS TRIGGER mra_standard_asset_guard')


def remove_standard_asset_guard(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    for table in ('documents_standardgovernancerevision', 'documents_projectstandardadoption',
                  'documents_standardproofprojection', 'documents_standardproofretirement'):
        schema_editor.execute(f'DROP TRIGGER mra_standard_asset_guard ON {table}')
    schema_editor.execute('DROP FUNCTION mra_standard_asset_guard()')


def remove_previous_guard(apps, schema_editor):
    import_module('documents.migrations.0016_standard_retirement_inputs').remove_projection_guard(apps, schema_editor)


def restore_previous_guard(apps, schema_editor):
    import_module('documents.migrations.0016_standard_retirement_inputs').install_projection_guard(apps, schema_editor)


def refuse_retired_reverse(apps, schema_editor):
    using = schema_editor.connection.alias
    if (apps.get_model('documents', 'StandardProofRetirement').objects.using(using).exists()
            or any(apps.get_model('documents', name).objects.using(using).filter(retired_at__isnull=False).exists()
                   for name in ('StandardGovernanceRevision', 'ProjectStandardAdoption', 'StandardProofProjection'))):
        raise RuntimeError('Cannot remove standard retirement truth')
    if schema_editor.connection.vendor == 'postgresql':
        with schema_editor.connection.cursor() as cursor:
            cursor.execute("""SELECT EXISTS(SELECT 1 FROM pg_catalog.pg_proc p
                JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
                WHERE n.nspname=ANY(current_schemas(false))
                    AND p.proname IN ('mra_standard_proof_retire','mra_standard_cleanup_scope','mra_standard_proof_lock_scope'))
                OR EXISTS(SELECT 1 FROM pg_catalog.pg_policy p JOIN pg_catalog.pg_class c ON c.oid=p.polrelid
                    JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname=ANY(current_schemas(false)) AND c.relname IN (
                        'documents_standardgovernancerevision','documents_projectstandardadoption',
                        'documents_standardproofprojection','documents_standardproofretirement'))""")
            if cursor.fetchone()[0]:
                raise RuntimeError('Remove isolated standard cleanup artifacts before reversing the schema')


class Migration(migrations.Migration):
    dependencies = [('documents', '0016_standard_retirement_inputs'), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.RunPython(remove_previous_guard, restore_previous_guard),
        migrations.AddField(model_name='standardgovernancerevision', name='retired_at',
                            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='projectstandardadoption', name='retired_at',
                            field=models.DateTimeField(blank=True, null=True)),
        migrations.CreateModel(name='StandardProofRetirement', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('deletion_revision', models.PositiveBigIntegerField()),
            ('retired_at', models.DateTimeField(default=django.utils.timezone.now)),
            ('result', models.CharField(default='retired', max_length=16)),
            ('manifest', models.JSONField()), ('manifest_sha256', models.CharField(max_length=64)),
            ('manifest_encoding', models.CharField(default='pg-jsonb-utf8-v1', max_length=32)),
            ('version', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.documentversion')),
            ('deletion', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.documentdeletion')),
            ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
        ], options={'constraints': [
            models.UniqueConstraint(fields=['deletion', 'deletion_revision'], name='standard_retirement_operation_unique'),
            models.CheckConstraint(condition=models.Q(deletion_revision__gte=1, result='retired',
                manifest_encoding='pg-jsonb-utf8-v1'), name='standard_retirement_result_known'),
        ]}),
        migrations.RunPython(install_standard_asset_guard, remove_standard_asset_guard),
        migrations.RunPython(migrations.RunPython.noop, refuse_retired_reverse),
    ]
