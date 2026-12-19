from django.conf import settings
from django.db import models


class BusinessSkill(models.Model):
    """Editable text draft; published metadata belongs to an immutable version."""

    name = models.CharField(max_length=100)
    task_kind = models.CharField(max_length=16, choices=[('qa', '问答'), ('compare', '资料比较')])
    draft_text = models.TextField()
    enabled = models.BooleanField(default=False)
    revision = models.PositiveBigIntegerField(default=1)
    published_version = models.PositiveBigIntegerField(null=True, blank=True)
    initialization_key = models.CharField(max_length=64, unique=True, null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                   null=True, blank=True, related_name='created_business_skills')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(revision__gte=1), name='business_skill_revision_positive'),
            models.CheckConstraint(condition=models.Q(task_kind__in=['qa', 'compare']), name='business_skill_task_kind_known'),
            models.CheckConstraint(condition=models.Q(published_version__isnull=True) | models.Q(published_version__gte=1),
                                   name='business_skill_published_positive'),
            models.CheckConstraint(condition=models.Q(enabled=False) | models.Q(published_version__isnull=False),
                                   name='business_skill_enabled_published'),
        ]


class BusinessSkillVersion(models.Model):
    skill = models.ForeignKey(BusinessSkill, on_delete=models.PROTECT, related_name='versions')
    version = models.PositiveBigIntegerField()
    name = models.CharField(max_length=100)
    task_kind = models.CharField(max_length=16, choices=[('qa', '问答'), ('compare', '资料比较')])
    text = models.TextField()
    sha256 = models.CharField(max_length=64)
    published_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                     related_name='published_business_skill_versions')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['skill', 'version'], name='business_skill_version_unique'),
            models.CheckConstraint(condition=models.Q(version__gte=1), name='business_skill_version_positive'),
            models.CheckConstraint(condition=models.Q(task_kind__in=['qa', 'compare']), name='business_skill_version_kind_known'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk is not None and type(self).objects.filter(pk=self.pk).exists()):
            raise ValueError('Published business skill versions are immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Published business skill versions are immutable')


class AgentRun(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', '待运行'
        RUNNING = 'running', '运行中'
        PAUSED = 'paused', '已暂停'
        CANCELLED = 'cancelled', '已取消'
        COMPLETED = 'completed', '已完成'
        FAILED = 'failed', '失败'

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    knowledge_base = models.ForeignKey('knowledge_bases.KnowledgeBase', on_delete=models.PROTECT)
    policy_version = models.PositiveBigIntegerField()
    identity_revision = models.PositiveBigIntegerField(null=True, blank=True)
    workflow = models.CharField(max_length=64, blank=True)
    workflow_input = models.JSONField(default=dict)
    workflow_result = models.JSONField(default=dict)
    execution_manifest = models.JSONField(default=dict)
    quota_reconciliation_pending = models.BooleanField(default=False)
    idempotency_key = models.CharField(max_length=128)
    request_fingerprint = models.CharField(max_length=64)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    max_steps = models.PositiveSmallIntegerField()
    max_calls = models.PositiveSmallIntegerField()
    max_tokens = models.PositiveIntegerField()
    deadline_at = models.DateTimeField()
    step_count = models.PositiveSmallIntegerField(default=0)
    call_count = models.PositiveSmallIntegerField(default=0)
    token_count = models.PositiveIntegerField(default=0)
    checkpoint = models.JSONField(default=dict)
    checkpoint_sources_known = models.BooleanField(default=False)
    content_retired_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'idempotency_key'],
                                    name='agent_run_user_idempotency_unique'),
            models.CheckConstraint(condition=models.Q(policy_version__gte=1),
                                   name='agent_run_policy_version_positive'),
            models.CheckConstraint(condition=models.Q(max_steps__gte=1, max_steps__lte=64),
                                   name='agent_run_max_steps_range'),
            models.CheckConstraint(condition=models.Q(max_calls__gte=1, max_calls__lte=32),
                                   name='agent_run_max_calls_range'),
            models.CheckConstraint(condition=models.Q(max_tokens__gte=1,
                                                       max_tokens__lte=1000000),
                                   name='agent_run_max_tokens_range'),
            models.CheckConstraint(condition=models.Q(step_count__lte=models.F('max_steps')),
                                   name='agent_run_step_budget'),
            models.CheckConstraint(condition=models.Q(call_count__lte=models.F('max_calls')),
                                   name='agent_run_call_budget'),
            models.CheckConstraint(condition=models.Q(token_count__lte=models.F('max_tokens')),
                                   name='agent_run_token_budget'),
            models.CheckConstraint(condition=models.Q(status__in=[
                'pending', 'running', 'paused', 'cancelled', 'completed', 'failed',
            ]), name='agent_run_status_known'),
        ]


class AgentToolCall(models.Model):
    class Status(models.TextChoices):
        AUTHORIZED = 'authorized', '已授权'
        COMPLETED = 'completed', '已完成'
        FAILED = 'failed', '失败'

    run = models.ForeignKey(AgentRun, on_delete=models.PROTECT, related_name='tool_calls')
    idempotency_key = models.CharField(max_length=128)
    name = models.CharField(max_length=32)
    arguments_digest = models.CharField(max_length=64)
    sequence = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.AUTHORIZED)
    result = models.JSONField(default=dict)
    source_version_ids = models.JSONField(null=True, default=None, blank=True)
    error_code = models.CharField(max_length=64, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['run', 'idempotency_key'],
                                    name='agent_tool_run_idempotency_unique'),
            models.UniqueConstraint(fields=['run', 'sequence'],
                                    name='agent_tool_run_sequence_unique'),
            models.CheckConstraint(condition=models.Q(sequence__gte=1),
                                   name='agent_tool_sequence_positive'),
            models.CheckConstraint(condition=models.Q(name__in=[
                'search', 'entity_lookup', 'pdf_search', 'read_evidence',
                'read_table', 'preview_region', 'table_calculate',
            ]),
                                   name='agent_tool_name_known'),
            models.CheckConstraint(condition=models.Q(status__in=[
                'authorized', 'completed', 'failed',
            ]), name='agent_tool_status_known'),
        ]
