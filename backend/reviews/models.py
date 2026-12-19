import uuid

from django.conf import settings
from django.db import models

from documents.models import DocumentVersion
from ingestion.models import ContentChunk
from knowledge_bases.models import KnowledgeBase


class EvidenceFeedback(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', '待核验'
        ACCEPTED = 'accepted', '核验通过'
        REJECTED = 'rejected', '驳回'

    class Category(models.TextChoices):
        CONTENT = 'content', '内容问题'
        LOCATOR = 'locator', '定位问题'
        QUALITY = 'quality', '解析质量'
        OTHER = 'other', '其他问题'

    chunk = models.ForeignKey(ContentChunk, on_delete=models.PROTECT)
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                     related_name='submitted_evidence_feedback')
    submission_key = models.UUIDField()
    category = models.CharField(max_length=16, choices=Category.choices)
    notes = models.CharField(max_length=2000)
    source_sha256 = models.CharField(max_length=64)
    policy_version = models.PositiveBigIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    revision = models.PositiveBigIntegerField(default=1)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                    null=True, blank=True, related_name='reviewed_evidence_feedback')
    review_notes = models.CharField(max_length=500, blank=True)
    reprocess_task = models.OneToOneField('ingestion.ParseTask', on_delete=models.PROTECT,
                                         null=True, blank=True, related_name='source_feedback')
    reprocess_identity_revision = models.PositiveBigIntegerField(null=True, blank=True)
    content_retired_at = models.DateTimeField(null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['submitted_by', 'submission_key'],
                                    name='feedback_user_submission_unique'),
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'accepted', 'rejected']),
                                   name='feedback_status_known'),
            models.CheckConstraint(condition=models.Q(category__in=['content', 'locator', 'quality', 'other']),
                                   name='feedback_category_known'),
            models.CheckConstraint(condition=models.Q(revision__gte=1, policy_version__gte=1),
                                   name='feedback_revisions_positive'),
        ]


class EgressPolicy(models.Model):
    provider = models.CharField(max_length=128, unique=True)
    enabled = models.BooleanField(default=False)
    policy_version = models.PositiveBigIntegerField(default=1)
    max_security_level = models.PositiveSmallIntegerField(default=0)
    allowed_purposes = models.JSONField(default=list)
    allowed_fields = models.JSONField(default=list)
    daily_budget_microunits = models.PositiveBigIntegerField(default=0)
    retention_policy = models.CharField(max_length=200, blank=True)
    credential_ref = models.CharField(max_length=200, blank=True)
    requires_redaction = models.BooleanField(default=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
        related_name='approved_egress_policies')
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(max_security_level__lte=3),
                name='egress_security_level_range'),
            models.CheckConstraint(
                condition=models.Q(policy_version__gte=1),
                name='egress_policy_version_positive'),
        ]


class ReviewTask(models.Model):
    class Decision(models.TextChoices):
        PENDING = 'pending', '待决定'
        ACCEPTED = 'accepted', '接受'
        REJECTED = 'rejected', '驳回'
        DEFERRED = 'deferred', '延期'

    class Path(models.TextChoices):
        LOCAL = 'local', '本地'
        MANUAL = 'manual', '人工'
        EXTERNAL = 'external', '外部'

    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT)
    kind = models.CharField(max_length=32)
    model_name = models.CharField(max_length=128)
    prompt_version = models.CharField(max_length=64)
    input_sha256 = models.CharField(max_length=64, default='')
    input_policy_version = models.PositiveBigIntegerField(default=1)
    estimated_cost_microunits = models.PositiveBigIntegerField(default=0)
    actual_cost_microunits = models.PositiveBigIntegerField(default=0)
    review_path = models.CharField(max_length=16, choices=Path.choices, default=Path.LOCAL)
    decision = models.CharField(
        max_length=16, choices=Decision.choices, default=Decision.PENDING)
    decision_details = models.JSONField(default=dict)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
        related_name='decided_review_tasks')
    decided_at = models.DateTimeField(null=True, blank=True)
    external_allowed = models.BooleanField(default=False)
    egress_policy = models.ForeignKey(
        EgressPolicy, null=True, blank=True, on_delete=models.PROTECT)
    external_result = models.JSONField(default=dict)
    content_retired_at = models.DateTimeField(null=True, blank=True)
    # A reviewer or scanner can advance this revision without changing the
    # immutable source snapshot. Clients must echo it for retries and for any
    # task that has already been deferred.
    revision = models.PositiveBigIntegerField(default=1)
    retry_count = models.PositiveIntegerField(default=0)
    retry_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['version', 'kind', 'model_name', 'prompt_version',
                        'input_policy_version'],
                name='review_task_input_unique'),
            models.CheckConstraint(
                condition=models.Q(input_policy_version__gte=1),
                name='review_policy_version_positive'),
            models.CheckConstraint(
                condition=models.Q(decision__in=['pending', 'accepted', 'rejected', 'deferred']),
                name='review_decision_known'),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1),
                name='review_revision_positive'),
        ]


