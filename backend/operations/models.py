"""Persistent recovery execution identities; cursor coverage never opens traffic."""
import uuid

from django.conf import settings
from django.db import models


class ResourcePressure(models.Model):
    host_id = models.CharField(max_length=128, primary_key=True)
    generation = models.CharField(max_length=128)
    sequence = models.PositiveBigIntegerField()
    revision = models.PositiveBigIntegerField(default=1)
    observed_at = models.DateTimeField()
    received_at = models.DateTimeField()
    configuration_sha256 = models.CharField(max_length=64)
    sample = models.JSONField(default=dict)
    sample_ok = models.BooleanField(default=False)
    hold_level = models.PositiveSmallIntegerField(default=80)
    low_since = models.DateTimeField(null=True, blank=True)

    class Meta:
        permissions = [('manage_resource_pressure', 'Can report and resume resource pressure holds')]
        constraints = [
            models.CheckConstraint(condition=models.Q(hold_level__in=[0, 80, 90, 95]),
                                   name='resource_pressure_known_hold'),
            models.CheckConstraint(condition=models.Q(sequence__gte=1, revision__gte=1),
                                   name='resource_pressure_positive_versions'),
        ]


class ResourcePressureEvent(models.Model):
    pressure = models.ForeignKey(ResourcePressure, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    service_account = models.ForeignKey('identity.ServiceAccount', null=True, blank=True,
                                       on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField()
    action = models.CharField(max_length=16, choices=[('sample', '采样'), ('resume', '恢复')])
    details = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['pressure', 'revision'],
                                    name='resource_pressure_event_revision_unique'),
            models.CheckConstraint(condition=(
                models.Q(actor__isnull=False, service_account__isnull=True)
                | models.Q(actor__isnull=True, service_account__isnull=False, action='sample')),
                name='resource_pressure_event_source'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Resource pressure events are append-only')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Resource pressure events are append-only')


class RecoveryExecution(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    knowledge_base = models.ForeignKey('knowledge_bases.KnowledgeBase', on_delete=models.PROTECT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    manifest = models.JSONField()
    manifest_sha256 = models.CharField(max_length=64)
    scope_sha256 = models.CharField(max_length=64)
    plan_sha256 = models.CharField(max_length=64)
    access_start = models.PositiveBigIntegerField()
    access_cursor = models.PositiveBigIntegerField()
    access_target = models.PositiveBigIntegerField()
    event_start = models.PositiveBigIntegerField()
    event_cursor = models.PositiveBigIntegerField()
    event_target = models.PositiveBigIntegerField()
    state = models.CharField(max_length=24, default='replaying', choices=[
        ('replaying', '限制重放中'), ('cursors_covered', '两类游标已覆盖'), ('abandoned', '已放弃，保持隔离')])
    reason = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)
    abandoned_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['knowledge_base'], condition=~models.Q(state='abandoned'),
                                    name='one_active_recovery_execution'),
            models.CheckConstraint(condition=models.Q(state__in=['replaying', 'cursors_covered', 'abandoned']),
                                   name='recovery_execution_known_state'),
            models.CheckConstraint(condition=models.Q(access_start__lte=models.F('access_cursor'),
                access_cursor__lte=models.F('access_target'), event_start__lte=models.F('event_cursor'),
                event_cursor__lte=models.F('event_target')), name='recovery_execution_cursor_bounds'),
            models.CheckConstraint(condition=~models.Q(state='cursors_covered') | models.Q(
                access_cursor=models.F('access_target'), event_cursor=models.F('event_target')),
                name='recovery_execution_covered_bounds'),
            models.CheckConstraint(condition=models.Q(state='abandoned', abandoned_at__isnull=False)
                | (~models.Q(state='abandoned') & models.Q(abandoned_at__isnull=True)),
                name='recovery_execution_abandoned_time'),
        ]


class RecoveryObjectCheck(models.Model):
    execution = models.ForeignKey(RecoveryExecution, on_delete=models.PROTECT)
    version = models.ForeignKey('documents.DocumentVersion', on_delete=models.PROTECT)
    checked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    source_identity = models.CharField(max_length=64)
    expected_sha256 = models.CharField(max_length=64)
    expected_size = models.PositiveBigIntegerField()
    source_status = models.CharField(max_length=16)
    outcome = models.CharField(max_length=16, choices=[
        ('verified', '字节一致'), ('blocked', '核验受阻'), ('withdrawn', '已撤下，未验字节')])
    code = models.CharField(max_length=64)
    observed_sha256 = models.CharField(max_length=64, blank=True)
    observed_size = models.PositiveBigIntegerField(null=True)
    checked_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(outcome__in=['verified', 'blocked', 'withdrawn']),
                                   name='recovery_object_check_known_outcome'),
            models.CheckConstraint(condition=~models.Q(outcome='verified') | models.Q(
                code='', observed_sha256=models.F('expected_sha256'), observed_size=models.F('expected_size'),
                observed_size__isnull=False), name='recovery_object_verified_bytes'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Recovery object checks are append-only')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Recovery object checks are append-only')


