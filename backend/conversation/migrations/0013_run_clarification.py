import uuid

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('conversation', '0012_project_instructions_run_text_configuration')]

    operations = [
        migrations.RemoveConstraint(model_name='conversationrun', name='conversation_run_status_known'),
        migrations.AddField(model_name='conversationrun', name='execution_deadline_at',
                            field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='conversationrun', name='concurrency_generation',
                            field=models.PositiveBigIntegerField(default=1)),
        migrations.AlterField(model_name='conversationrun', name='status',
            field=models.CharField(choices=[('queued', '排队'), ('running', '运行中'),
                ('awaiting_input', '等待补充'), ('completed', '完成'), ('cancelled', '已取消'),
                ('failed', '失败')], default='queued', max_length=16)),
        migrations.AddConstraint(model_name='conversationrun', constraint=models.CheckConstraint(
            condition=models.Q(status__in=['queued', 'running', 'awaiting_input', 'completed', 'cancelled', 'failed']),
            name='conversation_run_status_known')),
        migrations.AddConstraint(model_name='conversationrun', constraint=models.CheckConstraint(
            condition=models.Q(concurrency_generation__gte=1), name='conversation_concurrency_generation_positive')),
        migrations.CreateModel(name='ConversationClarification', fields=[
            ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ('revision', models.PositiveBigIntegerField(default=1)),
            ('kind', models.CharField(choices=[('comparison_scope', '比较对象'), ('missing_condition', '必要条件')], max_length=24)),
            ('question', models.TextField(max_length=2000)),
            ('options', models.JSONField(default=list)),
            ('selection_min', models.PositiveSmallIntegerField(default=0)),
            ('selection_max', models.PositiveSmallIntegerField(default=0)),
            ('expires_at', models.DateTimeField()),
            ('state', models.CharField(choices=[('pending', '等待回复'), ('answered', '已回复'),
                ('cancelled', '已取消'), ('expired', '已到期')], default='pending', max_length=16)),
            ('checkpoint', models.JSONField()),
            ('checkpoint_sha256', models.CharField(max_length=64)),
            ('answer_payload', models.JSONField(blank=True, default=None, null=True)),
            ('answer_sha256', models.CharField(blank=True, default='', max_length=64)),
            ('receipt', models.JSONField(blank=True, default=None, null=True)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('answered_at', models.DateTimeField(blank=True, null=True)),
            ('run', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT,
                related_name='clarification_request', to='conversation.conversationrun')),
            ('answer_message', models.OneToOneField(blank=True, null=True,
                on_delete=django.db.models.deletion.PROTECT, related_name='clarification_answer',
                to='conversation.conversationmessage')),
        ], options={'constraints': [
            models.CheckConstraint(condition=models.Q(revision__gte=1), name='clarification_revision_positive'),
            models.CheckConstraint(condition=models.Q(kind__in=['comparison_scope', 'missing_condition']),
                name='clarification_kind_known'),
            models.CheckConstraint(condition=models.Q(state__in=['pending', 'answered', 'cancelled', 'expired']),
                name='clarification_state_known'),
            models.CheckConstraint(condition=models.Q(selection_min__lte=models.F('selection_max'), selection_max__lte=20),
                name='clarification_selection_bounded'),
            models.CheckConstraint(condition=(models.Q(kind='comparison_scope', selection_min=2, selection_max=2)
                | models.Q(kind='missing_condition', selection_min=0, selection_max=0)),
                name='clarification_kind_selection'),
            models.CheckConstraint(condition=(models.Q(state='answered', revision__gte=2,
                answer_payload__isnull=False, receipt__isnull=False, answer_message__isnull=False,
                answered_at__isnull=False) & ~models.Q(answer_sha256='')
                | ~models.Q(state='answered') & models.Q(answer_payload__isnull=True, answer_sha256='',
                    receipt__isnull=True, answer_message__isnull=True, answered_at__isnull=True)),
                name='clarification_consumption_consistent'),
        ]}),
    ]