class ReviewAttempt(models.Model):
    """Append-only result snapshot for each local/manual review attempt."""

    class Status(models.TextChoices):
        COMPLETED = 'completed', '已完成'
        DEFERRED = 'deferred', '已延期'

    task = models.ForeignKey(ReviewTask, on_delete=models.PROTECT, related_name='attempts')
    attempt_number = models.PositiveIntegerField()
    input_sha256 = models.CharField(max_length=64)
    input_policy_version = models.PositiveBigIntegerField()
    review_path = models.CharField(max_length=16, choices=ReviewTask.Path.choices)
    decision = models.CharField(max_length=16, choices=ReviewTask.Decision.choices)
    status = models.CharField(max_length=16, choices=Status.choices)
    details_sha256 = models.CharField(max_length=64)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name='review_attempts')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['task', 'attempt_number'], name='review_attempt_number_unique'),
            models.CheckConstraint(
                condition=models.Q(attempt_number__gte=1),
                name='review_attempt_number_positive'),
        ]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError('Review attempts are append-only')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Review attempts are append-only')


class ReviewAttemptContent(models.Model):
    """可退役的审核正文；不可变事件只保留身份及正文摘要。"""
    attempt = models.OneToOneField(ReviewAttempt, on_delete=models.PROTECT, related_name='content')
    details = models.JSONField(default=dict)
    content_retired_at = models.DateTimeField(null=True, blank=True)


class ReviewRetirement(models.Model):
    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT, related_name='review_retirements')
    deletion = models.ForeignKey('documents.DocumentDeletion', on_delete=models.PROTECT, related_name='review_retirements')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='review_retirements')
    asset_fingerprint = models.CharField(max_length=64)
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['version', 'asset_fingerprint'],
                                               name='review_retirement_asset_unique')]

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk is not None and type(self).objects.filter(pk=self.pk).exists()):
            raise ValueError('Review retirement records are immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Review retirement records are immutable')


class ReviewScanState(models.Model):
    """Durable scope for one bounded daily scan configuration."""

    knowledge_base = models.ForeignKey(KnowledgeBase, on_delete=models.PROTECT)
    model_name = models.CharField(max_length=128)
    prompt_version = models.CharField(max_length=64)
    policy_version = models.PositiveBigIntegerField()
    document_cursor = models.PositiveBigIntegerField(default=0)
    graph_cursor = models.PositiveBigIntegerField(default=0)
    feedback_cursor = models.PositiveBigIntegerField(default=0)
    artifact_cursor = models.PositiveBigIntegerField(default=0)
    last_started_at = models.DateTimeField(null=True, blank=True)
    last_completed_at = models.DateTimeField(null=True, blank=True)
    last_batch_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['knowledge_base', 'model_name', 'prompt_version', 'policy_version'],
                name='review_scan_scope_unique'),
            models.CheckConstraint(
                condition=models.Q(policy_version__gte=1),
                name='review_scan_policy_positive'),
        ]


class ReviewScanReceipt(models.Model):
    """Idempotent source receipt; source rows are never re-enqueued in a scope."""

    state = models.ForeignKey(ReviewScanState, on_delete=models.PROTECT, related_name='receipts')
    source = models.CharField(max_length=24)
    source_id = models.PositiveBigIntegerField()
    task = models.ForeignKey(ReviewTask, on_delete=models.PROTECT, related_name='scan_receipts')
    source_sha256 = models.CharField(max_length=64, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['state', 'source', 'source_id'], name='review_scan_receipt_unique'),
            models.CheckConstraint(
                condition=models.Q(source_id__gte=1), name='review_scan_source_positive'),
        ]


class EgressAttempt(models.Model):
    class Status(models.TextChoices):
        RESERVED = 'reserved', '已预留'
        SUCCEEDED = 'succeeded', '成功'
        FAILED = 'failed', '失败'
        STALE = 'stale', '过期'

    task = models.ForeignKey(ReviewTask, on_delete=models.PROTECT)
    policy = models.ForeignKey(EgressPolicy, on_delete=models.PROTECT)
    policy_version = models.PositiveBigIntegerField()
    provider = models.CharField(max_length=128)
    purpose = models.CharField(max_length=64)
    payload_fields = models.JSONField(default=list)
    redaction_evidence = models.CharField(max_length=200)
    estimated_cost_microunits = models.PositiveBigIntegerField()
    actual_cost_microunits = models.PositiveBigIntegerField(default=0)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RESERVED)
    error_code = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)


