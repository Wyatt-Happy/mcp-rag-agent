"""Isolated deletion-bound digest inputs; no erasure or historical backfill."""
from importlib import import_module

from django.db import migrations, models
import django.db.models.deletion


def install_projection_guard(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    schema_editor.execute("""CREATE FUNCTION mra_standard_projection_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path TO pg_catalog, pg_temp AS $proof$
    DECLARE
        source_version bigint;
        operation_version bigint;
        operation_revision bigint;
        operation_status text;
    BEGIN
        IF TG_OP <> 'INSERT' THEN
            RAISE EXCEPTION 'standard_projection_immutable' USING ERRCODE='42501';
        END IF;
        IF NEW.retired_at IS NOT NULL THEN
            RAISE EXCEPTION 'standard_projection_retired_insert' USING ERRCODE='23514';
        END IF;
        IF pg_catalog.octet_length(NEW.canonical_text) NOT BETWEEN 1 AND 131072
            OR NEW.sha256 !~ '^[0-9a-f]{64}$'
            OR pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(NEW.canonical_text,'UTF8')),'hex')
                IS DISTINCT FROM NEW.sha256
            OR pg_catalog.jsonb_typeof(NEW.canonical_text::jsonb) IS DISTINCT FROM 'object' THEN
            RAISE EXCEPTION 'standard_projection_digest_invalid' USING ERRCODE='23514';
        END IF;
        IF NEW.origin = 'retirement_reconstructed' THEN
            IF NEW.standard_revision_id IS NOT NULL THEN
                EXECUTE pg_catalog.format('SELECT version_id FROM %I.documents_standardgovernancerevision WHERE id=$1',
                    TG_TABLE_SCHEMA) INTO source_version USING NEW.standard_revision_id;
            ELSE
                EXECUTE pg_catalog.format('SELECT r.version_id FROM %I.documents_projectstandardadoption a '
                    'JOIN %I.documents_standardgovernancerevision r ON r.id=a.standard_revision_id WHERE a.id=$1',
                    TG_TABLE_SCHEMA, TG_TABLE_SCHEMA) INTO source_version USING NEW.adoption_id;
            END IF;
            EXECUTE pg_catalog.format('SELECT version_id,requested_revision,status FROM %I.documents_documentdeletion WHERE id=$1',
                TG_TABLE_SCHEMA) INTO operation_version,operation_revision,operation_status USING NEW.deletion_id;
            IF source_version IS NULL OR operation_version IS DISTINCT FROM source_version
                OR operation_revision IS DISTINCT FROM NEW.deletion_revision
                OR operation_status NOT IN ('pending','blocked') THEN
                RAISE EXCEPTION 'standard_projection_deletion_binding_invalid' USING ERRCODE='23514';
            END IF;
        END IF;
        RETURN NEW;
    END $proof$""", params=None)
    schema_editor.execute('REVOKE ALL ON FUNCTION mra_standard_projection_guard() FROM PUBLIC')
    schema_editor.execute('CREATE TRIGGER mra_standard_projection_guard BEFORE INSERT OR UPDATE OR DELETE '
                          'ON documents_standardproofprojection FOR EACH ROW '
                          'EXECUTE FUNCTION mra_standard_projection_guard()')
    schema_editor.execute('ALTER TABLE documents_standardproofprojection ENABLE ALWAYS TRIGGER mra_standard_projection_guard')


def remove_projection_guard(apps, schema_editor):
    import_module('documents.migrations.0014_standardproofprojection').remove_projection_guard(apps, schema_editor)


def restore_projection_guard(apps, schema_editor):
    import_module('documents.migrations.0014_standardproofprojection').install_projection_guard(apps, schema_editor)


class Migration(migrations.Migration):
    dependencies = [('documents', '0015_standardproofretention')]
    operations = [
        migrations.RunPython(remove_projection_guard, restore_projection_guard),
        migrations.RemoveConstraint(model_name='standardproofprojection', name='standard_proof_source_kind'),
        migrations.RemoveConstraint(model_name='standardproofprojection', name='standard_proof_encoding_known'),
        migrations.RemoveConstraint(model_name='standardproofprojection', name='standard_proof_revision_unique'),
        migrations.RemoveConstraint(model_name='standardproofprojection', name='standard_proof_adoption_unique'),
        migrations.AlterField(model_name='standardproofprojection', name='origin',
            field=models.CharField(max_length=24, choices=[('approval', '批准事务'), ('reconstructed', '受控重建'),
                                                         ('retirement_reconstructed', '清理专用重建')])),
        migrations.AddField(model_name='standardproofprojection', name='deletion',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    to='documents.documentdeletion')),
        migrations.AddField(model_name='standardproofprojection', name='deletion_revision',
            field=models.PositiveBigIntegerField(blank=True, null=True)),
        migrations.AddField(model_name='standardproofprojection', name='retired_at',
            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddConstraint(model_name='standardproofprojection', constraint=models.CheckConstraint(condition=(
            models.Q(standard_revision__isnull=False, adoption__isnull=True,
                     kind__in=['approved_snapshot', 'proposed_standard', 'cleanup_source_snapshot',
                               'cleanup_proposed_standard', 'cleanup_approved_snapshot'])
            | models.Q(standard_revision__isnull=True, adoption__isnull=False,
                       kind__in=['adoption_scope', 'project_snapshot', 'cleanup_adoption_scope'])),
            name='standard_proof_source_kind')),
        migrations.AddConstraint(model_name='standardproofprojection', constraint=models.CheckConstraint(
            condition=models.Q(record_revision__gte=1, schema_version=1, encoding='python-json-utf8-v1',
                origin__in=['approval', 'reconstructed', 'retirement_reconstructed']), name='standard_proof_encoding_known')),
        migrations.AddConstraint(model_name='standardproofprojection', constraint=models.CheckConstraint(condition=(
            models.Q(origin__in=['approval', 'reconstructed'], deletion__isnull=True, deletion_revision__isnull=True,
                     kind__in=['approved_snapshot', 'proposed_standard', 'adoption_scope', 'project_snapshot'])
            | models.Q(origin='retirement_reconstructed', deletion__isnull=False, deletion_revision__isnull=False,
                       deletion_revision__gte=1, kind__in=['cleanup_source_snapshot', 'cleanup_proposed_standard',
                                                        'cleanup_approved_snapshot', 'cleanup_adoption_scope'])),
            name='standard_proof_use_binding')),
        migrations.AddConstraint(model_name='standardproofprojection', constraint=models.UniqueConstraint(
            fields=['standard_revision', 'record_revision', 'kind'],
            condition=models.Q(standard_revision__isnull=False, origin__in=['approval', 'reconstructed']),
            name='standard_proof_revision_unique')),
        migrations.AddConstraint(model_name='standardproofprojection', constraint=models.UniqueConstraint(
            fields=['adoption', 'record_revision', 'kind'],
            condition=models.Q(adoption__isnull=False, origin__in=['approval', 'reconstructed']),
            name='standard_proof_adoption_unique')),
        migrations.AddConstraint(model_name='standardproofprojection', constraint=models.UniqueConstraint(
            fields=['standard_revision', 'record_revision', 'kind', 'deletion', 'deletion_revision'],
            condition=models.Q(standard_revision__isnull=False, origin='retirement_reconstructed'),
            name='standard_cleanup_revision_unique')),
        migrations.AddConstraint(model_name='standardproofprojection', constraint=models.UniqueConstraint(
            fields=['adoption', 'record_revision', 'kind', 'deletion', 'deletion_revision'],
            condition=models.Q(adoption__isnull=False, origin='retirement_reconstructed'),
            name='standard_cleanup_adoption_unique')),
        migrations.RunPython(install_projection_guard, remove_projection_guard),
    ]
