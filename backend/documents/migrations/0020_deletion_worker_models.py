"""Staged migration for task-bound deletion and storage receipts."""
import uuid

from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [
        ('documents', '0019_deletion_approval_history'),
        ('identity', '0004_breakglassaccount_breakglassrequest_breakglassevent_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='DocumentDeletionWorkerTask',
            fields=[
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('worker_id', models.CharField(max_length=128)),
                ('claim_token', models.CharField(max_length=32)),
                ('request_revision', models.PositiveBigIntegerField()),
                ('machine_revision', models.PositiveBigIntegerField()),
                ('credential_revision', models.PositiveBigIntegerField()),
                ('deployment_id', models.CharField(max_length=64)),
                ('scope', models.CharField(max_length=180)),
                ('action', models.CharField(default='delete_core', max_length=32)),
                ('snapshot', models.JSONField(default=dict)),
                ('snapshot_sha256', models.CharField(max_length=64)),
                ('request_sha256', models.CharField(blank=True, default='', max_length=64)),
                ('expires_at', models.DateTimeField()),
                ('status', models.CharField(choices=[('pending', '待执行'), ('prepared', '已准备'), ('completed', '已完成'), ('stale_completed', '旧代通知已确认'), ('blocked', '受阻')], default='pending', max_length=24)),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('completed_at', models.DateTimeField(blank=True, null=True)),
                ('approval', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.documentdeletionapproval')),
                ('deletion', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.documentdeletion')),
                ('event', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.documentevent')),
                ('service_account', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='identity.serviceaccount')),
                ('version', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.documentversion')),
            ],
            options={'constraints': [
                models.UniqueConstraint(fields=('event', 'claim_token'), name='deletion_worker_event_claim_unique'),
                models.CheckConstraint(condition=models.Q(request_revision__gte=1), name='deletion_worker_request_revision_positive'),
                models.CheckConstraint(condition=models.Q(machine_revision__gte=1, credential_revision__gte=1), name='deletion_worker_machine_revisions_positive'),
                models.CheckConstraint(condition=models.Q(action='delete_core'), name='deletion_worker_action_delete_core'),
                models.CheckConstraint(condition=models.Q(status__in=['pending', 'prepared', 'completed', 'stale_completed', 'blocked']), name='deletion_worker_status_known'),
            ]},
        ),
        migrations.CreateModel(
            name='DocumentDeletionObjectIntent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('inventory', models.JSONField()),
                ('state', models.CharField(choices=[('prepared', '已准备'), ('storage_complete', '存储已完成')], default='prepared', max_length=24)),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('approval', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.documentdeletionapproval')),
                ('deletion', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.documentdeletion')),
                ('task', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='intent', to='documents.documentdeletionworkertask')),
                ('version', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='documents.documentversion')),
            ],
            options={'constraints': [
                models.CheckConstraint(condition=models.Q(state__in=['prepared', 'storage_complete']), name='deletion_intent_state_known'),
            ]},
        ),
        migrations.CreateModel(
            name='DocumentDeletionObjectReceipt',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('receipt_key', models.CharField(max_length=128, unique=True)),
                ('object_key', models.CharField(max_length=500)),
                ('sha256', models.CharField(max_length=64)),
                ('size', models.PositiveBigIntegerField()),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('intent', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='receipts', to='documents.documentdeletionobjectintent')),
            ],
            options={'constraints': [
                models.UniqueConstraint(fields=('intent', 'object_key'), name='deletion_receipt_intent_object_unique'),
                models.CheckConstraint(condition=models.Q(size__gt=0), name='deletion_receipt_size_positive'),
            ]},
        ),
    ]