class TrainingDataset(models.Model):
    """Immutable, permission-scoped snapshot of approved training rows."""

    class Status(models.TextChoices):
        READY = 'ready', '可训练'
        REVOKED = 'revoked', '已撤回'

    knowledge_base = models.ForeignKey(KnowledgeBase, on_delete=models.PROTECT)
    name = models.CharField(max_length=128)
    version = models.PositiveIntegerField()
    source_ref = models.CharField(max_length=256)
    dataset_fingerprint = models.CharField(max_length=64)
    policy_version = models.PositiveBigIntegerField()
    manifest = models.JSONField(default=dict)
    content_retired_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.READY)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name='created_training_datasets')
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoke_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['knowledge_base', 'name', 'version'],
                name='training_dataset_version_unique'),
            models.CheckConstraint(
                condition=models.Q(version__gte=1, policy_version__gte=1),
                name='training_dataset_versions_positive'),
            models.CheckConstraint(
                condition=models.Q(status__in=['ready', 'revoked']),
                name='training_dataset_status_known'),
        ]


class TrainingSample(models.Model):
    """不可变训练行身份及原正文哈希；可退役正文在独立记录中。"""

    dataset = models.ForeignKey(
        TrainingDataset, on_delete=models.PROTECT, related_name='samples')
    split = models.CharField(max_length=16)
    row_index = models.PositiveIntegerField()
    source_version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT)
    source_sha256 = models.CharField(max_length=64)
    content_sha256 = models.CharField(max_length=64)
    authorization_policy_version = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['dataset', 'split', 'row_index'],
                name='training_sample_row_unique'),
            models.CheckConstraint(
                condition=models.Q(row_index__gte=0, authorization_policy_version__gte=1),
                name='training_sample_indexes_positive'),
            models.CheckConstraint(
                condition=models.Q(split__in=['train', 'validation', 'test']),
                name='training_sample_split_known'),
        ]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError('Training samples are immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Training samples are immutable')


class TrainingSampleContent(models.Model):
    sample = models.OneToOneField(TrainingSample, on_delete=models.PROTECT, related_name='content')
    document_family = models.CharField(max_length=256)
    text = models.TextField()
    authorization_ref = models.CharField(max_length=256)
    metadata = models.JSONField(default=dict)
    content_retired_at = models.DateTimeField(null=True, blank=True)


class TrainingRetirement(models.Model):
    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT, related_name='training_retirements')
    deletion = models.ForeignKey('documents.DocumentDeletion', on_delete=models.PROTECT, related_name='training_retirements')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='training_retirements')
    asset_fingerprint = models.CharField(max_length=64)
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['version', 'asset_fingerprint'], name='training_retirement_asset_unique')]

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk is not None and type(self).objects.filter(pk=self.pk).exists()):
            raise ValueError('Training retirement records are immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Training retirement records are immutable')


class TrainingRun(models.Model):
    """Durable training execution record bound to one dataset snapshot."""

    class Status(models.TextChoices):
        QUEUED = 'queued', '排队'
        RUNNING = 'running', '运行中'
        SUCCEEDED = 'succeeded', '成功'
        FAILED = 'failed', '失败'
        CANCELLED = 'cancelled', '已取消'

    dataset = models.ForeignKey(
        TrainingDataset, on_delete=models.PROTECT, related_name='training_runs')
    adapter_name = models.CharField(max_length=128)
    base_model = models.CharField(max_length=128)
    method = models.CharField(max_length=16, default='lora')
    dataset_fingerprint = models.CharField(max_length=64)
    dataset_policy_version = models.PositiveBigIntegerField()
    config = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    metrics = models.JSONField(default=dict)
    artifact_ref = models.CharField(max_length=500, blank=True)
    artifact_sha256 = models.CharField(max_length=64, blank=True)
    error_code = models.CharField(max_length=64, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name='created_training_runs')
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    content_retired_at = models.DateTimeField(null=True, blank=True)
    retired_content_sha256 = models.CharField(max_length=64, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status__in=['queued', 'running', 'succeeded', 'failed', 'cancelled']),
                name='training_run_status_known'),
            models.CheckConstraint(
                condition=models.Q(dataset_policy_version__gte=1),
                name='training_run_policy_positive'),
        ]


