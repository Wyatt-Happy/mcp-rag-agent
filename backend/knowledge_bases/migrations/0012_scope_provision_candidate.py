import uuid
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('knowledge_bases', '0011_authorization_audit_chain'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [migrations.CreateModel(
        name='ScopeProvisionCandidate',
        fields=[
            ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ('scope', models.CharField(max_length=16)),
            ('resource_id', models.PositiveBigIntegerField()),
            ('deployment_id', models.CharField(max_length=128)),
            ('dataset_id', models.CharField(max_length=128)),
            ('parent_id', models.PositiveBigIntegerField(blank=True, null=True)),
            ('parent_versions', models.JSONField(default=dict)),
            ('metadata', models.JSONField()), ('snapshot', models.JSONField()),
            ('snapshot_sha256', models.CharField(max_length=64)),
            ('revision', models.PositiveBigIntegerField(default=1)),
            ('created_at', models.DateTimeField()), ('expires_at', models.DateTimeField()),
            ('status', models.CharField(choices=[('pending', '待批准'), ('consumed', '已消费'), ('cancelled', '已取消'), ('expired', '已过期')], default='pending', max_length=16)),
            ('approval_sha256', models.CharField(blank=True, max_length=64)),
            ('baseline_sha256', models.CharField(blank=True, max_length=64)),
            ('consumed_at', models.DateTimeField(blank=True, null=True)),
            ('closed_at', models.DateTimeField(blank=True, null=True)),
            ('closed_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='scope_creation_closures', to=settings.AUTH_USER_MODEL)),
            ('requested_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='scope_creation_requests', to=settings.AUTH_USER_MODEL)),
            ('owner', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='scope_creation_responsibilities', to=settings.AUTH_USER_MODEL)),
            ('approved_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='scope_creation_approvals', to=settings.AUTH_USER_MODEL)),
            ('executed_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='scope_creation_executions', to=settings.AUTH_USER_MODEL)),
        ],
        options={'constraints': [
            models.UniqueConstraint(fields=('scope', 'resource_id'), name='scope_provision_reserved_id_unique'),
            models.UniqueConstraint(fields=('scope',), condition=models.Q(scope='organization', status='consumed'), name='scope_provision_one_bootstrap'),
            models.CheckConstraint(condition=models.Q(scope__in=['organization', 'project', 'knowledge_base']), name='scope_provision_known_scope'),
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'consumed', 'cancelled', 'expired']), name='scope_provision_known_status'),
            models.CheckConstraint(condition=models.Q(resource_id__gte=1, revision__gte=1), name='scope_provision_positive_versions'),
        ]},
    )]
