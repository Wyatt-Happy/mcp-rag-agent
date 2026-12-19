from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from documents.models import DocumentVersion
from knowledge_bases.models import KnowledgeBase
from .name_index import IndexedName, lookup_prefix


class ReviewStatus(models.TextChoices):
    CANDIDATE = 'candidate', '候选'
    PENDING = 'pending', '待审核'
    CONFIRMED = 'confirmed', '已确认'
    REJECTED = 'rejected', '已驳回'


class Entity(IndexedName):
    name_field = 'canonical_name'
    knowledge_base = models.ForeignKey(KnowledgeBase, on_delete=models.PROTECT)
    entity_type = models.CharField(max_length=32)
    canonical_name = models.CharField(max_length=255)
    canonical_identifier = models.CharField(max_length=128, blank=True, default='')
    context_snapshot = models.CharField(max_length=1000, blank=True, default='')
    content_retired_at = models.DateTimeField(null=True, blank=True)
    redirect_to = models.ForeignKey(
        'self', null=True, blank=True, on_delete=models.PROTECT,
        related_name='redirect_sources',
    )

    class Meta:
        indexes = [models.Index(fields=['lookup_digest'], name='graph_entity_digest',
                                condition=models.Q(content_retired_at__isnull=True))]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(id=models.F('redirect_to_id')),
                name='entity_redirect_not_self',
            ),
        ]


class Alias(IndexedName):
    name_field = 'name'
    entity = models.ForeignKey(Entity, on_delete=models.PROTECT)
    name = models.CharField(max_length=255)
    content_retired_at = models.DateTimeField(null=True, blank=True)
    source_version = models.ForeignKey(
        DocumentVersion, null=True, blank=True, on_delete=models.PROTECT,
        related_name='entity_aliases',
    )
    locator = models.JSONField(default=dict)
    status = models.CharField(
        max_length=16, choices=ReviewStatus.choices, default=ReviewStatus.CANDIDATE,
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
        related_name='reviewed_entity_aliases',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, null=True)
    # Set when the nightly model extraction wrote this name (no human review).
    extraction = models.ForeignKey('GraphExtraction', null=True, blank=True, on_delete=models.PROTECT,
                                   related_name='aliases')

    class Meta:
        indexes = [
            models.Index(fields=['lookup_digest'], name='graph_alias_digest',
                         condition=models.Q(content_retired_at__isnull=True)),
            models.Index(lookup_prefix('name'), 'source_version', 'id', name='graph_alias_lookup',
                         condition=models.Q(content_retired_at__isnull=True, status='confirmed')),
        ]
        constraints = [
            # One name per source: each document keeps its own evidence for it.
            models.UniqueConstraint(fields=['entity', 'name', 'source_version'],
                                    condition=models.Q(content_retired_at__isnull=True),
                                    name='entity_alias_unique'),
            models.CheckConstraint(
                condition=models.Q(status__in=ReviewStatus.values),
                name='entity_alias_status_known',
            ),
            models.CheckConstraint(
                condition=~models.Q(status=ReviewStatus.CONFIRMED)
                | models.Q(source_version__isnull=False),
                name='confirmed_alias_has_source',
            ),
        ]

    def clean(self):
        super().clean()
        if not isinstance(self.locator, dict) or not self.locator:
            raise ValidationError('Alias evidence requires a locator')
        if self.source_version_id and self.entity_id:
            source_library_id = self.source_version.document.knowledge_base_id
            if source_library_id != self.entity.knowledge_base_id:
                raise ValidationError('Alias evidence must belong to the entity knowledge base')


