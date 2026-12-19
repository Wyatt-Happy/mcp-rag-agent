import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone
from knowledge_bases.models import KnowledgeBase, Project


class Document(models.Model):
    knowledge_base = models.ForeignKey(KnowledgeBase, on_delete=models.PROTECT)
    name = models.CharField(max_length=255)
    standard_number = models.CharField(max_length=128, blank=True, default='')
    equipment_tag = models.CharField(max_length=128, blank=True, default='')
    discipline = models.CharField(max_length=128, blank=True, default='')
    content_category = models.CharField(max_length=64, blank=True, default='')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    # The uploader decides by sharing; uploads need no review.
    sharing_allowed = models.BooleanField(default=True)
    globally_blocked = models.BooleanField(default=False)
    workspace_deleted_at = models.DateTimeField(null=True, blank=True)
    workspace_revision = models.PositiveBigIntegerField(default=1)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(workspace_revision__gte=1),
                                              name='document_workspace_revision')]


class DocumentVersion(models.Model):
    class Status(models.TextChoices):
        RECEIVED = 'received', '已接收'
        PROCESSING = 'processing', '处理中'
        REVIEW = 'review', '待审核'
        SEARCHABLE = 'searchable', '可检索'
        FAILED = 'failed', '失败'
        WITHDRAWN = 'withdrawn', '已撤下'

    document = models.ForeignKey(Document, on_delete=models.PROTECT)
    version = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    size = models.PositiveBigIntegerField()
    object_key = models.CharField(max_length=500)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RECEIVED)
    standard_number = models.CharField(max_length=128, blank=True, default='')
    equipment_tag = models.CharField(max_length=128, blank=True, default='')
    discipline = models.CharField(max_length=128, blank=True, default='')
    content_category = models.CharField(max_length=64, blank=True, default='')
    effective_from = models.DateTimeField(null=True, blank=True)
    effective_to = models.DateTimeField(null=True, blank=True)
    metadata = models.JSONField(default=dict)
    # Retention is independent from publication/authorization state.  A legal
    # hold only prevents physical deletion; it never grants read access.
    retention_until = models.DateTimeField(null=True, blank=True)
    legal_hold = models.BooleanField(default=False)
    legal_hold_reason = models.CharField(max_length=500, blank=True, default='')
    legal_hold_set_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
        related_name='document_versions_legal_held',
    )
    legal_hold_set_at = models.DateTimeField(null=True, blank=True)
    governance_revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    # Only a trusted new-version reception binds this pointer. Legacy records
    # remain unknown; created_by and duplicate content are not upload evidence.
    source_upload = models.OneToOneField(
        'UploadSession', null=True, blank=True, on_delete=models.PROTECT,
        related_name='original_version')
    source_clearance = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['document', 'version'], name='document_version_unique'),
            models.UniqueConstraint(fields=['document', 'sha256'], name='document_hash_unique'),
            models.CheckConstraint(condition=models.Q(source_clearance__lte=3),
                                   name='document_source_clearance_range'),
            models.CheckConstraint(
                condition=models.Q(effective_to__isnull=True)
                | models.Q(effective_from__isnull=True)
                | models.Q(effective_to__gte=models.F('effective_from')),
                name='document_version_effective_range',
            ),
            models.CheckConstraint(
                condition=models.Q(governance_revision__gte=1),
                name='document_version_governance_revision_positive',
            ),
            models.CheckConstraint(
                condition=(
                    (models.Q(legal_hold=False) & models.Q(legal_hold_reason='')
                     & models.Q(legal_hold_set_by__isnull=True)
                     & models.Q(legal_hold_set_at__isnull=True))
                    | (models.Q(legal_hold=True)
                       & ~models.Q(legal_hold_reason='')
                       & models.Q(legal_hold_set_by__isnull=False)
                       & models.Q(legal_hold_set_at__isnull=False))
                ),
                name='document_version_legal_hold_fields_consistent',
            ),
        ]


class DocumentDeletion(models.Model):
    """Durable withdrawal/core-purge truth; never claims all backups are erased."""
    version = models.OneToOneField(DocumentVersion, on_delete=models.PROTECT, related_name='deletion_request')
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    identity_revision = models.PositiveBigIntegerField()
    mfa_revision = models.PositiveBigIntegerField(null=True, blank=True)
    requested_revision = models.PositiveBigIntegerField()
    policy_version = models.PositiveBigIntegerField()
    source_key = models.CharField(max_length=500)
    source_sha256 = models.CharField(max_length=64)
    source_size = models.PositiveBigIntegerField()
    reason = models.CharField(max_length=500)
    status = models.CharField(max_length=16, default='pending', choices=[
        ('pending', '待清理'), ('blocked', '清理受阻'), ('core_purged', '原文与解析索引已清理')])
    blocked_reason = models.CharField(max_length=64, blank=True, default='')
    remaining_asset_groups = models.JSONField(default=list)
    requested_at = models.DateTimeField(default=timezone.now)
    core_purged_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'blocked', 'core_purged']), name='document_deletion_status_known'),
            models.CheckConstraint(condition=models.Q(identity_revision__gte=1, requested_revision__gte=1, policy_version__gte=1), name='document_deletion_revisions_positive'),
            models.CheckConstraint(condition=~models.Q(reason=''), name='document_deletion_reason_required'),
            models.CheckConstraint(condition=models.Q(mfa_revision__isnull=True) | models.Q(mfa_revision__gte=1),
                                   name='document_deletion_mfa_positive'),
        ]


