"""Owner cleanup of every known index generation of a withdrawn version."""
from django.db import transaction
from documents.models import DocumentVersion
from .milvus_backend import MilvusIndex, MilvusIndexError
from .models import IndexedChunk, IndexGeneration


def milvus_version_purge_plan(version):
    """Capture even retired projections that no longer have SQL chunk membership."""
    generations = IndexGeneration.objects.filter(
        knowledge_base_id=version.document.knowledge_base_id,
        index_backend=IndexGeneration.Backend.MILVUS).order_by('pk')
    return [[pk, created_at.isoformat()] for pk, created_at in generations.values_list('pk', 'created_at')]


def purge_milvus_version(version, plan, *, recheck):
    if (not isinstance(plan, list)
            or any(not isinstance(item, list) or len(item) != 2 or type(item[0]) is not int
                   or item[0] < 1 or not isinstance(item[1], str) for item in plan)):
        raise MilvusIndexError('milvus_deletion_scope_invalid')
    planned_ids = {item[0] for item in plan}
    generations = list(IndexGeneration.objects.filter(
        pk__in=planned_ids, knowledge_base_id=version.document.knowledge_base_id,
        index_backend=IndexGeneration.Backend.MILVUS).order_by('pk'))
    if [[item.pk, item.created_at.isoformat()] for item in generations] != plan:
        raise MilvusIndexError('milvus_deletion_scope_changed')
    for generation in generations:
        recheck()
        MilvusIndex(generation).delete_version(version.pk)


def purge_version_projection(version_id):
    if not transaction.get_connection().in_atomic_block or not DocumentVersion.objects.filter(
            pk=version_id, status='withdrawn', deletion_request__status='pending').exists():
        raise ValueError('Core purge requires authorized withdrawn source')
    generations = list(IndexedChunk.objects.filter(chunk__version_id=version_id).values_list('generation_id', flat=True).distinct())
    IndexedChunk.objects.filter(chunk__version_id=version_id).delete()
    for generation_id in generations:
        entries = IndexedChunk.objects.filter(generation_id=generation_id)
        IndexGeneration.objects.filter(pk=generation_id).update(
            chunk_count=entries.count(), document_count=entries.values('chunk__version__document_id').distinct().count())
