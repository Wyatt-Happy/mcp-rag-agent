"""规范化组织、项目、库及唯一用户授权，主键不依赖名称。"""
from django.conf import settings
import uuid
from django.db import models, transaction
from django.utils import timezone

from .audit_chain import finalize_event, prepare_event


class ScopeProvisionCandidate(models.Model):
    """An inert creation intent; reserving an ID creates no usable scope."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scope = models.CharField(max_length=16)
    resource_id = models.PositiveBigIntegerField()
    deployment_id = models.CharField(max_length=128)
    dataset_id = models.CharField(max_length=128)
    parent_id = models.PositiveBigIntegerField(null=True, blank=True)
    parent_versions = models.JSONField(default=dict)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                                     related_name='scope_creation_requests')
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
                              related_name='scope_creation_responsibilities')
    metadata = models.JSONField()
    snapshot = models.JSONField()
    snapshot_sha256 = models.CharField(max_length=64)
    revision = models.PositiveBigIntegerField(default=1)
    created_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    status = models.CharField(max_length=16, default='pending', choices=[
        ('pending', '待批准'), ('consumed', '已消费'), ('cancelled', '已取消'), ('expired', '已过期')])
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name='scope_creation_approvals')
    executed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name='scope_creation_executions')
    approval_sha256 = models.CharField(max_length=64, blank=True)
    baseline_sha256 = models.CharField(max_length=64, blank=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                  related_name='scope_creation_closures')
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['scope', 'resource_id'], name='scope_provision_reserved_id_unique'),
            models.UniqueConstraint(fields=['scope'], condition=models.Q(scope='organization', status='consumed'),
                                    name='scope_provision_one_bootstrap'),
            models.CheckConstraint(condition=models.Q(scope__in=['organization', 'project', 'knowledge_base']),
                                   name='scope_provision_known_scope'),
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'consumed', 'cancelled', 'expired']),
                                   name='scope_provision_known_status'),
            models.CheckConstraint(condition=models.Q(resource_id__gte=1, revision__gte=1),
                                   name='scope_provision_positive_versions'),
        ]


class Organization(models.Model):
    name = models.CharField(max_length=200)
    policy_version = models.PositiveBigIntegerField(default=1)
    audit_start_version = models.PositiveBigIntegerField(default=0)

    class Meta:
        permissions = [('provision_organization', 'Can provision managed organizations')]
        constraints = [models.CheckConstraint(condition=models.Q(policy_version__gte=1),
                                             name='organization_policy_version_positive')]


class OrganizationAccessChange(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    subject_id = models.PositiveBigIntegerField()
    policy_version = models.PositiveBigIntegerField()
    action = models.CharField(max_length=32)
    details = models.JSONField(default=dict)
    previous_digest = models.CharField(max_length=64, blank=True)
    event_digest = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['organization', 'policy_version'],
                                              name='organization_access_change_version_unique')]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Organization audit is append-only')
        using = kwargs.get('using') or 'default'
        with transaction.atomic(using=using):
            prepare_event(self, scope_field='organization', scope='organization', using=using)
            result = super().save(*args, **kwargs)
            finalize_event(self, scope='organization')
        return result

    def delete(self, *args, **kwargs):
        raise ValueError('Organization audit is append-only')


class Project(models.Model):
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    name = models.CharField(max_length=200)
    default_intake_knowledge_base = models.ForeignKey(
        'KnowledgeBase', null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    security_level = models.PositiveSmallIntegerField(default=1)
    allow_access_requests = models.BooleanField(default=False)
    policy_version = models.PositiveBigIntegerField(default=1)
    audit_start_version = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(security_level__lte=3), name='project_security_level_range'),
            models.CheckConstraint(condition=models.Q(policy_version__gte=1), name='project_policy_version_positive'),
        ]


class KnowledgeBase(models.Model):
    class AccessScope(models.TextChoices):
        ORGANIZATION = 'organization', '组织共用'
        PROJECT = 'project', '项目共用'
        RESTRICTED = 'restricted', '项目受限'

    project = models.ForeignKey(Project, on_delete=models.PROTECT)
    name = models.CharField(max_length=200)
    security_level = models.PositiveSmallIntegerField(default=1)
    published = models.BooleanField(default=False)
    recovery_authorization_pending = models.BooleanField(default=False)
    recovery_content_pending = models.BooleanField(default=False)
    access_scope = models.CharField(max_length=16, choices=AccessScope.choices, default=AccessScope.RESTRICTED)
    policy_version = models.PositiveBigIntegerField(default=1)
    audit_start_version = models.PositiveBigIntegerField(default=0)
    # Parser defaults are versioned separately from authorization policy.  The
    # ingestion task copies this JSON into an immutable snapshot before work is
    # queued; changing the library later never mutates an in-flight task.
    processing_config = models.JSONField(default=dict)
    processing_config_version = models.PositiveBigIntegerField(default=1)

    class Meta:
        permissions = [('quarantine_recovery', 'Can quarantine restored knowledge bases')]
        constraints = [
            models.CheckConstraint(condition=models.Q(security_level__lte=3), name='kb_security_level_range'),
            models.CheckConstraint(condition=models.Q(policy_version__gte=1), name='kb_policy_version_positive'),
            models.CheckConstraint(condition=models.Q(processing_config_version__gte=1), name='kb_processing_config_version_positive'),
            models.CheckConstraint(condition=models.Q(access_scope__in=['organization', 'project', 'restricted']), name='kb_access_scope_known'),
        ]


class AccessGrant(models.Model):
    class Role(models.TextChoices):
        READER = 'reader', '查询者'
        UPLOADER = 'uploader', '上传者'
        REVIEWER = 'reviewer', '资料审核者'
        MANAGER = 'manager', '库管理员'
        SECURITY = 'security', '安全管理员'
        OPERATIONS = 'operations', '运维人员'

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    knowledge_base = models.ForeignKey(KnowledgeBase, on_delete=models.PROTECT)
    role = models.CharField(max_length=16, choices=Role.choices)
    clearance = models.PositiveSmallIntegerField(default=0)
    denied = models.BooleanField(default=False)
    expires_at = models.DateTimeField(null=True, blank=True)
    # Existing managed role grants retain their role matrix. Newly approved
    # applications use individual ActionGrant records instead.
    scoped_actions = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'knowledge_base'], name='grant_user_kb_unique'),
            models.CheckConstraint(condition=models.Q(clearance__lte=3), name='grant_clearance_range'),
            models.CheckConstraint(condition=models.Q(role__in=['reader', 'uploader', 'reviewer', 'manager', 'security', 'operations']), name='grant_role_known'),
        ]


class OrganizationMembership(models.Model):
    """组织共用库的继承授权；显式拒绝优先于继承。"""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    role = models.CharField(max_length=16, choices=AccessGrant.Role.choices, default=AccessGrant.Role.READER)
    clearance = models.PositiveSmallIntegerField(default=0)
    denied = models.BooleanField(default=False)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'organization'], name='org_membership_user_unique'),
            models.CheckConstraint(condition=models.Q(clearance__lte=3), name='org_membership_clearance_range'),
            models.CheckConstraint(condition=models.Q(role__in=['reader', 'uploader', 'reviewer', 'manager', 'security', 'operations']), name='org_membership_role_known'),
        ]


class ProjectMembership(models.Model):
    """项目共用库的继承授权；项目受限库不使用该记录自动放行。"""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    project = models.ForeignKey(Project, on_delete=models.PROTECT)
    role = models.CharField(max_length=16, choices=AccessGrant.Role.choices, default=AccessGrant.Role.READER)
    clearance = models.PositiveSmallIntegerField(default=0)
    denied = models.BooleanField(default=False)
    expires_at = models.DateTimeField(null=True, blank=True)
    scoped_actions = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'project'], name='project_membership_user_unique'),
            models.CheckConstraint(condition=models.Q(clearance__lte=3), name='project_membership_clearance_range'),
            models.CheckConstraint(condition=models.Q(role__in=['reader', 'uploader', 'reviewer', 'manager', 'security', 'operations']), name='project_membership_role_known'),
        ]


class AccessRequest(models.Model):
    """访问申请记录；pending 本身不授予任何读取或写入权限。"""

    class Action(models.TextChoices):
        READ = 'read', '查询'
        UPLOAD = 'upload', '上传'
        REVIEW = 'review', '审核'
        MANAGE = 'manage', '管理'
        MANAGE_ACL = 'manage_acl', '授权管理'
        OPERATE = 'operate', '运维'
        DOWNLOAD = 'download', '下载'
        EXPORT = 'export', '导出'

    class Status(models.TextChoices):
        PENDING = 'pending', '待审批'
        APPROVED = 'approved', '已批准'
        REJECTED = 'rejected', '已拒绝'
        CANCELLED = 'cancelled', '已取消'
        EXPIRED = 'expired', '已过期'

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    project = models.ForeignKey(Project, on_delete=models.PROTECT)
    knowledge_base = models.ForeignKey(KnowledgeBase, null=True, blank=True, on_delete=models.PROTECT)
    action = models.CharField(max_length=16, choices=Action.choices)
    requested_role = models.CharField(max_length=16, choices=AccessGrant.Role.choices)
    clearance = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True)
    # Keep the applicant rationale separate from the approver's decision note.
    reason = models.CharField(max_length=500, blank=True)
    policy_version = models.PositiveBigIntegerField(default=1)
    project_policy_version = models.PositiveBigIntegerField(default=1)
    join_project = models.BooleanField(default=False)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    decision_reason = models.CharField(max_length=500, blank=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.PROTECT, related_name='decided_access_requests')
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'knowledge_base', 'action', 'status'],
                                    condition=models.Q(status='pending'),
                                    name='pending_access_request_unique'),
            models.UniqueConstraint(fields=['user', 'project', 'action'],
                                    condition=models.Q(status='pending', knowledge_base__isnull=True),
                                    name='pending_project_access_request_unique'),
            models.CheckConstraint(condition=models.Q(clearance__lte=3), name='access_request_clearance_range'),
            models.CheckConstraint(condition=models.Q(action__in=['read', 'upload', 'review', 'manage', 'manage_acl', 'operate', 'download', 'export']), name='access_request_action_known'),
            models.CheckConstraint(condition=models.Q(requested_role__in=['reader', 'uploader', 'reviewer', 'manager', 'security', 'operations']), name='access_request_role_known'),
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'approved', 'rejected', 'cancelled', 'expired']), name='access_request_status_known'),
            models.CheckConstraint(condition=models.Q(policy_version__gte=1), name='access_request_policy_version_positive'),
            models.CheckConstraint(condition=models.Q(project_policy_version__gte=1), name='access_request_project_version_positive'),
            models.CheckConstraint(condition=models.Q(knowledge_base__isnull=False) | models.Q(join_project=True), name='project_request_includes_membership'),
        ]


class AccessChange(models.Model):
    knowledge_base = models.ForeignKey(KnowledgeBase, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    subject_id = models.PositiveBigIntegerField()
    policy_version = models.PositiveBigIntegerField()
    action = models.CharField(max_length=32, default='grant')
    details = models.JSONField(default=dict)
    previous_digest = models.CharField(max_length=64, blank=True)
    event_digest = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['knowledge_base', 'policy_version'], name='access_change_version_unique')]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Knowledge-base audit is append-only')
        using = kwargs.get('using') or 'default'
        with transaction.atomic(using=using):
            prepare_event(self, scope_field='knowledge_base', scope='knowledge_base', using=using)
            result = super().save(*args, **kwargs)
            finalize_event(self, scope='knowledge_base')
        return result

    def delete(self, *args, **kwargs):
        raise ValueError('Knowledge-base audit is append-only')


class ActionGrant(models.Model):
    """逐动作显式授权；下载/导出仍需要独立读取授权。"""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    knowledge_base = models.ForeignKey(KnowledgeBase, on_delete=models.PROTECT)
    action = models.CharField(max_length=16, choices=AccessRequest.Action.choices)
    clearance = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'knowledge_base', 'action'], name='action_grant_unique'),
            models.CheckConstraint(condition=models.Q(action__in=AccessRequest.Action.values), name='action_grant_known'),
            models.CheckConstraint(condition=models.Q(clearance__lte=3), name='action_grant_clearance_range'),
        ]


class ProjectActionGrant(models.Model):
    """项目共用库的逐动作授权，不为项目受限库提供库授权。"""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    project = models.ForeignKey(Project, on_delete=models.PROTECT)
    action = models.CharField(max_length=16, choices=AccessRequest.Action.choices)
    clearance = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['user', 'project', 'action'], name='project_action_grant_unique'),
            models.CheckConstraint(condition=models.Q(action__in=AccessRequest.Action.values), name='project_action_grant_known'),
            models.CheckConstraint(condition=models.Q(clearance__lte=3), name='project_action_grant_clearance_range'),
        ]


class ProjectAccessChange(models.Model):
    """项目成员和动作的同事务审计；库策略同步变更单列 AccessChange。"""
    project = models.ForeignKey(Project, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    subject_id = models.PositiveBigIntegerField()
    policy_version = models.PositiveBigIntegerField()
    action = models.CharField(max_length=32)
    details = models.JSONField(default=dict)
    previous_digest = models.CharField(max_length=64, blank=True)
    event_digest = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['project', 'policy_version'], name='project_access_change_version_unique')]

    def save(self, *args, **kwargs):
        if not self._state.adding or self.pk is not None:
            raise ValueError('Project audit is append-only')
        using = kwargs.get('using') or 'default'
        with transaction.atomic(using=using):
            prepare_event(self, scope_field='project', scope='project', using=using)
            result = super().save(*args, **kwargs)
            finalize_event(self, scope='project')
        return result

    def delete(self, *args, **kwargs):
        raise ValueError('Project audit is append-only')


class InstallationWorkspace(models.Model):
    """Exact installation-owned scope IDs; names never identify an installation."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    initialization_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    organization = models.OneToOneField(Organization, on_delete=models.PROTECT)
    project = models.OneToOneField(Project, on_delete=models.PROTECT)
    knowledge_base = models.OneToOneField(KnowledgeBase, on_delete=models.PROTECT)
    manifest = models.JSONField()
    manifest_sha256 = models.CharField(max_length=64)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(pk=1), name='installation_workspace_singleton')]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError('Installation workspace receipt is immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Installation workspace receipt is immutable')