class DocumentDeletionApproval(models.Model):
    """Immutable approval generations; migration snapshots never grant authority."""
    deletion = models.ForeignKey(DocumentDeletion, on_delete=models.PROTECT, related_name='approvals')
    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    requested_revision = models.PositiveBigIntegerField()
    identity_revision = models.PositiveBigIntegerField()
    mfa_revision = models.PositiveBigIntegerField(null=True, blank=True)
    policy_version = models.PositiveBigIntegerField()
    source_key = models.CharField(max_length=500)
    source_sha256 = models.CharField(max_length=64)
    source_size = models.PositiveBigIntegerField()
    requested_at = models.DateTimeField()
    registered_at = models.DateTimeField(default=timezone.now)
    origin = models.CharField(max_length=24, choices=[
        ('authenticated', 'authenticated'), ('migration_snapshot', 'migration_snapshot')])
    previous_revision = models.PositiveBigIntegerField(null=True, blank=True)
    reason_encoding = models.CharField(max_length=32, default='mra-deletion-reason-v1')
    reason_sha256 = models.CharField(max_length=64)
    continue_retirement = models.ForeignKey('StandardProofRetirement', null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['deletion', 'requested_revision'], name='deletion_approval_generation_unique'),
            models.CheckConstraint(condition=models.Q(requested_revision__gte=1, identity_revision__gte=1, policy_version__gte=1),
                                   name='deletion_approval_revisions_positive'),
            models.CheckConstraint(condition=models.Q(mfa_revision__isnull=True) | models.Q(mfa_revision__gte=1),
                                   name='deletion_approval_mfa_positive'),
            models.CheckConstraint(condition=models.Q(previous_revision__isnull=True)
                | models.Q(previous_revision__gte=1, previous_revision__lt=models.F('requested_revision')),
                name='deletion_approval_previous_earlier'),
            models.CheckConstraint(condition=models.Q(reason_encoding='mra-deletion-reason-v1', reason_sha256__regex=r'^[0-9a-f]{64}$'),
                                   name='deletion_approval_reason_encoding_known'),
            models.CheckConstraint(condition=models.Q(origin='authenticated', mfa_revision__isnull=False)
                | models.Q(origin='migration_snapshot', mfa_revision__isnull=True,
                           previous_revision__isnull=True, continue_retirement__isnull=True),
                name='deletion_approval_origin_known'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Deletion approval history is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Deletion approval history is immutable')


class DocumentDeletionWorkerTask(models.Model):
    """Immutable machine task snapshot; it does not grant human approval."""

    class Status(models.TextChoices):
        PENDING = 'pending', '待执行'
        PREPARED = 'prepared', '已准备'
        COMPLETED = 'completed', '已完成'
        STALE_COMPLETED = 'stale_completed', '旧代通知已确认'
        BLOCKED = 'blocked', '受阻'

    id = models.UUIDField(default=uuid.uuid4, primary_key=True, editable=False)
    deletion = models.ForeignKey(DocumentDeletion, on_delete=models.PROTECT)
    approval = models.ForeignKey(DocumentDeletionApproval, on_delete=models.PROTECT)
    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT)
    event = models.ForeignKey('DocumentEvent', on_delete=models.PROTECT)
    service_account = models.ForeignKey('identity.ServiceAccount', on_delete=models.PROTECT)
    worker_id = models.CharField(max_length=128)
    claim_token = models.CharField(max_length=32)
    request_revision = models.PositiveBigIntegerField()
    machine_revision = models.PositiveBigIntegerField()
    credential_revision = models.PositiveBigIntegerField()
    deployment_id = models.CharField(max_length=64)
    scope = models.CharField(max_length=180)
    action = models.CharField(max_length=32, default='delete_core')
    snapshot = models.JSONField(default=dict)
    snapshot_sha256 = models.CharField(max_length=64)
    request_sha256 = models.CharField(max_length=64, blank=True, default='')
    expires_at = models.DateTimeField()
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(default=timezone.now)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['event', 'claim_token'], name='deletion_worker_event_claim_unique'),
            models.CheckConstraint(condition=models.Q(request_revision__gte=1), name='deletion_worker_request_revision_positive'),
            models.CheckConstraint(condition=models.Q(machine_revision__gte=1, credential_revision__gte=1), name='deletion_worker_machine_revisions_positive'),
            models.CheckConstraint(condition=models.Q(action='delete_core'), name='deletion_worker_action_delete_core'),
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'prepared', 'completed', 'stale_completed', 'blocked']), name='deletion_worker_status_known'),
        ]


class DocumentDeletionObjectIntent(models.Model):
    """Committed object inventory prepared before any storage I/O."""

    class State(models.TextChoices):
        PREPARED = 'prepared', '已准备'
        STORAGE_COMPLETE = 'storage_complete', '存储已完成'

    task = models.OneToOneField(DocumentDeletionWorkerTask, on_delete=models.PROTECT, related_name='intent')
    deletion = models.ForeignKey(DocumentDeletion, on_delete=models.PROTECT)
    approval = models.ForeignKey(DocumentDeletionApproval, on_delete=models.PROTECT)
    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT)
    inventory = models.JSONField()
    state = models.CharField(max_length=24, choices=State.choices, default=State.PREPARED)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(state__in=['prepared', 'storage_complete']), name='deletion_intent_state_known')]


