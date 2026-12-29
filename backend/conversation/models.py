from django.conf import settings
import uuid
from django.db import models
from django.utils import timezone

from knowledge_bases.models import KnowledgeBase


def default_conversation_scope():
    return {'version': 1, 'mode': 'all'}


class ConversationProject(models.Model):
    """本人对话的组织容器；不赋予文件或后台项目权限。"""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name='conversation_projects')
    name = models.CharField(max_length=160)
    instructions = models.TextField(blank=True, default='')
    scope_definition = models.JSONField(default=default_conversation_scope)
    revision = models.PositiveBigIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=models.Q(revision__gte=1), name='conversation_project_revision_positive')]


class Conversation(models.Model):
    """对话记忆的所有者和知识库范围。"""

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name='conversations')
    knowledge_base = models.ForeignKey(KnowledgeBase, on_delete=models.PROTECT,
                                      null=True, blank=True)
    conversation_project = models.ForeignKey(ConversationProject, on_delete=models.PROTECT,
                                            related_name='conversations', null=True, blank=True)
    scope_definition = models.JSONField(default=default_conversation_scope)
    revision = models.PositiveBigIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=models.Q(revision__gte=1), name='conversation_revision_positive')]


class ConversationMessage(models.Model):
    class Role(models.TextChoices):
        USER = 'user', '用户'
        ASSISTANT = 'assistant', '助手'

    conversation = models.ForeignKey(Conversation, on_delete=models.PROTECT,
                                     related_name='messages')
    run = models.ForeignKey('ConversationRun', on_delete=models.PROTECT,
                            related_name='messages', null=True, blank=True)
    sequence = models.PositiveIntegerField()
    role = models.CharField(max_length=16, choices=Role.choices)
    content = models.TextField()
    citations = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['conversation', 'sequence'], name='conversation_message_sequence_unique')]


class ConversationRun(models.Model):
    class TaskKind(models.TextChoices):
        QA = 'qa', '问答'
        COMPARE = 'compare', '资料比较'

    class ScopeMode(models.TextChoices):
        SINGLE = 'single', '单库'
        AUTO = 'auto', '自动范围'

    class SourceState(models.TextChoices):
        UNKNOWN = 'unknown', '历史来源未知'
        PENDING = 'pending', '来源尚未冻结'
        EMPTY = 'empty', '明确无来源'
        BOUND = 'bound', '来源已冻结'

    class Status(models.TextChoices):
        QUEUED = 'queued', '排队'
        RUNNING = 'running', '运行中'
        AWAITING_INPUT = 'awaiting_input', '等待补充'
        COMPLETED = 'completed', '完成'
        CANCELLED = 'cancelled', '已取消'
        FAILED = 'failed', '失败'

    conversation = models.ForeignKey(Conversation, on_delete=models.PROTECT,
                                     related_name='runs')
    scope_mode = models.CharField(max_length=16, choices=ScopeMode.choices,
                                  default=ScopeMode.SINGLE)
    scope_snapshot = models.JSONField(default=dict, blank=True)
    task_kind = models.CharField(max_length=16, choices=TaskKind.choices, default=TaskKind.QA)
    text_configuration_snapshot = models.JSONField(null=True, default=None, blank=True)
    question = models.TextField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    token_budget = models.PositiveIntegerField(default=512)
    policy_version = models.PositiveBigIntegerField(default=1)
    model_configuration = models.JSONField(default=dict)
    temporal_mode = models.CharField(max_length=16, default='current')
    query_as_of = models.DateTimeField(default=timezone.now)
    applicability_context = models.JSONField(default=dict, blank=True)
    standard_source_contexts = models.JSONField(default=dict, blank=True)
    answer = models.TextField(blank=True)
    citations = models.JSONField(default=list)
    error_code = models.CharField(max_length=64, blank=True)
    source_version_ids = models.JSONField(null=True, default=None, blank=True)
    creation_binding = models.JSONField(default=dict, blank=True)
    source_state = models.CharField(max_length=16, choices=SourceState.choices,
                                    default=SourceState.UNKNOWN)
    content_retired_at = models.DateTimeField(null=True, blank=True)
    last_event_sequence = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    execution_deadline_at = models.DateTimeField(null=True, blank=True)
    concurrency_generation = models.PositiveBigIntegerField(default=1)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=models.Q(status__in=['queued', 'running', 'awaiting_input', 'completed', 'cancelled', 'failed']),
            name='conversation_run_status_known'), models.CheckConstraint(
            condition=models.Q(concurrency_generation__gte=1),
            name='conversation_concurrency_generation_positive'), models.CheckConstraint(
            condition=models.Q(source_state__in=['unknown', 'pending', 'empty', 'bound']),
            name='conversation_source_state_known'), models.CheckConstraint(
            condition=models.Q(task_kind__in=['qa', 'compare']),
            name='conversation_task_kind_known'), models.CheckConstraint(
            condition=models.Q(task_kind='qa') | models.Q(scope_mode='auto'),
            name='conversation_compare_auto_only')]


class ConversationExecution(models.Model):
    run = models.OneToOneField(ConversationRun, on_delete=models.CASCADE, primary_key=True)
    generation = models.PositiveBigIntegerField()
    lease_expires_at = models.DateTimeField()
    checkpoint = models.JSONField(default=dict, blank=True)


