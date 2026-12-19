"""No historical approvals; rollback quarantines affected searchable sources."""
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


def quarantine_on_reverse(apps, schema_editor):
    database = schema_editor.connection.alias
    Revision = apps.get_model('documents', 'StandardGovernanceRevision')
    Version = apps.get_model('documents', 'DocumentVersion')
    Event = apps.get_model('documents', 'DocumentEvent')
    affected = Revision.objects.using(database).filter(applied_revision__isnull=False).values_list('version_id', flat=True)
    for version in Version.objects.using(database).filter(pk__in=affected, status='searchable').iterator():
        version.status = 'review'
        version.governance_revision += 1
        version.save(using=database, update_fields=['status', 'governance_revision'])
        Event.objects.using(database).create(
            event_key=f'standard-governance-rollback:{version.pk}:{version.governance_revision}',
            event_type='document_governance', version=version,
            payload={'revision': version.governance_revision, 'legal_hold': version.legal_hold,
                     'domain': 'standard-governance-migration', 'operation': 'rollback_quarantine'})


class Migration(migrations.Migration):
    dependencies = [('documents', '0012_documentdeletion'),
                    ('knowledge_bases', '0010_recovery_quarantine'),
                    migrations.swappable_dependency(settings.AUTH_USER_MODEL)]

    operations = [
        migrations.CreateModel(name='StandardGovernanceRevision', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('source_sha256', models.CharField(max_length=64)),
            ('source_snapshot', models.JSONField()),
            ('source_metadata_sha256', models.CharField(max_length=64)),
            ('proposed_standard', models.JSONField()),
            ('proposed_standard_sha256', models.CharField(max_length=64)),
            ('expected_source_revision', models.PositiveBigIntegerField()),
            ('reason', models.CharField(max_length=500)),
            ('status', models.CharField(choices=[('pending', '待审核'), ('approved', '已批准'), ('rejected', '已驳回'), ('revoked', '已撤销')], default='pending', max_length=16)),
            ('record_revision', models.PositiveBigIntegerField(default=1)),
            ('approved_snapshot', models.JSONField(blank=True, null=True)),
            ('approved_metadata_sha256', models.CharField(blank=True, default='', max_length=64)),
            ('applied_revision', models.PositiveBigIntegerField(blank=True, null=True)),
            ('decided_at', models.DateTimeField(blank=True, null=True)),
            ('decision_reason', models.CharField(blank=True, default='', max_length=500)),
            ('revoked_at', models.DateTimeField(blank=True, null=True)),
            ('revocation_reason', models.CharField(blank=True, default='', max_length=500)),
            ('created_at', models.DateTimeField(default=django.utils.timezone.now)),
            ('version', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.documentversion')),
            ('requested_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='standard_governance_proposals', to=settings.AUTH_USER_MODEL)),
            ('decided_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='standard_governance_decisions', to=settings.AUTH_USER_MODEL)),
            ('revoked_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='standard_governance_revocations', to=settings.AUTH_USER_MODEL)),
        ], options={'constraints': [
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'approved', 'rejected', 'revoked']), name='standard_governance_status_known'),
            models.CheckConstraint(condition=models.Q(record_revision__gte=1, expected_source_revision__gte=1), name='standard_governance_revisions_positive'),
            models.CheckConstraint(condition=models.Q(decided_by__isnull=True) | ~models.Q(decided_by=models.F('requested_by')), name='standard_governance_independent_decider'),
        ]}),
        migrations.CreateModel(name='ProjectStandardAdoption', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('source_sha256', models.CharField(max_length=64)),
            ('standard_metadata_sha256', models.CharField(max_length=64)),
            ('project_snapshot', models.JSONField()),
            ('scope_sha256', models.CharField(max_length=64)),
            ('purpose_code', models.CharField(max_length=64)),
            ('region_code', models.CharField(max_length=64)),
            ('valid_from', models.DateTimeField()), ('valid_to', models.DateTimeField()),
            ('reason', models.CharField(max_length=500)),
            ('status', models.CharField(choices=[('pending', '待审核'), ('approved', '已批准'), ('rejected', '已驳回'), ('revoked', '已撤销')], default='pending', max_length=16)),
            ('record_revision', models.PositiveBigIntegerField(default=1)),
            ('decided_at', models.DateTimeField(blank=True, null=True)),
            ('decision_reason', models.CharField(blank=True, default='', max_length=500)),
            ('revoked_at', models.DateTimeField(blank=True, null=True)),
            ('revocation_reason', models.CharField(blank=True, default='', max_length=500)),
            ('created_at', models.DateTimeField(default=django.utils.timezone.now)),
            ('standard_revision', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.standardgovernancerevision')),
            ('project', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='knowledge_bases.project')),
            ('requested_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='standard_adoption_requests', to=settings.AUTH_USER_MODEL)),
            ('decided_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='standard_adoption_decisions', to=settings.AUTH_USER_MODEL)),
            ('revoked_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='standard_adoption_revocations', to=settings.AUTH_USER_MODEL)),
        ], options={'constraints': [
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'approved', 'rejected', 'revoked']), name='standard_adoption_status_known'),
            models.CheckConstraint(condition=models.Q(record_revision__gte=1), name='standard_adoption_revision_positive'),
            models.CheckConstraint(condition=models.Q(valid_to__gt=models.F('valid_from')), name='standard_adoption_half_open_range'),
            models.CheckConstraint(condition=models.Q(decided_by__isnull=True) | ~models.Q(decided_by=models.F('requested_by')), name='standard_adoption_independent_decider'),
        ]}),
        migrations.RunPython(migrations.RunPython.noop, quarantine_on_reverse),
    ]
