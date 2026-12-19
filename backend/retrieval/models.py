import hashlib

from django.conf import settings
from django.db import models

from ingestion.models import ContentChunk
from knowledge_bases.models import KnowledgeBase


class IndexGeneration(models.Model):
    class Backend(models.TextChoices):
        # Persisted identity for historical generations and audit.
        ZVEC = 'zvec', 'Zvec'
        MILVUS = 'milvus', 'Milvus'

    class Status(models.TextChoices):
        BUILDING = 'building', '构建中'
        ACTIVE = 'active', '已发布'
        FAILED = 'failed', '失败'
        SUPERSEDED = 'superseded', '已替代'

    knowledge_base = models.ForeignKey(KnowledgeBase, on_delete=models.PROTECT)
    generation = models.PositiveIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.BUILDING)
    write_active = models.BooleanField(default=True)
    index_backend = models.CharField(max_length=8, choices=Backend.choices, default=Backend.MILVUS)
    parser_version = models.CharField(max_length=64, blank=True, default='')
    embedding_version = models.CharField(max_length=64, blank=True, default='')
    embedding_configuration = models.JSONField(default=dict)
    embedding_dimension = models.PositiveIntegerField(default=0)
    reranker_version = models.CharField(max_length=64, blank=True, default='')
    context_version = models.CharField(max_length=64, blank=True, default='')
    context_template_version = models.CharField(max_length=64, blank=True, default='')
    document_count = models.PositiveIntegerField(default=0)
    chunk_count = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=128, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    build_started_at = models.DateTimeField(null=True, blank=True)
    build_finished_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['knowledge_base', 'generation'], name='index_generation_unique'),
            models.UniqueConstraint(
                fields=['knowledge_base'],
                condition=models.Q(status='active', write_active=True),
                name='index_generation_one_active_writer'),
            models.CheckConstraint(
                condition=models.Q(status__in=['building', 'active', 'failed', 'superseded']),
                name='index_generation_status_known'),
            models.CheckConstraint(
                condition=models.Q(index_backend__in=['zvec', 'milvus']),
                name='index_generation_backend_known'),
        ]


class IndexedChunk(models.Model):
    """可重建的索引投影；原始 ContentChunk 仍是证据真值。"""

    generation = models.ForeignKey(IndexGeneration, on_delete=models.PROTECT,
                                   related_name='entries')
    chunk = models.ForeignKey(ContentChunk, on_delete=models.PROTECT)
    search_text = models.TextField()
    context_text = models.TextField(blank=True, default='')
    context_source_ids = models.JSONField(default=list)
    context_metadata = models.JSONField(default=dict)
    embedding = models.JSONField(default=list)
    metadata = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['generation', 'chunk'], name='indexed_chunk_generation_unique')]


class EmbeddingCache(models.Model):
    """Document vectors by embedding fingerprint and search text; only speeds up rebuilds, never an index."""

    embedding_version = models.CharField(max_length=64)
    text_sha256 = models.CharField(max_length=64)
    vector = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['embedding_version', 'text_sha256'], name='embedding_cache_unique')]

    @staticmethod
    def digest(text):
        return hashlib.sha256(text.encode('utf-8')).hexdigest()


class WebSearchPolicy(models.Model):
    """Single row: whether the model may search the web through the self-hosted SearXNG."""

    enabled = models.BooleanField(default=False)
    revision = models.PositiveIntegerField(default=0)
    reason = models.CharField(max_length=500, blank=True, default='')
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name='web_search_policies')
    updated_at = models.DateTimeField(null=True, blank=True)
