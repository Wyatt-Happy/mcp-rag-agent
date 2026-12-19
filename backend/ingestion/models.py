from django.conf import settings
from django.db import models
from django.utils import timezone
from documents.models import DocumentVersion


class ParseTask(models.Model):
    class Status(models.TextChoices):
        QUEUED = 'queued', '排队'
        PROCESSING = 'processing', '处理中'
        REVIEW = 'review', '待审核'
        DONE = 'done', '完成'
        FAILED = 'failed', '失败'
        CANCELLED = 'cancelled', '已取消'

    class SandboxStatus(models.TextChoices):
        """解析执行协议状态；仅表示应用层边界，不等于 OS 沙箱。"""

        QUEUED = 'queued', '待执行'
        RUNNING = 'running', '执行中'
        COMPLETED = 'completed', '已完成'
        FAILED = 'failed', '执行失败'
        TIMED_OUT = 'timed_out', '超时回收'
        CANCELLED = 'cancelled', '已取消'

    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT)
    source_actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                     on_delete=models.PROTECT, related_name='source_parse_tasks')
    source_identity_revision = models.PositiveBigIntegerField(null=True, blank=True)
    # An explicit review retry may remap a completed official result without
    # resubmitting its immutable source or rewriting the previous artifact.
    reused_mineru_job = models.ForeignKey('MineruJob', null=True, blank=True,
        on_delete=models.PROTECT, related_name='result_replays')
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.QUEUED)
    parser = models.CharField(max_length=32, default='routing')
    attempt = models.PositiveIntegerField(default=0)
    generation = models.PositiveIntegerField(default=1)
    # Resolved at enqueue time and never rebuilt from mutable KB defaults.
    config_snapshot = models.JSONField(default=dict)
    config_version = models.CharField(max_length=64, default='ingestion-process-config/v1')
    config_revision = models.PositiveBigIntegerField(default=1)
    config_digest = models.CharField(max_length=64, blank=True, default='')
    requested_overrides = models.JSONField(default=dict)
    error_code = models.CharField(max_length=64, blank=True)
    sandbox_status = models.CharField(
        max_length=16, choices=SandboxStatus.choices,
        default=SandboxStatus.QUEUED)
    resource_limits = models.JSONField(default=dict)
    sandbox_record = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['version', 'parser', 'generation'], name='parse_task_version_parser_generation_unique'),
            models.CheckConstraint(
                condition=models.Q(status__in=[
                    'queued', 'processing', 'review', 'done', 'failed', 'cancelled']),
                name='parse_task_status_known'),
        ]


class ParseSecurityCheck(models.Model):
    """绑定不可变原文的安全扫描结果，与解析质量决定分开保存。"""

    class Status(models.TextChoices):
        PASSED = 'passed', '扫描通过'
        REJECTED = 'rejected', '扫描拒绝'
        UNAVAILABLE = 'unavailable', '扫描不可用'
        REVIEW = 'review', '待安全复核'

    version = models.OneToOneField(
        DocumentVersion, on_delete=models.PROTECT,
        related_name='security_check')
    source_sha256 = models.CharField(max_length=64)
    status = models.CharField(max_length=16, choices=Status.choices)
    scanner = models.CharField(max_length=128, blank=True, default='')
    signature_version = models.CharField(max_length=128, blank=True, default='')
    findings = models.JSONField(default=dict)
    checked_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=models.Q(status__in=['passed', 'rejected', 'unavailable', 'review']),
            name='parse_security_check_status_known')]