class ConversationClarification(models.Model):
    """A clarification attached to the original run and, for QA, one task."""

    class Kind(models.TextChoices):
        COMPARISON_SCOPE = 'comparison_scope', '比较对象'
        MISSING_CONDITION = 'missing_condition', '必要条件'

    class State(models.TextChoices):
        PENDING = 'pending', '等待回复'
        ANSWERED = 'answered', '已回复'
        CANCELLED = 'cancelled', '已取消'
        EXPIRED = 'expired', '已到期'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(ConversationRun, on_delete=models.PROTECT,
                            related_name='clarification_request')
    task_id = models.PositiveSmallIntegerField(default=0, db_default=0)
    revision = models.PositiveBigIntegerField(default=1)
    kind = models.CharField(max_length=24, choices=Kind.choices)
    question = models.TextField(max_length=2000)
    options = models.JSONField(default=list)
    selection_min = models.PositiveSmallIntegerField(default=0)
    selection_max = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField()
    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    checkpoint = models.JSONField()
    checkpoint_sha256 = models.CharField(max_length=64)
    answer_payload = models.JSONField(null=True, default=None, blank=True)
    answer_sha256 = models.CharField(max_length=64, blank=True, default='')
    answer_message = models.OneToOneField(ConversationMessage, on_delete=models.PROTECT,
        null=True, blank=True, related_name='clarification_answer')
    receipt = models.JSONField(null=True, default=None, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['run', 'task_id'], name='clarification_run_task_unique'),
            models.UniqueConstraint(fields=['run'], condition=models.Q(state='pending'),
                                    name='clarification_one_pending_per_run'),
            models.CheckConstraint(condition=models.Q(revision__gte=1),
                                   name='clarification_revision_positive'),
            models.CheckConstraint(condition=models.Q(kind__in=['comparison_scope', 'missing_condition']),
                                   name='clarification_kind_known'),
            models.CheckConstraint(condition=models.Q(state__in=['pending', 'answered', 'cancelled', 'expired']),
                                   name='clarification_state_known'),
            models.CheckConstraint(condition=models.Q(selection_min__lte=models.F('selection_max'),
                selection_max__lte=20), name='clarification_selection_bounded'),
            models.CheckConstraint(condition=(
                models.Q(kind='comparison_scope', selection_min=2, selection_max=2)
                | models.Q(kind='missing_condition', selection_min=0, selection_max=0)),
                name='clarification_kind_selection'),
            models.CheckConstraint(condition=(
                models.Q(state='answered', revision__gte=2, answer_payload__isnull=False,
                    receipt__isnull=False, answer_message__isnull=False, answered_at__isnull=False)
                & ~models.Q(answer_sha256='')
                | ~models.Q(state='answered') & models.Q(answer_payload__isnull=True,
                    answer_sha256='', receipt__isnull=True, answer_message__isnull=True,
                    answered_at__isnull=True)), name='clarification_consumption_consistent'),
        ]


class StreamEvent(models.Model):
    run = models.ForeignKey(ConversationRun, on_delete=models.PROTECT,
                            related_name='events')
    sequence = models.PositiveIntegerField()
    event_type = models.CharField(max_length=32)
    payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['run', 'sequence'], name='stream_event_sequence_unique')]


class EvidenceReceipt(models.Model):
    """Private evidence identity for a completed turn. No content or grants."""

    # PostgreSQL enforces physical cascades without exposing a DELETE policy.
    run = models.OneToOneField(ConversationRun, on_delete=models.CASCADE, db_constraint=False,
                               primary_key=True, related_name='+')
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, db_constraint=False, related_name='+')
    digest = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)


class RunReplay(models.Model):
    """终态运行的不可变元数据；不包含正文、网络地址或凭证。"""

    run = models.OneToOneField(ConversationRun, on_delete=models.PROTECT,
                              related_name='replay_record')
    manifest = models.JSONField()
    sources = models.JSONField(default=list)
    limitations = models.JSONField(default=list)
    sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk is not None and type(self).objects.filter(pk=self.pk).exists()):
            raise ValueError('Replay record is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Replay record is immutable')


class ConversationControlTask(models.Model):
    """Approved immutable, content-free work; quota truth stays in its ledger."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.ForeignKey(ConversationRun, on_delete=models.PROTECT, related_name='control_tasks')
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                    related_name='approved_conversation_control_tasks')
    identity_revision = models.PositiveBigIntegerField()
    mfa_revision = models.PositiveBigIntegerField()
    service_account = models.ForeignKey('identity.ServiceAccount', on_delete=models.PROTECT)
    machine_revision = models.PositiveBigIntegerField()
    credential_revision = models.PositiveBigIntegerField()
    deployment_id = models.CharField(max_length=64)
    scope = models.CharField(max_length=128)
    action = models.CharField(max_length=16, choices=[
        ('cancel', '取消活动运行'), ('fail', '失败收尾'), ('settle', '重试既有额度结算')])
    reason_code = models.CharField(max_length=64)
    snapshot = models.JSONField()
    snapshot_sha256 = models.CharField(max_length=64)
    idempotency_key = models.CharField(max_length=128, unique=True)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(action__in=['cancel', 'fail', 'settle']),
                                   name='conversation_control_action_known'),
            models.CheckConstraint(condition=models.Q(identity_revision__gte=1, mfa_revision__gte=1,
                machine_revision__gte=1, credential_revision__gte=1),
                name='conversation_control_revisions_positive'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk is not None and type(self).objects.filter(pk=self.pk).exists()):
            raise ValueError('Conversation control task is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Conversation control task is immutable')