class DocumentDeletionObjectReceipt(models.Model):
    """Immutable durable receipt bound to one intent and exact object bytes."""

    intent = models.ForeignKey(DocumentDeletionObjectIntent, on_delete=models.PROTECT, related_name='receipts')
    receipt_key = models.CharField(max_length=128, unique=True)
    object_key = models.CharField(max_length=500)
    sha256 = models.CharField(max_length=64)
    size = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['intent', 'object_key'], name='deletion_receipt_intent_object_unique'),
            models.CheckConstraint(condition=models.Q(size__gt=0), name='deletion_receipt_size_positive'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Deletion storage receipt is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Deletion storage receipt is immutable')


class UploadSession(models.Model):
    class IntakeMode(models.TextChoices):
        SCOPED = 'scoped', '已指定知识库'
        AUTOMATIC = 'automatic', '自动归属'

    class RoutingStatus(models.TextChoices):
        PENDING = 'pending', '待归属'
        CLASSIFYING = 'classifying', '归属判断中'
        NEEDS_ADMIN_REVIEW = 'needs_admin_review', '待管理员确认'
        ASSIGNED = 'assigned', '已归属'
        FAILED = 'failed', '已失败'
        CANCELLED = 'cancelled', '已取消'

    class Status(models.TextChoices):
        UPLOADING = 'uploading', '上传中'
        RECEIVED = 'received', '已接收'
        FINISHED = 'finished', '已完成'
        CANCELLED = 'cancelled', '已取消'
        REJECTED = 'rejected', '已拒绝'

    class SecurityStatus(models.TextChoices):
        """历史扫描回执和无需扫描的当前接收状态。"""

        PENDING = 'pending', '待扫描'
        PASSED = 'passed', '扫描通过'
        REJECTED = 'rejected', '扫描拒绝'
        UNAVAILABLE = 'unavailable', '扫描不可用'
        NOT_PERFORMED = 'not_performed', '未执行扫描'

    upload_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    knowledge_base = models.ForeignKey(KnowledgeBase, null=True, blank=True, on_delete=models.PROTECT)
    intake_mode = models.CharField(max_length=16, choices=IntakeMode.choices, default=IntakeMode.SCOPED)
    routing_status = models.CharField(max_length=24, choices=RoutingStatus.choices, blank=True, default='')
    routing_revision = models.PositiveBigIntegerField(default=1)
    received_at = models.DateTimeField(null=True, blank=True)
    document = models.ForeignKey(Document, null=True, blank=True, on_delete=models.PROTECT)
    name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=128, blank=True)
    client_token = models.CharField(max_length=128, null=True, blank=True)
    total_size = models.PositiveBigIntegerField()
    received_size = models.PositiveBigIntegerField(default=0)
    staging_key = models.CharField(max_length=500)
    sha256 = models.CharField(max_length=64, blank=True)
    source_fingerprint = models.CharField(max_length=80, blank=True, default='')
    # Validated once at session creation; copied into the immutable parse event.
    process_overrides = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.UPLOADING)
    error_code = models.CharField(max_length=64, blank=True)
    staging_cleanup_pending = models.BooleanField(default=False)
    model_dependencies = models.JSONField(default=dict, blank=True)
    model_interrupted_at = models.DateTimeField(null=True, blank=True)
    # Owner progress display only; source custody and processing state remain unchanged.
    progress_hidden_at = models.DateTimeField(null=True, blank=True)
    cleanup_error = models.CharField(max_length=64, blank=True)
    security_status = models.CharField(
        max_length=16, choices=SecurityStatus.choices,
        default=SecurityStatus.PENDING)
    security_scanner = models.CharField(max_length=128, blank=True, default='')
    security_signature = models.CharField(max_length=128, blank=True, default='')
    security_error = models.CharField(max_length=128, blank=True, default='')
    security_checked_at = models.DateTimeField(null=True, blank=True)
    security_findings = models.JSONField(default=dict)
    completed_version = models.ForeignKey(DocumentVersion, null=True, blank=True,
                                          on_delete=models.PROTECT,
                                          related_name='completed_uploads')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'knowledge_base', 'client_token'],
                condition=models.Q(client_token__isnull=False, intake_mode='scoped'),
                name='upload_client_token_unique',
            ),
            models.UniqueConstraint(fields=['user', 'client_token'],
                condition=models.Q(client_token__isnull=False, intake_mode='automatic'),
                name='upload_automatic_token_unique'),
            models.CheckConstraint(condition=models.Q(routing_revision__gte=1),
                name='upload_routing_revision_positive'),
            models.CheckConstraint(condition=(
                models.Q(intake_mode='scoped', knowledge_base__isnull=False, routing_status='')
                | (models.Q(intake_mode='automatic', process_overrides={}) & (
                    models.Q(routing_status='assigned', status='finished',
                             knowledge_base__isnull=False, completed_version__isnull=False)
                    | models.Q(routing_status__in=['pending', 'classifying', 'needs_admin_review',
                                                  'failed', 'cancelled'],
                               knowledge_base__isnull=True, document__isnull=True,
                               completed_version__isnull=True,
                               status__in=['uploading', 'received', 'cancelled', 'rejected'])))),
                name='upload_intake_scope_consistent'),
            models.CheckConstraint(condition=(models.Q(intake_mode='scoped')
                | ~models.Q(status='received')
                | models.Q(received_size=models.F('total_size'), received_at__isnull=False,
                           security_status__in=['passed', 'not_performed'])),
                name='upload_received_safely'),
            models.CheckConstraint(condition=(models.Q(intake_mode='scoped')
                | (models.Q(status='cancelled', routing_status='cancelled')
                   | models.Q(status='rejected', routing_status='failed')
                   | (~models.Q(status__in=['cancelled', 'rejected'])
                      & ~models.Q(routing_status__in=['cancelled', 'failed'])))),
                name='upload_routing_terminal_consistent'),
            models.CheckConstraint(
                condition=models.Q(received_size__lte=models.F('total_size')),
                name='upload_received_within_total',
            ),
        ]


