"""Embedding warm-up on the existing Celery runtime, right after a parse completes."""
from celery import shared_task

TIME_LIMIT_SECONDS = 2 * 3600


@shared_task(name='retrieval.warm_embeddings', ignore_result=True, acks_late=False,
             soft_time_limit=TIME_LIMIT_SECONDS - 60, time_limit=TIME_LIMIT_SECONDS)
def warm_embeddings(artifact_id):
    from ingestion.models import ContentChunk
    from .embedding_cache import warm_chunks
    return warm_chunks(list(ContentChunk.objects.filter(parse_artifact_id=artifact_id)
                            .values_list('pk', flat=True)))
