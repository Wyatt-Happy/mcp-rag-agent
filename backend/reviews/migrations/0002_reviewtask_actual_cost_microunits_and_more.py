import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def backfill_review_inputs(apps, schema_editor):
    ReviewTask = apps.get_model('reviews', 'ReviewTask')
    alias = schema_editor.connection.alias
    tasks = ReviewTask.objects.using(alias).select_related(
        'version__document__knowledge_base')
    for task in tasks.iterator():
        ReviewTask.objects.using(alias).filter(pk=task.pk).update(
            input_sha256=task.version.sha256,
            input_policy_version=task.version.document.knowledge_base.policy_version)


class Migration(migrations.Migration):

    dependencies = [
        ('documents', '0003_reliable_upload'),
        ('knowledge_bases', '0002_governance'),
        ('reviews', '0001_initial'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='reviewtask',
            name='actual_cost_microunits',
            field=models.PositiveBigIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='reviewtask',
            name='decided_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='reviewtask',
            name='decided_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='decided_review_tasks', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name='reviewtask',
            name='decision_details',
            field=models.JSONField(default=dict),
        ),
        migrations.AddField(
            model_name='reviewtask',
            name='estimated_cost_microunits',
            field=models.PositiveBigIntegerField(default=0),
        ),
        migrations.AddField(
            model_name='reviewtask',
            name='external_result',
            field=models.JSONField(default=dict),
        ),
        migrations.AddField(
            model_name='reviewtask',
            name='input_policy_version',
            field=models.PositiveBigIntegerField(default=1),
        ),
        migrations.AddField(
            model_name='reviewtask',
            name='input_sha256',
            field=models.CharField(default='', max_length=64),
        ),
        migrations.AddField(
            model_name='reviewtask',
            name='review_path',
            field=models.CharField(choices=[('local', '本地'), ('manual', '人工'), ('external', '外部')], default='local', max_length=16),
        ),
        migrations.RunPython(backfill_review_inputs, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='reviewtask',
            name='decision',
            field=models.CharField(choices=[('pending', '待决定'), ('accepted', '接受'), ('rejected', '驳回'), ('deferred', '延期')], default='pending', max_length=16),
        ),
        migrations.CreateModel(
            name='AdapterRelease',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('adapter_name', models.CharField(max_length=128)),
                ('version', models.CharField(max_length=64)),
                ('base_model', models.CharField(max_length=128)),
                ('dataset_fingerprint', models.CharField(max_length=64)),
                ('status', models.CharField(choices=[('staged', '待发布'), ('active', '生效'), ('superseded', '已替代'), ('rejected', '门禁拒绝'), ('rolled_back', '已回滚')], default='staged', max_length=16)),
                ('metrics', models.JSONField(default=dict)),
                ('gate_report', models.JSONField(default=dict)),
                ('activated_at', models.DateTimeField(blank=True, null=True)),
                ('rolled_back_at', models.DateTimeField(blank=True, null=True)),
                ('rollback_reason', models.CharField(blank=True, max_length=500)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('activated_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='activated_adapter_releases', to=settings.AUTH_USER_MODEL)),
                ('knowledge_base', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='knowledge_bases.knowledgebase')),
                ('previous_release', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='replacement_releases', to='reviews.adapterrelease')),
                ('rolled_back_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='rolled_back_adapter_releases', to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name='AdapterReleaseEvent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('adapter_name', models.CharField(max_length=128)),
                ('action', models.CharField(choices=[('activated', '发布'), ('rejected', '拒绝'), ('rolled_back', '回滚')], max_length=16)),
                ('details', models.JSONField(default=dict)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
                ('from_release', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='outgoing_events', to='reviews.adapterrelease')),
                ('knowledge_base', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='knowledge_bases.knowledgebase')),
                ('to_release', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='incoming_events', to='reviews.adapterrelease')),
            ],
            options={
                'ordering': ['pk'],
            },
        ),
        migrations.CreateModel(
            name='EgressPolicy',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('provider', models.CharField(max_length=128, unique=True)),
                ('enabled', models.BooleanField(default=False)),
                ('policy_version', models.PositiveBigIntegerField(default=1)),
                ('max_security_level', models.PositiveSmallIntegerField(default=0)),
                ('allowed_purposes', models.JSONField(default=list)),
                ('allowed_fields', models.JSONField(default=list)),
                ('daily_budget_microunits', models.PositiveBigIntegerField(default=0)),
                ('retention_policy', models.CharField(blank=True, max_length=200)),
                ('credential_ref', models.CharField(blank=True, max_length=200)),
                ('requires_redaction', models.BooleanField(default=True)),
                ('approved_at', models.DateTimeField(blank=True, null=True)),
                ('approved_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='approved_egress_policies', to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name='EgressAttempt',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('policy_version', models.PositiveBigIntegerField()),
                ('provider', models.CharField(max_length=128)),
                ('purpose', models.CharField(max_length=64)),
                ('payload_fields', models.JSONField(default=list)),
                ('redaction_evidence', models.CharField(max_length=200)),
                ('estimated_cost_microunits', models.PositiveBigIntegerField()),
                ('actual_cost_microunits', models.PositiveBigIntegerField(default=0)),
                ('status', models.CharField(choices=[('reserved', '已预留'), ('succeeded', '成功'), ('failed', '失败'), ('stale', '过期')], default='reserved', max_length=16)),
                ('error_code', models.CharField(blank=True, max_length=64)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('completed_at', models.DateTimeField(blank=True, null=True)),
                ('task', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='reviews.reviewtask')),
                ('policy', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='reviews.egresspolicy')),
            ],
        ),
        migrations.AddField(
            model_name='reviewtask',
            name='egress_policy',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to='reviews.egresspolicy'),
        ),
        migrations.AddConstraint(
            model_name='reviewtask',
            constraint=models.CheckConstraint(condition=models.Q(('input_policy_version__gte', 1)), name='review_policy_version_positive'),
        ),
        migrations.AddConstraint(
            model_name='reviewtask',
            constraint=models.CheckConstraint(condition=models.Q(('decision__in', ['pending', 'accepted', 'rejected', 'deferred'])), name='review_decision_known'),
        ),
        migrations.AddConstraint(
            model_name='adapterrelease',
            constraint=models.UniqueConstraint(fields=('knowledge_base', 'adapter_name', 'version'), name='adapter_release_version_unique'),
        ),
        migrations.AddConstraint(
            model_name='adapterrelease',
            constraint=models.UniqueConstraint(condition=models.Q(('status', 'active')), fields=('knowledge_base', 'adapter_name'), name='adapter_release_one_active'),
        ),
        migrations.AddConstraint(
            model_name='egresspolicy',
            constraint=models.CheckConstraint(condition=models.Q(('max_security_level__lte', 3)), name='egress_security_level_range'),
        ),
        migrations.AddConstraint(
            model_name='egresspolicy',
            constraint=models.CheckConstraint(condition=models.Q(('policy_version__gte', 1)), name='egress_policy_version_positive'),
        ),
    ]
