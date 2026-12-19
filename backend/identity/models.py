from django.conf import settings
from django.db import models


class IdentityState(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField(default=1)
    can_create_group = models.BooleanField(default=False)
    must_change_password = models.BooleanField(default=False)


class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(pk=1),
                                              name='installation_credential_singleton')]


class VoluntaryMFA(models.Model):
    """本人确认后启用的因子；与受管身份生命周期独立。"""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                related_name='voluntary_mfa')
    enabled = models.BooleanField(default=False)
    revision = models.PositiveBigIntegerField(default=1)
    encrypted_secret = models.BinaryField(default=bytes, blank=True)
    last_used_step = models.BigIntegerField(default=-1)
    recovery_hashes = models.JSONField(default=list)
    candidate_secret = models.BinaryField(default=bytes, blank=True)
    candidate_revision = models.PositiveBigIntegerField(default=1)
    candidate_identity_revision = models.PositiveBigIntegerField(default=0)
    candidate_expires_at = models.DateTimeField(null=True, blank=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    challenge_digest = models.CharField(max_length=64, blank=True)
    challenge_expires_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(revision__gte=1, candidate_revision__gte=1),
                                   name='voluntary_mfa_positive_revisions'),
            models.CheckConstraint(condition=models.Q(failed_attempts__lte=5, last_used_step__gte=-1),
                                   name='voluntary_mfa_attempt_step_bounds'),
        ]


class VoluntaryMFAEvent(models.Model):
    """不含因子、恢复码或密码的认证与控制审计。"""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                             related_name='voluntary_mfa_events')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name='voluntary_mfa_events_authored')
    action = models.CharField(max_length=32)
    successful = models.BooleanField()
    reason = models.CharField(max_length=500)
    factor_revision = models.PositiveBigIntegerField()
    identity_revision = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Voluntary MFA audit is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Voluntary MFA audit is immutable')