class UploadGroupShare(models.Model):
    """One confirmed group-sharing intention, owned by its original upload."""
    MAX_ATTEMPTS = 5

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        SHARED = 'shared', 'Shared'
        REJECTED = 'rejected', 'Rejected'
        CANCELLED = 'cancelled', 'Cancelled'

    class Reason(models.TextChoices):
        NONE = '', 'No error'
        WAITING_UPLOAD = 'waiting_upload', 'Waiting for original version'
        WAITING_PUBLICATION = 'waiting_publication', 'Waiting for publication'
        DEPENDENCY_UNAVAILABLE = 'dependency_unavailable', 'Temporary dependency failure'
        RETRY_EXHAUSTED = 'retry_exhausted', 'Dependency retries exhausted'
        ELIGIBILITY_CHANGED = 'eligibility_changed', 'Sharing permission changed'
        SOURCE_CHANGED = 'source_changed', 'Original upload binding changed'
        UPLOAD_FAILED = 'upload_failed', 'Upload did not complete'
        ORIGINAL_DELETED = 'original_deleted', 'Original file deleted'
        USER_CANCELLED = 'user_cancelled', 'Sharing cancelled by uploader'
        UPLOAD_CANCELLED = 'upload_cancelled', 'Upload cancelled'

    upload_session = models.OneToOneField(UploadSession, on_delete=models.PROTECT,
                                         related_name='group_share')
    group = models.ForeignKey('documents.WorkspaceGroup', on_delete=models.PROTECT)
    system_confirmed = models.BooleanField(default=False)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    reason_code = models.CharField(max_length=32, choices=Reason.choices, blank=True,
                                   default=Reason.WAITING_UPLOAD)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(status__in=[
                'pending', 'shared', 'rejected', 'cancelled']), name='upload_group_share_status'),
            models.CheckConstraint(condition=models.Q(reason_code__in=[
                '', 'waiting_upload', 'waiting_publication', 'dependency_unavailable',
                'retry_exhausted', 'eligibility_changed', 'source_changed', 'upload_failed',
                'original_deleted', 'user_cancelled', 'upload_cancelled']),
                name='upload_group_share_reason'),
            models.CheckConstraint(condition=models.Q(attempts__lte=5),
                                   name='upload_group_share_attempt_bound'),
            models.CheckConstraint(condition=models.Q(status='pending')
                | models.Q(next_attempt_at__isnull=True), name='upload_group_share_terminal'),
        ]


class UploadClassification(models.Model):
    """One bounded classification job; UploadSession owns routing state."""
    upload_session = models.OneToOneField(UploadSession, on_delete=models.PROTECT,
                                         related_name='classification')
    owner_identity_revision = models.PositiveBigIntegerField()
    owner_managed_revision = models.PositiveBigIntegerField(null=True, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    source_revision = models.PositiveBigIntegerField(null=True, blank=True)
    claim_token = models.CharField(max_length=32, blank=True, default='')
    locked_until = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    machine_binding = models.JSONField(default=dict, blank=True)
    result = models.JSONField(default=dict, blank=True)
    attempt_history = models.JSONField(default=list, blank=True)
    last_error = models.CharField(max_length=64, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(attempts__lte=2),
                                   name='upload_classification_attempt_bound'),
            models.CheckConstraint(condition=models.Q(owner_identity_revision__gte=1),
                                   name='upload_classification_owner_revision'),
            models.CheckConstraint(condition=models.Q(owner_managed_revision__isnull=True)
                | models.Q(owner_managed_revision__gte=1), name='upload_classification_managed_revision'),
            models.CheckConstraint(condition=models.Q(source_revision__isnull=True)
                | models.Q(source_revision__gte=1), name='upload_classification_source_revision'),
            models.CheckConstraint(condition=(
                models.Q(claim_token='', locked_until__isnull=True, source_revision__isnull=True)
                | models.Q(claim_token__regex=r'^[0-9a-f]{32}$', locked_until__isnull=False,
                           source_revision__isnull=False, attempts__gte=1)),
                name='upload_classification_claim_fields'),
        ]


