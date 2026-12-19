import uuid

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('conversation', '0006_run_creation_binding'),
        ('identity', '0004_breakglassaccount_breakglassrequest_breakglassevent_and_more'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name='ConversationControlTask',
            fields=[
                ('id', models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
                ('identity_revision', models.PositiveBigIntegerField()),
                ('mfa_revision', models.PositiveBigIntegerField()),
                ('machine_revision', models.PositiveBigIntegerField()),
                ('credential_revision', models.PositiveBigIntegerField()),
                ('deployment_id', models.CharField(max_length=64)),
                ('scope', models.CharField(max_length=128)),
                ('action', models.CharField(max_length=16, choices=[
                    ('cancel', '取消活动运行'), ('fail', '失败收尾'), ('settle', '重试既有额度结算')])),
                ('reason_code', models.CharField(max_length=64)),
                ('snapshot', models.JSONField()),
                ('snapshot_sha256', models.CharField(max_length=64)),
                ('idempotency_key', models.CharField(max_length=128, unique=True)),
                ('expires_at', models.DateTimeField()),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('run', models.ForeignKey('conversation.conversationrun', on_delete=django.db.models.deletion.PROTECT,
                                         related_name='control_tasks')),
                ('approved_by', models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=django.db.models.deletion.PROTECT,
                                                 related_name='approved_conversation_control_tasks')),
                ('service_account', models.ForeignKey('identity.serviceaccount', on_delete=django.db.models.deletion.PROTECT)),
            ],
            options={'constraints': [
                models.CheckConstraint(condition=models.Q(action__in=['cancel', 'fail', 'settle']),
                                       name='conversation_control_action_known'),
                models.CheckConstraint(condition=models.Q(identity_revision__gte=1, mfa_revision__gte=1,
                    machine_revision__gte=1, credential_revision__gte=1),
                    name='conversation_control_revisions_positive'),
            ]}),
    ]