class RelationEvidence(models.Model):
    class Predicate(models.TextChoices):
        UNKNOWN = 'unknown', '历史未知'
        BELONGS_TO = 'belongs_to', '属于'
        REFERENCES = 'references', '引用'
        APPLIES_TO = 'applies_to', '适用'
        SUPERSEDES = 'supersedes', '替代'
        CONNECTS = 'connects', '连接'
        DESCRIBES = 'describes', '描述'
        SAME_AS = 'same_as', '同一实体'

    subject = models.ForeignKey(Entity, on_delete=models.PROTECT, related_name='outgoing_evidence')
    predicate = models.CharField(max_length=32, choices=Predicate.choices)
    object = models.ForeignKey(Entity, on_delete=models.PROTECT, related_name='incoming_evidence')
    source_version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT)
    content_retired_at = models.DateTimeField(null=True, blank=True)
    locator = models.JSONField()
    status = models.CharField(
        max_length=16, choices=ReviewStatus.choices, default=ReviewStatus.CANDIDATE,
    )
    valid_from = models.DateField(null=True, blank=True)
    valid_to = models.DateField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
        related_name='reviewed_relation_evidence',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, null=True)
    extraction = models.ForeignKey('GraphExtraction', null=True, blank=True, on_delete=models.PROTECT,
                                   related_name='relations')

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(predicate__in=[
                    'unknown', 'belongs_to', 'references', 'applies_to',
                    'supersedes', 'connects', 'describes', 'same_as',
                ]),
                name='relation_predicate_known',
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=ReviewStatus.values),
                name='relation_status_known',
            ),
            models.CheckConstraint(
                condition=models.Q(valid_to__isnull=True)
                | models.Q(valid_from__isnull=True)
                | models.Q(valid_to__gte=models.F('valid_from')),
                name='relation_valid_range_ordered',
            ),
        ]

    def clean(self):
        super().clean()
        if self.predicate == self.Predicate.UNKNOWN:
            raise ValidationError('Unknown legacy predicates cannot be published')
        if not isinstance(self.locator, dict) or not self.locator:
            raise ValidationError('Relation evidence requires a locator')
        if self.subject_id and self.object_id:
            if self.subject.knowledge_base_id != self.object.knowledge_base_id:
                raise ValidationError('Relation endpoints must share a knowledge base')
            if (self.source_version_id
                    and self.source_version.document.knowledge_base_id
                    != self.subject.knowledge_base_id):
                raise ValidationError('Relation evidence must share the endpoint knowledge base')


class EntityMerge(models.Model):
    class Status(models.TextChoices):
        CONFIRMED = 'confirmed', '已确认'
        REVOKED = 'revoked', '已撤销'

    source = models.ForeignKey(Entity, on_delete=models.PROTECT, related_name='merge_sources')
    target = models.ForeignKey(Entity, on_delete=models.PROTECT, related_name='merge_targets')
    evidence = models.ForeignKey(RelationEvidence, on_delete=models.PROTECT)
    content_retired_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.CONFIRMED,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
        related_name='created_entity_merges',
    )
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
        related_name='revoked_entity_merges',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(status='revoked')
                | ~models.Q(source=models.F('target')),
                name='entity_merge_distinct_ids',
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=['confirmed', 'revoked']),
                name='entity_merge_status_known',
            ),
            models.UniqueConstraint(
                fields=['source'], condition=models.Q(status='confirmed'),
                name='one_active_merge_per_source',
            ),
        ]


class GraphAuditEvent(models.Model):
    class Action(models.TextChoices):
        ALIAS_CONFIRM = 'alias_confirm', '确认别名'
        ALIAS_REJECT = 'alias_reject', '驳回别名'
        RELATION_CONFIRM = 'relation_confirm', '确认关系'
        RELATION_REJECT = 'relation_reject', '驳回关系'
        ENTITY_MERGE = 'entity_merge', '合并实体'
        ENTITY_MERGE_REVOKE = 'entity_merge_revoke', '撤销实体合并'
        CANDIDATE_SUBMIT = 'candidate_submit', '提交候选'
        CANDIDATE_CONFIRM = 'candidate_confirm', '确认候选'
        CANDIDATE_REJECT = 'candidate_reject', '驳回候选'

    knowledge_base = models.ForeignKey(KnowledgeBase, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    action = models.CharField(max_length=32, choices=Action.choices)
    object_type = models.CharField(max_length=32)
    object_id = models.PositiveBigIntegerField()
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(action__in=[
                    'alias_confirm', 'alias_reject', 'relation_confirm',
                    'relation_reject', 'entity_merge', 'entity_merge_revoke',
                    'candidate_submit', 'candidate_confirm', 'candidate_reject',
                ]),
                name='graph_audit_action_known',
            ),
        ]