class DocumentEvent(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', '待投递'
        PROCESSING = 'processing', '投递中'
        FAILED = 'failed', '待重试'
        COMPLETED = 'completed', '已确认'

    event_key = models.CharField(max_length=160, unique=True)
    event_type = models.CharField(max_length=64)
    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT)
    payload = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    worker_id = models.CharField(max_length=128, blank=True)
    # A worker name is reusable after a restart; this per-claim nonce keeps a
    # late acknowledgement from an older lease from completing the new one.
    claim_token = models.CharField(max_length=32, blank=True, default='')
    locked_until = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)


class StandardGovernanceRevision(models.Model):
    """Frozen standard proposal and source binding; lifecycle is service-owned."""
    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                    related_name='standard_governance_proposals')
    source_sha256 = models.CharField(max_length=64)
    source_snapshot = models.JSONField()
    source_metadata_sha256 = models.CharField(max_length=64)
    proposed_standard = models.JSONField()
    proposed_standard_sha256 = models.CharField(max_length=64)
    expected_source_revision = models.PositiveBigIntegerField()
    reason = models.CharField(max_length=500)
    status = models.CharField(max_length=16, default='pending', choices=[
        ('pending', '待审核'), ('approved', '已批准'), ('rejected', '已驳回'), ('revoked', '已撤销')])
    record_revision = models.PositiveBigIntegerField(default=1)
    approved_snapshot = models.JSONField(null=True, blank=True)
    approved_metadata_sha256 = models.CharField(max_length=64, blank=True, default='')
    applied_revision = models.PositiveBigIntegerField(null=True, blank=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                  related_name='standard_governance_decisions')
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_reason = models.CharField(max_length=500, blank=True, default='')
    revoked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                  related_name='standard_governance_revocations')
    revoked_at = models.DateTimeField(null=True, blank=True)
    revocation_reason = models.CharField(max_length=500, blank=True, default='')
    retired_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'approved', 'rejected', 'revoked']),
                                   name='standard_governance_status_known'),
            models.CheckConstraint(condition=models.Q(record_revision__gte=1, expected_source_revision__gte=1),
                                   name='standard_governance_revisions_positive'),
            models.CheckConstraint(condition=models.Q(decided_by__isnull=True)
                                   | ~models.Q(decided_by=models.F('requested_by')),
                                   name='standard_governance_independent_decider'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Standard proposal content is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Standard proposal history is immutable')


class ProjectStandardAdoption(models.Model):
    """Project approval record; never grants access or mandatory-rule exemption."""
    standard_revision = models.ForeignKey(StandardGovernanceRevision, on_delete=models.PROTECT)
    project = models.ForeignKey(Project, on_delete=models.PROTECT)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                    related_name='standard_adoption_requests')
    source_sha256 = models.CharField(max_length=64)
    standard_metadata_sha256 = models.CharField(max_length=64)
    project_snapshot = models.JSONField()
    scope_sha256 = models.CharField(max_length=64)
    purpose_code = models.CharField(max_length=64)
    region_code = models.CharField(max_length=64)
    valid_from = models.DateTimeField()
    valid_to = models.DateTimeField()
    reason = models.CharField(max_length=500)
    status = models.CharField(max_length=16, default='pending', choices=[
        ('pending', '待审核'), ('approved', '已批准'), ('rejected', '已驳回'), ('revoked', '已撤销')])
    record_revision = models.PositiveBigIntegerField(default=1)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                  related_name='standard_adoption_decisions')
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_reason = models.CharField(max_length=500, blank=True, default='')
    revoked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                  related_name='standard_adoption_revocations')
    revoked_at = models.DateTimeField(null=True, blank=True)
    revocation_reason = models.CharField(max_length=500, blank=True, default='')
    retired_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'approved', 'rejected', 'revoked']),
                                   name='standard_adoption_status_known'),
            models.CheckConstraint(condition=models.Q(record_revision__gte=1),
                                   name='standard_adoption_revision_positive'),
            models.CheckConstraint(condition=models.Q(valid_to__gt=models.F('valid_from')),
                                   name='standard_adoption_half_open_range'),
            models.CheckConstraint(condition=models.Q(decided_by__isnull=True)
                                   | ~models.Q(decided_by=models.F('requested_by')),
                                   name='standard_adoption_independent_decider'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Standard adoption scope is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Standard adoption history is immutable')


class StandardProofProjection(models.Model):
    """Sensitive derived digest input; never an independent approval."""
    standard_revision = models.ForeignKey(StandardGovernanceRevision, null=True, blank=True,
                                          on_delete=models.PROTECT)
    adoption = models.ForeignKey(ProjectStandardAdoption, null=True, blank=True, on_delete=models.PROTECT)
    record_revision = models.PositiveBigIntegerField()
    kind = models.CharField(max_length=32)
    encoding = models.CharField(max_length=32, default='python-json-utf8-v1')
    schema_version = models.PositiveIntegerField(default=1)
    canonical_text = models.TextField()
    sha256 = models.CharField(max_length=64)
    origin = models.CharField(max_length=24, choices=[('approval', '批准事务'), ('reconstructed', '受控重建'),
                                                   ('retirement_reconstructed', '清理专用重建')])
    deletion = models.ForeignKey(DocumentDeletion, null=True, blank=True, on_delete=models.PROTECT)
    deletion_revision = models.PositiveBigIntegerField(null=True, blank=True)
    retired_at = models.DateTimeField(null=True, blank=True)
    generated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    generated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=(
                models.Q(standard_revision__isnull=False, adoption__isnull=True,
                         kind__in=['approved_snapshot', 'proposed_standard', 'cleanup_source_snapshot',
                                   'cleanup_proposed_standard', 'cleanup_approved_snapshot'])
                | models.Q(standard_revision__isnull=True, adoption__isnull=False,
                           kind__in=['adoption_scope', 'project_snapshot', 'cleanup_adoption_scope'])),
                name='standard_proof_source_kind'),
            models.CheckConstraint(condition=models.Q(record_revision__gte=1, schema_version=1,
                encoding='python-json-utf8-v1', origin__in=['approval', 'reconstructed', 'retirement_reconstructed']),
                name='standard_proof_encoding_known'),
            models.CheckConstraint(condition=(
                models.Q(origin__in=['approval', 'reconstructed'], deletion__isnull=True,
                         deletion_revision__isnull=True,
                         kind__in=['approved_snapshot', 'proposed_standard', 'adoption_scope', 'project_snapshot'])
                | models.Q(origin='retirement_reconstructed', deletion__isnull=False,
                           deletion_revision__isnull=False, deletion_revision__gte=1,
                           kind__in=['cleanup_source_snapshot', 'cleanup_proposed_standard',
                                     'cleanup_approved_snapshot', 'cleanup_adoption_scope'])),
                name='standard_proof_use_binding'),
            models.UniqueConstraint(fields=['standard_revision', 'record_revision', 'kind'],
                condition=models.Q(standard_revision__isnull=False, origin__in=['approval', 'reconstructed']),
                name='standard_proof_revision_unique'),
            models.UniqueConstraint(fields=['adoption', 'record_revision', 'kind'],
                condition=models.Q(adoption__isnull=False, origin__in=['approval', 'reconstructed']),
                name='standard_proof_adoption_unique'),
            models.UniqueConstraint(fields=['standard_revision', 'record_revision', 'kind', 'deletion', 'deletion_revision'],
                condition=models.Q(standard_revision__isnull=False, origin='retirement_reconstructed'),
                name='standard_cleanup_revision_unique'),
            models.UniqueConstraint(fields=['adoption', 'record_revision', 'kind', 'deletion', 'deletion_revision'],
                condition=models.Q(adoption__isnull=False, origin='retirement_reconstructed'),
                name='standard_cleanup_adoption_unique'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Standard proof projection is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Standard proof projection is immutable')


class StandardProofRetention(models.Model):
    """Explicit derived-proof rule; absence is never a no-retention decision."""
    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT)
    project = models.ForeignKey(Project, on_delete=models.PROTECT)
    retention_until = models.DateTimeField(null=True, blank=True)
    legal_hold = models.BooleanField()
    revision = models.PositiveBigIntegerField(default=1)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['version', 'project'], name='standard_retention_scope_unique'),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name='standard_retention_revision_positive'),
        ]


