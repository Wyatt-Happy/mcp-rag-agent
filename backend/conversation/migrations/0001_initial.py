import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('knowledge_bases', '0002_governance'),
    ]
    operations = [
        migrations.CreateModel(
            name='Conversation',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('knowledge_base', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                                     to='knowledge_bases.knowledgebase')),
                ('owner', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                            related_name='conversations',
                                            to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name='ConversationRun',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name='ID')),
                ('question', models.TextField()),
                ('status', models.CharField(choices=[
                    ('queued', '排队'), ('running', '运行中'), ('completed', '完成'),
                    ('cancelled', '已取消'), ('failed', '失败')],
                    default='queued', max_length=16)),
                ('token_budget', models.PositiveIntegerField(default=512)),
                ('policy_version', models.PositiveBigIntegerField(default=1)),
                ('answer', models.TextField(blank=True)),
                ('citations', models.JSONField(default=list)),
                ('error_code', models.CharField(blank=True, max_length=64)),
                ('last_event_sequence', models.PositiveIntegerField(default=0)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('started_at', models.DateTimeField(blank=True, null=True)),
                ('completed_at', models.DateTimeField(blank=True, null=True)),
                ('conversation', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                                   related_name='runs',
                                                   to='conversation.conversation')),
            ],
            options={'constraints': [models.CheckConstraint(
                condition=models.Q(status__in=[
                    'queued', 'running', 'completed', 'cancelled', 'failed']),
                name='conversation_run_status_known')]},
        ),
        migrations.CreateModel(
            name='ConversationMessage',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name='ID')),
                ('sequence', models.PositiveIntegerField()),
                ('role', models.CharField(choices=[('user', '用户'), ('assistant', '助手')],
                                          max_length=16)),
                ('content', models.TextField()),
                ('citations', models.JSONField(default=list)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('conversation', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                                   related_name='messages',
                                                   to='conversation.conversation')),
            ],
            options={'constraints': [models.UniqueConstraint(
                fields=('conversation', 'sequence'),
                name='conversation_message_sequence_unique')]},
        ),
        migrations.CreateModel(
            name='StreamEvent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name='ID')),
                ('sequence', models.PositiveIntegerField()),
                ('event_type', models.CharField(max_length=32)),
                ('payload', models.JSONField(default=dict)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('run', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                          related_name='events',
                                          to='conversation.conversationrun')),
            ],
            options={'constraints': [models.UniqueConstraint(
                fields=('run', 'sequence'), name='stream_event_sequence_unique')]},
        ),
    ]
