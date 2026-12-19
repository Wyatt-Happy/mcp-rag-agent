import hashlib
import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.utils import timezone


def quarantine_before_proof_removal(apps, schema_editor):
    Execution = apps.get_model('reviews', 'TrainingExecution')
    Run = apps.get_model('reviews', 'TrainingRun')
    Library = apps.get_model('knowledge_bases', 'KnowledgeBase')
    Change = apps.get_model('knowledge_bases', 'AccessChange')
    using = schema_editor.connection.alias
    library_ids = Execution.objects.using(using).values_list('run__dataset__knowledge_base_id', flat=True).distinct()
    for library in Library.objects.using(using).filter(pk__in=library_ids).order_by('pk'):
        executions = Execution.objects.using(using).filter(run__dataset__knowledge_base_id=library.pk)
        first = executions.order_by('pk').first()
        digest, count = hashlib.sha256(), 0
        for identity, fingerprint in executions.order_by('pk').values_list('pk', 'snapshot_sha256').iterator():
            digest.update(f'{identity}:{fingerprint}\n'.encode())
            count += 1
        # A migration cannot kill the old supervisor or invent an exit proof.
        # Freeze all affected scope before removing ownership/proof tables.
        library.recovery_authorization_pending = True
        library.recovery_content_pending = True
        library.policy_version += 1
        library.save(using=using, update_fields=['recovery_authorization_pending',
                                               'recovery_content_pending', 'policy_version'])
        Change.objects.using(using).create(knowledge_base_id=library.pk, actor_id=first.actor_id,
            subject_id=first.actor_id, policy_version=library.policy_version, action='training_execution_rollback',
            details={'execution_count': count, 'executions_sha256': digest.hexdigest(), 'exit_proof_lost': True})
        Run.objects.using(using).filter(pk__in=executions.values('run_id'), status__in=['queued', 'running']).update(
            status='cancelled', error_code='training_execution_schema_rollback', completed_at=timezone.now())


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('identity', '0002_serviceaccount_serviceaccountaudit'),
        ('knowledge_bases', '0010_recovery_quarantine'),
        ('reviews', '0011_feedback_reprocessing'),
    ]

    operations = [
        migrations.CreateModel(name='TrainingExecution', fields=[
            ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ('identity_revision', models.PositiveBigIntegerField()),
            ('machine_revision', models.PositiveBigIntegerField()),
            ('credential_revision', models.PositiveBigIntegerField()),
            ('runner_id', models.CharField(max_length=64)),
            ('snapshot', models.JSONField(default=dict)),
            ('snapshot_sha256', models.CharField(max_length=64)),
            ('state', models.CharField(choices=[('claimed', '已认领'), ('running', '监督中'), ('exited', '退出已观察'),
                                              ('cancelled', '启动前取消'), ('unknown', '退出未知')], default='claimed', max_length=16)),
            ('cancel_requested_at', models.DateTimeField(blank=True, null=True)),
            ('started_at', models.DateTimeField(blank=True, null=True)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='training_executions',
                                        to=settings.AUTH_USER_MODEL)),
            ('run', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='execution', to='reviews.trainingrun')),
            ('service_account', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='identity.serviceaccount')),
        ], options={'constraints': [
            models.CheckConstraint(condition=models.Q(state__in=['claimed', 'running', 'exited', 'cancelled', 'unknown']),
                                   name='training_execution_state_known'),
            models.CheckConstraint(condition=models.Q(identity_revision__gte=1, machine_revision__gte=1, credential_revision__gte=1),
                                   name='training_execution_revisions_positive'),
            models.CheckConstraint(condition=(models.Q(state__in=['claimed', 'cancelled'], started_at__isnull=True)
                                               | models.Q(state__in=['running', 'exited', 'unknown'], started_at__isnull=False)),
                                   name='training_execution_start_consistent'),
        ]}),
        migrations.CreateModel(name='TrainingExecutionEvent', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('action', models.CharField(max_length=32)),
            ('snapshot_sha256', models.CharField(max_length=64)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('actor', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to=settings.AUTH_USER_MODEL)),
            ('execution', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='events', to='reviews.trainingexecution')),
        ], options={'constraints': [models.UniqueConstraint(fields=('execution', 'action'), name='training_execution_action_unique')]}),
        migrations.CreateModel(name='TrainingExitReceipt', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('snapshot_sha256', models.CharField(max_length=64)),
            ('boundary', models.CharField(default='direct_child', max_length=32)),
            ('returncode', models.BigIntegerField()),
            ('outcome', models.CharField(choices=[('synthetic_completed', '合成执行结束'), ('cancelled', '取消后退出'),
                                                ('timed_out', '超时后退出'), ('output_limited', '输出超限后退出'),
                                                ('failed', '执行失败后退出'), ('stale', '结果失效后退出')], max_length=32)),
            ('stdout_sha256', models.CharField(max_length=64)),
            ('stderr_sha256', models.CharField(max_length=64)),
            ('workspace_removed', models.BooleanField(default=True)),
            ('exited_at', models.DateTimeField()),
            ('receipt_sha256', models.CharField(max_length=64)),
            ('execution', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='exit_receipt', to='reviews.trainingexecution')),
        ], options={'constraints': [
            models.CheckConstraint(condition=models.Q(boundary='direct_child', workspace_removed=True), name='training_exit_boundary_known'),
            models.CheckConstraint(condition=models.Q(returncode__gte=-(2**31), returncode__lte=2**32 - 1),
                                   name='training_exit_code_native_range'),
            models.CheckConstraint(condition=models.Q(outcome__in=['synthetic_completed', 'cancelled', 'timed_out',
                                                                   'output_limited', 'failed', 'stale']), name='training_exit_outcome_known'),
        ]}),
        migrations.RunPython(migrations.RunPython.noop, quarantine_before_proof_removal),
    ]