class StandardProofRetentionEvent(models.Model):
    """Append-only rule history, without source or standard proposal text."""
    retention = models.ForeignKey(StandardProofRetention, on_delete=models.PROTECT, related_name='events')
    revision = models.PositiveBigIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    reason = models.CharField(max_length=500)
    previous = models.JSONField(default=dict)
    current = models.JSONField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['retention', 'revision'], name='standard_retention_event_unique'),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name='standard_retention_event_revision_positive'),
            models.CheckConstraint(condition=~models.Q(reason=''), name='standard_retention_event_reason_required'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Standard retention history is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Standard retention history is immutable')


class StandardProofRetirement(models.Model):
    """Append-only erasure identities/digests; never source or reason text."""
    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT)
    deletion = models.ForeignKey(DocumentDeletion, on_delete=models.PROTECT)
    deletion_revision = models.PositiveBigIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    retired_at = models.DateTimeField(default=timezone.now)
    result = models.CharField(max_length=16, default='retired')
    manifest = models.JSONField()
    manifest_sha256 = models.CharField(max_length=64)
    manifest_encoding = models.CharField(max_length=32, default='pg-jsonb-utf8-v1')

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['deletion', 'deletion_revision'], name='standard_retirement_operation_unique'),
            models.CheckConstraint(condition=models.Q(deletion_revision__gte=1, result='retired',
                                                      manifest_encoding='pg-jsonb-utf8-v1'),
                                   name='standard_retirement_result_known'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Standard retirement receipt is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Standard retirement receipt is immutable')


class WorkspaceGroup(models.Model):
    name = models.CharField(max_length=200)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                on_delete=models.PROTECT, related_name='created_workspace_groups')
    is_system = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    sharing_clearance = models.PositiveSmallIntegerField(default=0)
    revision = models.PositiveBigIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(is_system=True, creator__isnull=True)
                                   | models.Q(is_system=False, creator__isnull=False),
                                   name='workspace_group_creator_consistent'),
            models.UniqueConstraint(fields=['is_system'], condition=models.Q(is_system=True),
                                    name='workspace_system_group_unique'),
            models.CheckConstraint(condition=models.Q(sharing_clearance__lte=3, revision__gte=1),
                                   name='workspace_group_bounds'),
        ]


class GroupMembership(models.Model):
    group = models.ForeignKey('documents.WorkspaceGroup', on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    active = models.BooleanField(default=True)
    clearance = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveBigIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['group', 'user'], name='workspace_group_member_unique'),
            models.CheckConstraint(condition=models.Q(clearance__lte=3, revision__gte=1),
                                   name='workspace_membership_bounds'),
        ]