class TrainingExecution(models.Model):
    """One frozen supervisor ownership identity per run; status is not exit proof."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    run = models.OneToOneField(TrainingRun, on_delete=models.PROTECT, related_name='execution')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name='training_executions')
    identity_revision = models.PositiveBigIntegerField()
    service_account = models.ForeignKey('identity.ServiceAccount', on_delete=models.PROTECT)
    machine_revision = models.PositiveBigIntegerField()
    credential_revision = models.PositiveBigIntegerField()
    runner_id = models.CharField(max_length=64)
    snapshot = models.JSONField(default=dict)
    snapshot_sha256 = models.CharField(max_length=64)
    state = models.CharField(max_length=16, default='claimed', choices=[
        ('claimed', '已认领'), ('running', '监督中'), ('exited', '退出已观察'),
        ('cancelled', '启动前取消'), ('unknown', '退出未知')])
    cancel_requested_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(state__in=['claimed', 'running', 'exited', 'cancelled', 'unknown']),
                                   name='training_execution_state_known'),
            models.CheckConstraint(condition=models.Q(identity_revision__gte=1, machine_revision__gte=1,
                                                       credential_revision__gte=1),
                                   name='training_execution_revisions_positive'),
            models.CheckConstraint(condition=(models.Q(state__in=['claimed', 'cancelled'], started_at__isnull=True)
                                               | models.Q(state__in=['running', 'exited', 'unknown'], started_at__isnull=False)),
                                   name='training_execution_start_consistent'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            original = type(self).objects.get(pk=self.pk)
            frozen = ('run_id', 'actor_id', 'identity_revision', 'service_account_id', 'machine_revision',
                      'credential_revision', 'runner_id', 'snapshot', 'snapshot_sha256', 'created_at')
            if any(getattr(original, name) != getattr(self, name) for name in frozen):
                raise ValueError('Training execution ownership is immutable')
            if original.started_at is not None and self.started_at != original.started_at:
                raise ValueError('Training execution start identity is immutable')
            if original.cancel_requested_at is not None and self.cancel_requested_at != original.cancel_requested_at:
                raise ValueError('Training execution cancellation is immutable')
            allowed = {'claimed': {'claimed', 'running', 'cancelled'}, 'running': {'running', 'exited', 'unknown'},
                       'exited': {'exited'}, 'cancelled': {'cancelled'}, 'unknown': {'unknown'}}
            if self.state not in allowed.get(original.state, set()):
                raise ValueError('Training execution cannot be restarted')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Training execution ownership is immutable')


class TrainingExecutionEvent(models.Model):
    """Append-only, content-free execution audit, written with each transition."""

    execution = models.ForeignKey(TrainingExecution, on_delete=models.PROTECT, related_name='events')
    action = models.CharField(max_length=32)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    snapshot_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['execution', 'action'], name='training_execution_action_unique')]

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk is not None and type(self).objects.filter(pk=self.pk).exists()):
            raise ValueError('Training execution events are immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Training execution events are immutable')


class TrainingExitReceipt(models.Model):
    """An observed direct-child exit and reclaimed temporary workspace, not GPU proof."""

    execution = models.OneToOneField(TrainingExecution, on_delete=models.PROTECT, related_name='exit_receipt')
    snapshot_sha256 = models.CharField(max_length=64)
    boundary = models.CharField(max_length=32, default='direct_child')
    returncode = models.BigIntegerField()
    outcome = models.CharField(max_length=32, choices=[
        ('synthetic_completed', '合成执行结束'), ('cancelled', '取消后退出'),
        ('timed_out', '超时后退出'), ('output_limited', '输出超限后退出'),
        ('failed', '执行失败后退出'), ('stale', '结果失效后退出')])
    stdout_sha256 = models.CharField(max_length=64)
    stderr_sha256 = models.CharField(max_length=64)
    workspace_removed = models.BooleanField(default=True)
    exited_at = models.DateTimeField()
    receipt_sha256 = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(boundary='direct_child', workspace_removed=True),
                                   name='training_exit_boundary_known'),
            models.CheckConstraint(condition=models.Q(returncode__gte=-(2**31), returncode__lte=2**32 - 1),
                                   name='training_exit_code_native_range'),
            models.CheckConstraint(condition=models.Q(outcome__in=['synthetic_completed', 'cancelled', 'timed_out',
                                                                   'output_limited', 'failed', 'stale']),
                                   name='training_exit_outcome_known'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk is not None and type(self).objects.filter(pk=self.pk).exists()):
            raise ValueError('Training exit receipts are immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Training exit receipts are immutable')


class TrainingEmptyIntent(models.Model):
    """Frozen approval to verify one synthetic run's empty package namespace."""

    deletion = models.ForeignKey('documents.DocumentDeletion', on_delete=models.PROTECT)
    run = models.ForeignKey(TrainingRun, on_delete=models.PROTECT, related_name='empty_cleanup_intents')
    execution = models.ForeignKey(TrainingExecution, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    approval_revision = models.PositiveBigIntegerField()
    binding = models.JSONField(default=dict)
    binding_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['deletion', 'run', 'approval_revision'], name='training_empty_intent_unique'),
            models.CheckConstraint(condition=models.Q(approval_revision__gte=1), name='training_empty_revision_positive'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk is not None and type(self).objects.filter(pk=self.pk).exists()):
            raise ValueError('Training empty intents are immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Training empty intents are immutable')