class AdministratorBinding(models.Model):
    """The one human administrator; identity_revision is an initialization snapshot."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                related_name='administrator_binding')
    revision = models.PositiveBigIntegerField(default=1)
    identity_revision = models.PositiveBigIntegerField()
    reason = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(pk=1), name='administrator_binding_singleton'),
            models.CheckConstraint(condition=models.Q(revision__gte=1),
                                   name='administrator_binding_revision_positive'),
            models.CheckConstraint(condition=models.Q(identity_revision__gte=1),
                                   name='administrator_binding_identity_revision_positive'),
        ]


class ManagedLocalIdentity(models.Model):
    """有责任人、复核期限和加密第二因素的受管本地试点。"""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    responsible = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                    related_name='local_identities_responsible')
    encrypted_secret = models.BinaryField()
    revision = models.PositiveBigIntegerField(default=1)
    active = models.BooleanField(default=True)
    expires_at = models.DateTimeField()
    review_due_at = models.DateTimeField()
    last_used_step = models.BigIntegerField(default=-1)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        permissions = [('manage_managedlocalidentity', 'Can provision managed local pilot identities')]
        constraints = [
            models.CheckConstraint(condition=models.Q(revision__gte=1), name='local_identity_revision_positive'),
            models.CheckConstraint(condition=models.Q(review_due_at__lte=models.F('expires_at')),
                                   name='local_identity_review_before_expiry'),
        ]


class MFAAuthenticationEvent(models.Model):
    identity = models.ForeignKey(ManagedLocalIdentity, on_delete=models.PROTECT)
    successful = models.BooleanField()
    reason = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk is not None and type(self).objects.filter(pk=self.pk).exists()):
            raise ValueError('Authentication audit is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Authentication audit is immutable')


class IdentityChange(models.Model):
    """事务内身份变更证据及待投递记录；尚非外部封存的审计链。"""
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name='identity_changes_authored')
    subject = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField()
    active = models.BooleanField()
    reason = models.CharField(max_length=500)
    source = models.CharField(max_length=32, default='local_admin')
    created_at = models.DateTimeField(auto_now_add=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['subject', 'revision'],
                                               name='identity_change_revision_unique')]


WORKSPACE_SERVICE_ACCOUNT_BINDINGS = {
    'documents.intake_classify': 'MCP_RAG_INTAKE_CLASSIFY_SERVICE_ACCOUNT_ID',
    'ingestion.parse': 'MCP_RAG_PARSE_SERVICE_ACCOUNT_ID',
}


class ServiceAccount(models.Model):
    """受管机器身份；只保存范围与凭证代次，不保存明文凭证。"""

    name = models.CharField(max_length=100, unique=True)
    scopes = models.JSONField(default=list)
    expires_at = models.DateTimeField(null=True, blank=True)
    active = models.BooleanField(default=True)
    revision = models.PositiveBigIntegerField(default=1)
    credential_revision = models.PositiveBigIntegerField(default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='service_accounts_created',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    disabled_at = models.DateTimeField(null=True, blank=True)
    disabled_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        permissions = [
            ('manage_serviceaccount', 'Can manage service accounts'),
        ]
        constraints = [
            models.CheckConstraint(condition=models.Q(revision__gte=1),
                                   name='service_account_revision_positive'),
            models.CheckConstraint(condition=models.Q(credential_revision__gte=1),
                                   name='service_account_credential_revision_positive'),
            models.CheckConstraint(
                condition=(models.Q(expires_at__isnull=False)
                           | models.Q(scopes__in=[[scope] for scope in WORKSPACE_SERVICE_ACCOUNT_BINDINGS])),
                name='service_account_permanent_workspace_scope',
            ),
        ]


class ServiceAccountAudit(models.Model):
    """服务账号状态事件；前序哈希用于检测应用层改写、删除和重排。"""

    class Action(models.TextChoices):
        CREATED = 'created', '创建'
        ROTATED = 'rotated', '轮换'
        DISABLED = 'disabled', '停用'
        EXPIRY_CHANGED = 'expiry_changed', '更改到期时间'

    account = models.ForeignKey(
        ServiceAccount,
        on_delete=models.PROTECT,
        related_name='audit_events',
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='service_account_audit_events',
    )
    revision = models.PositiveBigIntegerField()
    action = models.CharField(max_length=16, choices=Action.choices)
    details = models.JSONField(default=dict)
    previous_digest = models.CharField(max_length=64, blank=True)
    event_digest = models.CharField(max_length=64)
    created_at = models.DateTimeField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['account', 'revision'],
                                   name='service_account_audit_revision_unique'),
            models.CheckConstraint(
                condition=models.Q(action__in=['created', 'rotated', 'disabled', 'expiry_changed']),
                name='service_account_audit_action_known',
            ),
        ]
        ordering = ['account_id', 'revision']

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError('Service account audit events are append-only')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Service account audit events are append-only')


class BreakGlassAccount(models.Model):
    """预登记应急主体；不携带库授权或系统超级权限。"""

    subject = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                   related_name='break_glass_account')
    custodian_one = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                      related_name='break_glass_custody_one')
    custodian_two = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                      related_name='break_glass_custody_two')
    registered_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                      related_name='break_glass_registered')
    review_required = models.BooleanField(default=False)
    audit_sequence = models.PositiveBigIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        permissions = [('manage_breakglassaccount', 'Can preregister and review emergency control identities')]
        constraints = [models.CheckConstraint(condition=(
            ~models.Q(subject=models.F('custodian_one'))
            & ~models.Q(subject=models.F('custodian_two'))
            & ~models.Q(custodian_one=models.F('custodian_two'))), name='break_glass_distinct_custodians')]


class BreakGlassRequest(models.Model):
    account = models.ForeignKey(BreakGlassAccount, on_delete=models.PROTECT, related_name='requests')
    knowledge_base = models.ForeignKey('knowledge_bases.KnowledgeBase', on_delete=models.PROTECT)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                     related_name='break_glass_requested')
    action = models.CharField(max_length=32, default='control_status')
    reason = models.CharField(max_length=500)
    status = models.CharField(max_length=16, default='pending')
    expires_at = models.DateTimeField()
    subject_identity_revision = models.PositiveBigIntegerField()
    subject_mfa_revision = models.PositiveBigIntegerField()
    requester_identity_revision = models.PositiveBigIntegerField()
    requester_mfa_revision = models.PositiveBigIntegerField()
    policy_version = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    frozen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        permissions = [('approve_breakglassrequest', 'Can confirm preregistered emergency control requests')]
        constraints = [
            models.CheckConstraint(condition=models.Q(action='control_status'), name='break_glass_control_only'),
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'active', 'frozen']),
                                   name='break_glass_request_status'),
            models.UniqueConstraint(fields=['account'], condition=models.Q(status__in=['pending', 'active']),
                                    name='break_glass_one_open_request'),
        ]


class BreakGlassApproval(models.Model):
    request = models.ForeignKey(BreakGlassRequest, on_delete=models.PROTECT, related_name='approvals')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    identity_revision = models.PositiveBigIntegerField()
    mfa_revision = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['request', 'actor'], name='break_glass_approval_actor_unique')]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError('Emergency approval is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Emergency approval is immutable')


class BreakGlassEvent(models.Model):
    account = models.ForeignKey(BreakGlassAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='events')
    request = models.ForeignKey(BreakGlassRequest, null=True, blank=True, on_delete=models.PROTECT,
                                related_name='events')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT)
    sequence = models.PositiveBigIntegerField()
    action = models.CharField(max_length=32)
    details = models.JSONField(default=dict)
    previous_digest = models.CharField(max_length=64, blank=True)
    event_digest = models.CharField(max_length=64)
    created_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['account', 'sequence'], name='break_glass_event_sequence_unique')]
        ordering = ['account_id', 'sequence']

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError('Emergency audit is append-only')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Emergency audit is append-only')


class WorkspaceNotification(models.Model):
    """Private inbox projection, never the authority for an approval or grant."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                             related_name='workspace_notifications')
    approval_type = models.CharField(max_length=24, choices=[
        ('group_create', 'Group creation'), ('group_join', 'Group joining'), ('group_leave', 'Group leaving')])
    approval_id = models.PositiveBigIntegerField()
    approval_revision = models.PositiveBigIntegerField()
    outcome = models.CharField(max_length=16, choices=[('approved', 'Approved'), ('rejected', 'Rejected')])
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'approval_type', 'approval_id', 'approval_revision'],
                                    name='workspace_notice_source_unique'),
            models.CheckConstraint(condition=models.Q(approval_type__in=['group_create', 'group_join', 'group_leave']),
                                   name='workspace_notice_known_type'),
            models.CheckConstraint(condition=models.Q(outcome__in=['approved', 'rejected'],
                                                       approval_id__gte=1, approval_revision__gte=2),
                                   name='workspace_notice_valid_source'),
        ]


class UserDeletion(models.Model):
    """Immutable application tombstone and original committed API snapshot."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                related_name='application_deletion')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                               related_name='user_deletions')
    deleted_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=500)
    identity_revision = models.PositiveBigIntegerField()
    key_digest = models.CharField(max_length=64)
    request_digest = models.CharField(max_length=64)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['actor', 'key_digest'], name='user_deletion_actor_key_unique'),
            models.CheckConstraint(condition=models.Q(identity_revision__gte=1),
                                   name='user_deletion_positive_revision'),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Application user deletion is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Application user deletion is immutable')