class GroupFile(models.Model):
    group = models.ForeignKey('documents.WorkspaceGroup', on_delete=models.PROTECT)
    version = models.ForeignKey('documents.DocumentVersion', on_delete=models.PROTECT)
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    origin = models.CharField(max_length=24, default='owner_share', choices=[
        ('owner_share', 'Original uploader'), ('admin_assignment', 'Administrator assignment')])
    active = models.BooleanField(default=True)
    hidden = models.BooleanField(default=False)
    expires_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveBigIntegerField(default=1)
    reason = models.CharField(max_length=500, blank=True, default='')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['group', 'version'], name='workspace_group_version_unique'),
            models.CheckConstraint(condition=models.Q(revision__gte=1),
                                   name='workspace_group_file_revision'),
            models.CheckConstraint(condition=models.Q(origin__in=['owner_share', 'admin_assignment']),
                                   name='workspace_group_file_origin'),
        ]


class GroupDocumentControl(models.Model):
    """Admin control survives removal, re-sharing and newer source versions."""
    group = models.ForeignKey('documents.WorkspaceGroup', on_delete=models.PROTECT)
    document = models.ForeignKey('documents.Document', on_delete=models.PROTECT)
    admin_disabled = models.BooleanField(default=False)
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField(default=1)
    reason = models.CharField(max_length=500)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['group', 'document'], name='workspace_group_control_unique'),
            models.CheckConstraint(condition=models.Q(revision__gte=1),
                                   name='workspace_group_control_revision'),
        ]


class FileAssignment(models.Model):
    # Group assignments use GroupFile, keeping local controls in one place.
    version = models.ForeignKey('documents.DocumentVersion', on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    assigned_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                   related_name='workspace_assignments_made')
    active = models.BooleanField(default=True)
    clearance = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveBigIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['version', 'user'], name='workspace_file_assignment_unique'),
            models.CheckConstraint(condition=models.Q(clearance__lte=3, revision__gte=1),
                                   name='workspace_assignment_bounds'),
        ]


class QuestionExclusion(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    document = models.ForeignKey('documents.Document', on_delete=models.PROTECT)
    excluded = models.BooleanField(default=True)
    removed = models.BooleanField(default=False)
    revision = models.PositiveBigIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'document'], name='workspace_question_exclusion_unique'),
            models.CheckConstraint(condition=models.Q(revision__gte=1),
                                   name='workspace_exclusion_revision'),
        ]


class WorkspaceEvent(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    group = models.ForeignKey('documents.WorkspaceGroup', null=True, blank=True, on_delete=models.PROTECT)
    version = models.ForeignKey('documents.DocumentVersion', null=True, blank=True, on_delete=models.PROTECT)
    action = models.CharField(max_length=40)
    target_type = models.CharField(max_length=32, blank=True, default='')
    target_id = models.PositiveBigIntegerField(null=True, blank=True)
    revision = models.PositiveBigIntegerField(default=1)
    result = models.CharField(max_length=16, default='allowed')
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(revision__gte=1),
                                              name='workspace_event_revision')]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Workspace audit is append-only')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Workspace audit is append-only')


class GroupCreationRequest(models.Model):
    """Creation approval and its durable, not-yet-delivered notification state."""
    applicant = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                  related_name='group_creation_requests')
    name = models.CharField(max_length=200)
    version_ids = models.JSONField(default=list)
    request_key = models.CharField(max_length=128)
    request_digest = models.CharField(max_length=64)
    reason = models.CharField(max_length=500, blank=True, default='')
    status = models.CharField(max_length=16, default='pending', choices=[
        ('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected'), ('cancelled', 'Cancelled')])
    revision = models.PositiveBigIntegerField(default=1)
    group = models.OneToOneField('documents.WorkspaceGroup', null=True, blank=True,
                                on_delete=models.PROTECT, related_name='creation_request')
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.PROTECT, related_name='group_creation_decisions')
    decided_at = models.DateTimeField(null=True, blank=True)
    sharing_clearance = models.PositiveSmallIntegerField(null=True, blank=True)
    decision_key = models.CharField(max_length=128, blank=True, default='')
    decision_digest = models.CharField(max_length=64, blank=True, default='')
    decision_reason = models.CharField(max_length=500, blank=True, default='')
    notification_pending = models.BooleanField(default=False)
    notification_revision = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['applicant', 'request_key'], name='gcr_request_key_unique'),
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'approved', 'rejected', 'cancelled']),
                                   name='gcr_known_status'),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name='gcr_positive_revision'),
            models.CheckConstraint(condition=models.Q(sharing_clearance__isnull=True)
                                   | models.Q(sharing_clearance__lte=3), name='gcr_clearance_bounds'),
            models.CheckConstraint(condition=(
                models.Q(status='pending', revision=1, group__isnull=True, decided_by__isnull=True,
                         decided_at__isnull=True, sharing_clearance__isnull=True, decision_key='',
                         decision_digest='', notification_pending=False, notification_revision=0)
                | (models.Q(status='approved', group__isnull=False, decided_by__isnull=False,
                            decided_at__isnull=False, sharing_clearance__isnull=False,
                            revision__gte=2, notification_revision=models.F('revision'))
                   & ~models.Q(decision_key='') & ~models.Q(decision_digest=''))
                | (models.Q(status='rejected', group__isnull=True, decided_by__isnull=False,
                            decided_at__isnull=False, sharing_clearance__isnull=True,
                            revision__gte=2, notification_revision=models.F('revision'))
                   & ~models.Q(decision_key='') & ~models.Q(decision_digest=''))
                | (models.Q(status='cancelled', group__isnull=True, sharing_clearance__isnull=True,
                            decided_by=models.F('applicant'), decided_by__isnull=False, decided_at__isnull=False, revision__gte=2,
                            notification_pending=False, notification_revision=0)
                   & ~models.Q(decision_key='') & ~models.Q(decision_digest=''))
            ), name='gcr_decision_consistent'),
        ]


