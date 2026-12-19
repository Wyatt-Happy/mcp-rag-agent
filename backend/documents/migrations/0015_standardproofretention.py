"""No default or historical retention decisions; preserve the existing proofs."""
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


def install_retention_event_guard(apps, schema_editor):
    if schema_editor.connection.vendor != 'postgresql':
        return
    schema_editor.execute("""CREATE FUNCTION mra_standard_retention_event_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path TO pg_catalog, pg_temp AS $retention$
    BEGIN
        RAISE EXCEPTION 'standard_retention_history_immutable' USING ERRCODE='42501';
    END $retention$""")
    schema_editor.execute('REVOKE ALL ON FUNCTION mra_standard_retention_event_guard() FROM PUBLIC')
    schema_editor.execute('CREATE TRIGGER mra_standard_retention_event_guard BEFORE UPDATE OR DELETE '
                          'ON documents_standardproofretentionevent FOR EACH ROW '
                          'EXECUTE FUNCTION mra_standard_retention_event_guard()')
    schema_editor.execute('ALTER TABLE documents_standardproofretentionevent '
                          'ENABLE ALWAYS TRIGGER mra_standard_retention_event_guard')


def remove_retention_event_guard(apps, schema_editor):
    if schema_editor.connection.vendor == 'postgresql':
        schema_editor.execute('DROP TRIGGER mra_standard_retention_event_guard ON documents_standardproofretentionevent')
        schema_editor.execute('DROP FUNCTION mra_standard_retention_event_guard()')


class Migration(migrations.Migration):
    dependencies = [('documents', '0014_standardproofprojection'),
                    migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name='StandardProofRetention', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('retention_until', models.DateTimeField(blank=True, null=True)),
            ('legal_hold', models.BooleanField()),
            ('revision', models.PositiveBigIntegerField(default=1)),
            ('updated_at', models.DateTimeField(default=django.utils.timezone.now)),
            ('project', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='knowledge_bases.project')),
            ('version', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.documentversion')),
            ('updated_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
        ], options={'constraints': [
            models.UniqueConstraint(fields=['version', 'project'], name='standard_retention_scope_unique'),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name='standard_retention_revision_positive'),
        ]}),
        migrations.CreateModel(name='StandardProofRetentionEvent', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('revision', models.PositiveBigIntegerField()),
            ('reason', models.CharField(max_length=500)),
            ('previous', models.JSONField(default=dict)),
            ('current', models.JSONField()),
            ('created_at', models.DateTimeField(default=django.utils.timezone.now)),
            ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ('retention', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='events',
                                          to='documents.standardproofretention')),
        ], options={'constraints': [
            models.UniqueConstraint(fields=['retention', 'revision'], name='standard_retention_event_unique'),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name='standard_retention_event_revision_positive'),
            models.CheckConstraint(condition=~models.Q(reason=''), name='standard_retention_event_reason_required'),
        ]}),
        migrations.RunPython(install_retention_event_guard, remove_retention_event_guard),
    ]