class TrainingEmptyReceipt(models.Model):
    """Append-only empty observation; this is never a weight deletion receipt."""

    intent = models.OneToOneField(TrainingEmptyIntent, on_delete=models.PROTECT, related_name='empty_receipt')
    binding_sha256 = models.CharField(max_length=64)
    action = models.CharField(max_length=32, default='verified_empty')
    object_count = models.PositiveBigIntegerField(default=0)
    byte_count = models.PositiveBigIntegerField(default=0)
    verified_at = models.DateTimeField()
    receipt_sha256 = models.CharField(max_length=64)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(action='verified_empty', object_count=0, byte_count=0),
                                              name='training_empty_receipt_zero')]

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk is not None and type(self).objects.filter(pk=self.pk).exists()):
            raise ValueError('Training empty receipts are immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Training empty receipts are immutable')


class AdapterRelease(models.Model):
    class Status(models.TextChoices):
        STAGED = 'staged', '待发布'
        ACTIVE = 'active', '生效'
        SUPERSEDED = 'superseded', '已替代'
        REJECTED = 'rejected', '门禁拒绝'
        ROLLED_BACK = 'rolled_back', '已回滚'

    knowledge_base = models.ForeignKey(KnowledgeBase, on_delete=models.PROTECT)
    adapter_name = models.CharField(max_length=128)
    version = models.CharField(max_length=64)
    base_model = models.CharField(max_length=128)
    dataset_fingerprint = models.CharField(max_length=64)
    artifact_sha256 = models.CharField(max_length=64, blank=True)
    dataset = models.ForeignKey(
        TrainingDataset, null=True, blank=True, on_delete=models.PROTECT,
        related_name='adapter_releases')
    training_run = models.ForeignKey(
        TrainingRun, null=True, blank=True, on_delete=models.PROTECT,
        related_name='adapter_releases')
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.STAGED)
    metrics = models.JSONField(default=dict)
    gate_report = models.JSONField(default=dict)
    previous_release = models.ForeignKey(
        'self', null=True, blank=True, on_delete=models.PROTECT,
        related_name='replacement_releases')
    activated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
        related_name='activated_adapter_releases')
    activated_at = models.DateTimeField(null=True, blank=True)
    rolled_back_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
        related_name='rolled_back_adapter_releases')
    rolled_back_at = models.DateTimeField(null=True, blank=True)
    rollback_reason = models.CharField(max_length=500, blank=True)
    content_retired_at = models.DateTimeField(null=True, blank=True)
    retired_content_sha256 = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['knowledge_base', 'adapter_name', 'version'],
                name='adapter_release_version_unique'),
            models.UniqueConstraint(
                fields=['knowledge_base', 'adapter_name'],
                condition=models.Q(status='active'),
                name='adapter_release_one_active'),
        ]


class AdapterReleaseEvent(models.Model):
    class Action(models.TextChoices):
        ACTIVATED = 'activated', '发布'
        REJECTED = 'rejected', '拒绝'
        ROLLED_BACK = 'rolled_back', '回滚'

    knowledge_base = models.ForeignKey(KnowledgeBase, on_delete=models.PROTECT)
    adapter_name = models.CharField(max_length=128)
    action = models.CharField(max_length=16, choices=Action.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    from_release = models.ForeignKey(
        AdapterRelease, null=True, blank=True, on_delete=models.PROTECT,
        related_name='outgoing_events')
    to_release = models.ForeignKey(
        AdapterRelease, null=True, blank=True, on_delete=models.PROTECT,
        related_name='incoming_events')
    details_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['pk']

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError('Adapter release events are append-only')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Adapter release events are append-only')


class AdapterReleaseEventContent(models.Model):
    event = models.OneToOneField(AdapterReleaseEvent, on_delete=models.PROTECT, related_name='content')
    details = models.JSONField(default=dict)
    content_retired_at = models.DateTimeField(null=True, blank=True)