class DirectGroupCreation(models.Model):
    """Immutable creation receipt; contains no approval or decision fiction."""

    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                related_name='direct_group_creations')
    group = models.OneToOneField(WorkspaceGroup, on_delete=models.PROTECT,
                                 related_name='direct_creation')
    name = models.CharField(max_length=200)
    version_ids = models.JSONField(default=list)
    request_key = models.CharField(max_length=128)
    request_digest = models.CharField(max_length=64)
    reason = models.CharField(max_length=500, blank=True, default='')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['creator', 'request_key'],
                                               name='direct_group_creation_key_unique')]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Direct group creation receipt is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Direct group creation receipt is immutable')


class GroupInvitation(models.Model):
    group = models.ForeignKey('documents.WorkspaceGroup', on_delete=models.PROTECT)
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    token_digest = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    max_uses = models.PositiveSmallIntegerField(default=1)
    uses = models.PositiveSmallIntegerField(default=0)
    revoked = models.BooleanField(default=False)
    revision = models.PositiveBigIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(max_uses__gte=1, max_uses__lte=100,
                uses__lte=models.F('max_uses'), revision__gte=1), name='group_invitation_bounds'),
        ]


class GroupMembershipRequest(models.Model):
    group = models.ForeignKey('documents.WorkspaceGroup', on_delete=models.PROTECT)
    kind = models.CharField(max_length=8, choices=[('join', 'Join'), ('leave', 'Leave')])
    applicant = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                  related_name='group_membership_requests')
    invitation = models.ForeignKey('documents.GroupInvitation', null=True, blank=True,
                                   on_delete=models.PROTECT)
    membership_revision = models.PositiveBigIntegerField(default=0)
    request_key = models.CharField(max_length=128)
    request_digest = models.CharField(max_length=64)
    reason = models.CharField(max_length=500, blank=True, default='')
    status = models.CharField(max_length=16, default='pending', choices=[
        ('pending', 'Pending'), ('approved', 'Approved'), ('rejected', 'Rejected'), ('cancelled', 'Cancelled')])
    revision = models.PositiveBigIntegerField(default=1)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.PROTECT, related_name='group_membership_decisions')
    decided_at = models.DateTimeField(null=True, blank=True)
    membership_clearance = models.PositiveSmallIntegerField(null=True, blank=True)
    decision_key = models.CharField(max_length=128, blank=True, default='')
    decision_digest = models.CharField(max_length=64, blank=True, default='')
    decision_reason = models.CharField(max_length=500, blank=True, default='')
    notification_pending = models.BooleanField(default=False)
    notification_revision = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['applicant', 'kind', 'request_key'], name='gmr_request_key_unique'),
            models.UniqueConstraint(fields=['applicant', 'group', 'kind'],
                                    condition=models.Q(status='pending'), name='gmr_pending_target_unique'),
            models.CheckConstraint(condition=models.Q(kind__in=['join', 'leave']), name='gmr_known_kind'),
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'approved', 'rejected', 'cancelled']),
                                   name='gmr_known_status'),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name='gmr_positive_revision'),
            models.CheckConstraint(condition=models.Q(membership_clearance__isnull=True)
                                   | models.Q(membership_clearance__lte=3), name='gmr_clearance_bounds'),
            models.CheckConstraint(condition=models.Q(kind='join') | models.Q(invitation__isnull=True),
                                   name='gmr_invitation_join_only'),
            models.CheckConstraint(condition=(
                models.Q(status='pending', revision=1, decided_by__isnull=True, decided_at__isnull=True,
                         membership_clearance__isnull=True, decision_key='', decision_digest='',
                         notification_pending=False, notification_revision=0)
                | ((models.Q(status='approved', kind='join', membership_clearance__isnull=False)
                    | models.Q(status='approved', kind='leave', membership_clearance__isnull=True)
                    | models.Q(status='rejected', membership_clearance__isnull=True))
                   & models.Q(decided_by__isnull=False, decided_at__isnull=False, revision__gte=2,
                              notification_revision=models.F('revision'))
                   & ~models.Q(decision_key='') & ~models.Q(decision_digest=''))
                | (models.Q(status='cancelled', membership_clearance__isnull=True,
                            decided_by=models.F('applicant'), decided_by__isnull=False, decided_at__isnull=False, revision__gte=2,
                            notification_pending=False, notification_revision=0)
                   & ~models.Q(decision_key='') & ~models.Q(decision_digest=''))
            ), name='gmr_decision_consistent'),
        ]