class ParseArtifact(models.Model):
    """解析产物与原文校验和绑定，发布前必须通过质量门禁。"""

    class QualityStatus(models.TextChoices):
        READY = 'ready', '自动检查通过'
        REVIEW = 'review', '待人工检查'
        APPROVED = 'approved', '人工通过'
        REJECTED = 'rejected', '人工驳回'

    task = models.OneToOneField(ParseTask, on_delete=models.PROTECT)
    source_sha256 = models.CharField(max_length=64)
    parser_version = models.CharField(max_length=64)
    render_version = models.CharField(max_length=64, blank=True)
    quality_status = models.CharField(
        max_length=16, choices=QualityStatus.choices,
        default=QualityStatus.REVIEW)
    quality_flags = models.JSONField(default=list)
    processing_record = models.JSONField(default=dict)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name='reviewed_parse_artifacts')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_notes = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.CheckConstraint(
            condition=models.Q(quality_status__in=[
                'ready', 'review', 'approved', 'rejected']),
            name='parse_artifact_quality_status_known')]


class ContentChunk(models.Model):
    @property
    def evidence_reference(self):
        return f'evidence:{self.pk}'

    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT)
    chunk_id = models.CharField(max_length=160)
    text = models.TextField()
    locator = models.JSONField()
    content_kind = models.CharField(max_length=32, default='paragraph')
    source_spans = models.JSONField(default=list)
    section_path = models.JSONField(default=list)
    table_data = models.JSONField(default=dict)
    # Structural context is a source-backed projection input and must survive
    # persistence/rebuild independently from the original evidence text.
    context_header = models.TextField(blank=True, default='')
    parse_artifact = models.ForeignKey(
        ParseArtifact, null=True, blank=True, on_delete=models.PROTECT,
        related_name='chunks')
    parent_id = models.CharField(max_length=160, null=True, blank=True)
    parser_version = models.CharField(max_length=64, default='unknown')
    ordinal = models.PositiveIntegerField(default=0)
    is_current = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['parse_artifact', 'chunk_id'],
                                    name='content_chunk_artifact_unique'),
            models.UniqueConstraint(fields=['version', 'chunk_id', 'parser_version'],
                                    condition=models.Q(parse_artifact__isnull=True),
                                    name='content_chunk_legacy_unique'),
        ]


class MineruJob(models.Model):
    """One durable cloud submission and conservative page reservation per parse."""

    class Status(models.TextChoices):
        RESERVED = 'reserved', '已预留'
        SUBMITTED = 'submitted', '已登记云批次'
        SUCCEEDED = 'succeeded', '已取得有效产物'
        FAILED = 'failed', '失败或待核对'

    task = models.OneToOneField(ParseTask, on_delete=models.PROTECT, related_name='mineru_job')
    data_id = models.UUIDField(unique=True)
    batch_id = models.CharField(max_length=200, blank=True, default='')
    # Ordered source-bound submission parts; empty preserves legacy single jobs.
    parts = models.JSONField(default=list, db_default=[], blank=True)
    policy = models.ForeignKey('reviews.EgressPolicy', on_delete=models.PROTECT)
    policy_version = models.PositiveBigIntegerField()
    knowledge_base = models.ForeignKey('knowledge_bases.KnowledgeBase', on_delete=models.PROTECT)
    knowledge_base_policy_version = models.PositiveBigIntegerField()
    source_actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                     related_name='mineru_jobs')
    source_identity_revision = models.PositiveBigIntegerField(null=True, blank=True)
    source_sha256 = models.CharField(max_length=64)
    config_digest = models.CharField(max_length=64)
    initial_attempt = models.PositiveIntegerField()
    attempt = models.PositiveIntegerField()
    reserved_pages = models.PositiveIntegerField()
    reserved_on = models.DateField(db_index=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RESERVED)
    error_code = models.CharField(max_length=64, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(
                reserved_pages__gte=1, policy_version__gte=1,
                knowledge_base_policy_version__gte=1, initial_attempt__gte=1,
                attempt__gte=models.F('initial_attempt')), name='mineru_job_positive_bounds'),
            models.CheckConstraint(condition=models.Q(status__in=[
                'reserved', 'submitted', 'succeeded', 'failed']), name='mineru_job_status_known'),
            models.CheckConstraint(condition=(
                ~models.Q(status__in=['submitted', 'succeeded']) | ~models.Q(batch_id='')),
                name='mineru_job_batch_required'),
        ]