class GraphCandidate(models.Model):
    knowledge_base = models.ForeignKey(KnowledgeBase, on_delete=models.PROTECT)
    chunk = models.ForeignKey('ingestion.ContentChunk', on_delete=models.PROTECT)
    parse_artifact = models.ForeignKey('ingestion.ParseArtifact', on_delete=models.PROTECT)
    kind = models.CharField(max_length=16, choices=[('entity', '实体'), ('alias', '别名'), ('relation', '关系')])
    payload = models.JSONField()
    evidence_quote = models.TextField()
    rationale = models.CharField(max_length=2000)
    confidence = models.FloatField(null=True, blank=True)
    source_sha256 = models.CharField(max_length=64)
    evidence_sha256 = models.CharField(max_length=64)
    evidence_text = models.TextField()
    source_locator = models.JSONField()
    source_spans = models.JSONField(default=list)
    table_snapshot = models.JSONField(default=dict)
    parser_version = models.CharField(max_length=64)
    policy_version = models.PositiveBigIntegerField()
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='submitted_graph_candidates')
    submission_key = models.UUIDField()
    status = models.CharField(max_length=16, choices=ReviewStatus.choices, default=ReviewStatus.CANDIDATE)
    revision = models.PositiveBigIntegerField(default=1)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name='reviewed_graph_candidates')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_notes = models.CharField(max_length=500, blank=True)
    content_retired_at = models.DateTimeField(null=True, blank=True)
    created_entity = models.OneToOneField(Entity, null=True, blank=True, on_delete=models.PROTECT, related_name='candidate_origin')
    created_alias = models.OneToOneField(Alias, null=True, blank=True, on_delete=models.PROTECT, related_name='candidate_origin')
    created_relation = models.OneToOneField(RelationEvidence, null=True, blank=True, on_delete=models.PROTECT, related_name='candidate_origin')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['submitted_by', 'submission_key'], name='graph_candidate_submission_unique'),
            models.CheckConstraint(condition=models.Q(kind__in=['entity', 'alias', 'relation']), name='graph_candidate_kind_known'),
            models.CheckConstraint(condition=models.Q(status__in=ReviewStatus.values), name='graph_candidate_status_known'),
            # A missing score is an explicit unknown, never an implicit high
            # confidence.  Model supplied scores are bounded so a malformed
            # extractor cannot bypass the low-confidence review queue.
            models.CheckConstraint(
                condition=models.Q(confidence__isnull=True)
                | (models.Q(confidence__gte=0.0) & models.Q(confidence__lte=1.0)),
                name='graph_candidate_confidence_range',
            ),
        ]


class GraphRetirement(models.Model):
    """仅追加已批准清理的身份摘要，不保存或改写原图谱正文。"""
    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT, related_name='graph_retirements')
    deletion = models.ForeignKey('documents.DocumentDeletion', on_delete=models.PROTECT, related_name='graph_retirements')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='graph_retirements')
    asset_fingerprint = models.CharField(max_length=64)
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['version', 'asset_fingerprint'],
                                               name='graph_retirement_asset_unique')]

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk is not None and type(self).objects.filter(pk=self.pk).exists()):
            raise ValueError('Graph retirement records are immutable')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Graph retirement records are immutable')


class GraphExtraction(models.Model):
    """One model pass over one published parse of a version (nightly, automatic)."""

    class Status(models.TextChoices):
        RUNNING = 'running', '进行中'
        SUCCEEDED = 'succeeded', '已完成'
        FAILED = 'failed', '失败'
        SUPERSEDED = 'superseded', '已被新抽取取代'

    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT, related_name='graph_extractions')
    parse_artifact = models.ForeignKey('ingestion.ParseArtifact', on_delete=models.PROTECT,
                                       related_name='graph_extractions')
    model_profile_id = models.PositiveBigIntegerField()
    model_name = models.CharField(max_length=255)
    prompt_version = models.CharField(max_length=32)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RUNNING)
    attempts = models.PositiveSmallIntegerField(default=1)
    chunk_count = models.PositiveIntegerField(default=0)
    entity_count = models.PositiveIntegerField(default=0)
    alias_count = models.PositiveIntegerField(default=0)
    relation_count = models.PositiveIntegerField(default=0)
    dropped_count = models.PositiveIntegerField(default=0)
    usage = models.JSONField(default=dict)
    error = models.CharField(max_length=64, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['version', 'parse_artifact', 'model_profile_id', 'prompt_version'],
                                    name='graph_extraction_input_unique'),
            models.CheckConstraint(condition=models.Q(status__in=['running', 'succeeded', 'failed', 'superseded']),
                                   name='graph_extraction_status_known'),
        ]


class GraphBatchReceipt(models.Model):
    """Only validated facts of an unfinished pass. Never a source for search or graph views."""

    extraction = models.ForeignKey(GraphExtraction, on_delete=models.CASCADE, related_name='batch_receipts')
    number = models.PositiveIntegerField()
    payload = models.TextField()
    updated_at = models.DateTimeField(auto_now=True, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['extraction', 'number'], name='graph_extraction_batch_unique'),
        ]


class GraphLinking(models.Model):
    """One nightly pass of the 'graph' model merging duplicate entities."""

    class Status(models.TextChoices):
        RUNNING = 'running', '进行中'
        SUCCEEDED = 'succeeded', '已完成'
        FAILED = 'failed', '失败'

    model_profile_id = models.PositiveBigIntegerField()
    model_name = models.CharField(max_length=255)
    prompt_version = models.CharField(max_length=32)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RUNNING)
    merged_count = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=64, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)