class QuotaBucket(models.Model):
    """A durable, lockable budget for one scope and accounting window."""

    class Scope(models.TextChoices):
        SYSTEM = 'system', '系统'
        PROJECT = 'project', '项目'
        KNOWLEDGE_BASE = 'knowledge_base', '知识库'
        USER = 'user', '用户'

    class Metric(models.TextChoices):
        ORIGINAL_BYTES = 'original_bytes', '原文字节'
        OCR_PAGES = 'ocr_pages', 'OCR页数'
        QA_CONCURRENCY = 'qa_concurrency', '问答并发'
        MODEL_TOKENS = 'model_tokens', '模型token'
        EXTERNAL_COST = 'external_cost', '外部费用'

    scope_kind = models.CharField(max_length=24, choices=Scope.choices)
    scope_key = models.CharField(max_length=128)
    metric = models.CharField(max_length=32, choices=Metric.choices)
    # A stable string keeps lifetime and date-window uniqueness portable to
    # SQLite while still allowing PostgreSQL row locking in production.
    window_key = models.CharField(max_length=32)
    limit = models.PositiveBigIntegerField()
    reserved = models.PositiveBigIntegerField(default=0)
    consumed = models.PositiveBigIntegerField(default=0)
    enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['scope_kind', 'scope_key', 'metric', 'window_key'],
                                    name='unique_quota_bucket_window'),
            models.CheckConstraint(condition=models.Q(limit__gte=0), name='quota_bucket_nonnegative_limit'),
            models.CheckConstraint(condition=models.Q(reserved__gte=0), name='quota_bucket_nonnegative_reserved'),
            models.CheckConstraint(condition=models.Q(consumed__gte=0), name='quota_bucket_nonnegative_consumed'),
            models.CheckConstraint(condition=models.Q(reserved__lte=models.F('limit')),
                                   name='quota_bucket_reserved_within_limit'),
            models.CheckConstraint(condition=models.Q(consumed__lte=models.F('limit')),
                                   name='quota_bucket_consumed_within_limit'),
            models.CheckConstraint(condition=models.Q(
                reserved__lte=models.F('limit') - models.F('consumed')),
                name='quota_bucket_total_within_limit'),
        ]


class QuotaReservation(models.Model):
    """Idempotent reservation spanning one or more quota buckets."""

    class State(models.TextChoices):
        RESERVED = 'reserved', '已预留'
        SETTLED = 'settled', '已结算'
        RELEASED = 'released', '已释放'

    idempotency_key = models.CharField(max_length=200, unique=True)
    metric = models.CharField(max_length=32, choices=QuotaBucket.Metric.choices)
    amount = models.PositiveBigIntegerField()
    actual_amount = models.PositiveBigIntegerField(default=0)
    bucket_ids = models.JSONField()
    state = models.CharField(max_length=16, choices=State.choices, default=State.RESERVED)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    settled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(amount__gt=0), name='quota_reservation_positive_amount'),
            models.CheckConstraint(condition=models.Q(actual_amount__lte=models.F('amount')),
                                   name='quota_reservation_actual_within_amount'),
            models.CheckConstraint(condition=models.Q(state__in=['reserved', 'settled', 'released']),
                                   name='quota_reservation_known_state'),
        ]


class BackupConfiguration(models.Model):
    """One optional backup plan; enabled never implies a completed recovery."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    revision = models.PositiveBigIntegerField(default=1)
    enabled = models.BooleanField(default=False)
    profile_id = models.CharField(max_length=64, blank=True)
    target_root = models.CharField(max_length=1024, blank=True)
    probe = models.JSONField(default=dict)
    probe_configuration_revision = models.PositiveBigIntegerField(null=True, blank=True)
    schedule_anchor = models.DateTimeField(null=True, blank=True)
    next_due_at = models.DateTimeField(null=True, blank=True)
    current_attempt_id = models.UUIDField(null=True, blank=True)
    last_local_at = models.DateTimeField(null=True, blank=True)
    last_remote_at = models.DateTimeField(null=True, blank=True)
    last_remote_recovery_point_at = models.DateTimeField(null=True, blank=True)
    last_failure_code = models.CharField(max_length=64, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(id=1, revision__gte=1),
                                   name='backup_configuration_singleton'),
            models.CheckConstraint(condition=models.Q(enabled=False) | models.Q(
                schedule_anchor__isnull=False, next_due_at__isnull=False),
                name='backup_enabled_has_schedule'),
        ]


class BackupAttempt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    configuration = models.ForeignKey(BackupConfiguration, on_delete=models.PROTECT)
    configuration_revision = models.PositiveBigIntegerField()
    configuration_sha256 = models.CharField(max_length=64)
    target_sha256 = models.CharField(max_length=64, blank=True)
    source_id = models.CharField(max_length=128)
    due_at = models.DateTimeField()
    status = models.CharField(max_length=24, default='queued', choices=[
        ('queued', '待执行'), ('running', '执行中'), ('stopping', '收束中'),
        ('cancelled', '已取消'), ('failed', '失败'),
        ('local_verified', '本地已校验'), ('remote_committed', '异地已提交')])
    claim_token = models.UUIDField(null=True, blank=True)
    cancel_requested = models.BooleanField(default=False)
    backup_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    checkpoint = models.CharField(max_length=32, blank=True)
    manifest_sha256 = models.CharField(max_length=64, blank=True)
    error_code = models.CharField(max_length=64, blank=True)
    retry_at = models.DateTimeField(null=True, blank=True)
    failure_count = models.PositiveIntegerField(default=0)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(configuration_revision__gte=1),
                                   name='backup_attempt_positive_revision'),
            models.CheckConstraint(condition=models.Q(status__in=[
                'queued', 'running', 'stopping', 'cancelled', 'failed',
                'local_verified', 'remote_committed']), name='backup_attempt_known_status'),
            models.UniqueConstraint(fields=['configuration'], condition=models.Q(
                status__in=['queued', 'running', 'stopping', 'local_verified']), name='backup_one_active_attempt'),
        ]


class BackupControlEvent(models.Model):
    configuration = models.ForeignKey(BackupConfiguration, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField()
    action = models.CharField(max_length=24)
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Backup events are append-only')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Backup events are append-only')
