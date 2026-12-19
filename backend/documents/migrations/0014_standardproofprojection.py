"""Derived evidence only; no historical approvals or projection backfill."""
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


def install_projection_guard(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    schema_editor.execute("""CREATE FUNCTION mra_standard_projection_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path TO pg_catalog, pg_temp AS $proof$
    BEGIN
        IF TG_OP <> 'INSERT' THEN
            RAISE EXCEPTION 'standard_projection_immutable' USING ERRCODE='42501';
        END IF;
        IF pg_catalog.octet_length(NEW.canonical_text) NOT BETWEEN 1 AND 131072
            OR NEW.sha256 !~ '^[0-9a-f]{64}$'
            OR pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(NEW.canonical_text,'UTF8')),'hex')
                IS DISTINCT FROM NEW.sha256
            OR pg_catalog.jsonb_typeof(NEW.canonical_text::jsonb) IS DISTINCT FROM 'object' THEN
            RAISE EXCEPTION 'standard_projection_digest_invalid' USING ERRCODE='23514';
        END IF;
        RETURN NEW;
    END $proof$""")
    schema_editor.execute('REVOKE ALL ON FUNCTION mra_standard_projection_guard() FROM PUBLIC')
    schema_editor.execute('CREATE TRIGGER mra_standard_projection_guard BEFORE INSERT OR UPDATE OR DELETE '
                          'ON documents_standardproofprojection FOR EACH ROW '
                          'EXECUTE FUNCTION mra_standard_projection_guard()')
    schema_editor.execute('ALTER TABLE documents_standardproofprojection ENABLE ALWAYS TRIGGER mra_standard_projection_guard')


def remove_projection_guard(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute('DROP TRIGGER mra_standard_projection_guard ON documents_standardproofprojection')
        schema_editor.execute('DROP FUNCTION mra_standard_projection_guard()')


class Migration(migrations.Migration):
    dependencies = [('documents', '0013_standard_governance'), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [migrations.CreateModel(
        name='StandardProofProjection',
        fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('record_revision', models.PositiveBigIntegerField()),
            ('kind', models.CharField(max_length=32)),
            ('encoding', models.CharField(default='python-json-utf8-v1', max_length=32)),
            ('schema_version', models.PositiveIntegerField(default=1)),
            ('canonical_text', models.TextField()),
            ('sha256', models.CharField(max_length=64)),
            ('origin', models.CharField(choices=[('approval', '批准事务'), ('reconstructed', '受控重建')], max_length=16)),
            ('generated_at', models.DateTimeField(default=django.utils.timezone.now)),
            ('adoption', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                          to='documents.projectstandardadoption')),
            ('standard_revision', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                                   to='documents.standardgovernancerevision')),
            ('generated_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
        ],
        options={'constraints': [
            models.CheckConstraint(condition=(
                models.Q(standard_revision__isnull=False, adoption__isnull=True,
                         kind__in=['approved_snapshot', 'proposed_standard'])
                | models.Q(standard_revision__isnull=True, adoption__isnull=False,
                           kind__in=['adoption_scope', 'project_snapshot'])), name='standard_proof_source_kind'),
            models.CheckConstraint(condition=models.Q(record_revision__gte=1, schema_version=1,
                encoding='python-json-utf8-v1', origin__in=['approval', 'reconstructed']), name='standard_proof_encoding_known'),
            models.UniqueConstraint(fields=['standard_revision', 'record_revision', 'kind'],
                condition=models.Q(standard_revision__isnull=False), name='standard_proof_revision_unique'),
            models.UniqueConstraint(fields=['adoption', 'record_revision', 'kind'],
                condition=models.Q(adoption__isnull=False), name='standard_proof_adoption_unique'),
        ]},
    ), migrations.RunPython(install_projection_guard, remove_projection_guard)]
