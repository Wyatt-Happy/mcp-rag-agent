"""Authorized explicit rebuild, with optimistic generation and model binding checks."""
from time import monotonic

from django.contrib.auth import get_user_model
from django.db import transaction

from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import visible_to
from .embedding_pipeline import (EmbeddingPipelineError, index_embedding_configuration,
                                 validate_generation_configuration)
from .models import IndexGeneration


class IndexConflict(ValueError):
    pass


def _library(user, library_id):
    if type(library_id) is not int or library_id < 1:
        raise ValueError('Invalid knowledge base')
    library = visible_to(user, 'manage').filter(pk=library_id).first()
    if library is None:
        raise PermissionError('Index not found')
    return library


def _generation_status(generation):
    if generation is None:
        return None
    stale = False
    try:
        validate_generation_configuration(generation)
    except EmbeddingPipelineError:
        stale = True
    configuration = generation.embedding_configuration if isinstance(generation.embedding_configuration, dict) else {}
    return {'id': generation.pk, 'generation': generation.generation,
            'status': 'rebuild_required' if stale else generation.status,
            'index_backend': generation.index_backend,
            'embedding_version': generation.embedding_version, 'embedding_dimension': generation.embedding_dimension,
            'model': configuration.get('model', ''), 'profile_id': configuration.get('profile_id'),
            'binding_revision': configuration.get('binding_revision', 0),
            'chunk_count': generation.chunk_count, 'error': 'embedding_rebuild_required' if stale else generation.error}


def index_status(user, library_id):
    _library(user, library_id)
    snapshot, version = index_embedding_configuration(for_write=True)
    generations = IndexGeneration.objects.filter(knowledge_base_id=library_id)
    active = generations.filter(status='active', write_active=True).first()
    result = {'knowledge_base_id': library_id, 'can_rebuild': bool(snapshot),
              'active': _generation_status(active), 'latest': _generation_status(generations.order_by('-generation').first()),
              'needs_rebuild': bool(snapshot) and (active is None or active.embedding_version != version)}
    _library(user, library_id)
    return result


@transaction.atomic
def rebuild_index(user, library_id, expected_generation):
    from .services import start_generation, build_generation, publish_generation
    if type(expected_generation) is not int or expected_generation < 0:
        raise ValueError('Invalid expected index generation')
    get_user_model().objects.select_for_update().get(pk=user.pk)
    _library(user, library_id)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    policy_version = library.policy_version
    active = IndexGeneration.objects.filter(knowledge_base=library, status='active', write_active=True).first()
    if (active.generation if active else 0) != expected_generation:
        raise IndexConflict('Index generation changed')
    snapshot, fingerprint = index_embedding_configuration(for_write=True)
    if not snapshot:
        raise EmbeddingPipelineError('Embedding model is not configured')
    generation = start_generation(library_id, actor=user)
    if generation.embedding_version != fingerprint:
        raise IndexConflict('Embedding configuration changed')
    def require_rebuild_scope():
        _library(user, library_id)
        library.refresh_from_db()
        if library.policy_version != policy_version or index_embedding_configuration(for_write=True)[1] != fingerprint:
            raise IndexConflict('Index authorization or embedding configuration changed')
    build_generation(generation.pk, deadline=monotonic() + 120, execution_guard=require_rebuild_scope)
    require_rebuild_scope()
    if not publish_generation(generation.pk):
        # Keep the failed attempt and old active generation visible to managers.
        # The view translates this result into 503 after the transaction commits.
        return False, index_status(user, library_id)
    return True, index_status(user, library_id)
