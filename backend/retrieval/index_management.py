"""Authorized explicit rebuild, with optimistic generation and model binding checks."""
from time import monotonic

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q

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
    try:
        validate_generation_configuration(generation)
        configuration = generation.embedding_configuration
    except (EmbeddingPipelineError, TypeError) as error:
        if generation.status == IndexGeneration.Status.ACTIVE:
            raise EmbeddingPipelineError('embedding_rebuild_required') from error
        # Preserve the lifecycle of a retired attempt, never its invalid metadata.
        configuration = None
    stale = configuration is None
    configuration = configuration or {}
    return {'id': generation.pk, 'generation': generation.generation,
            'status': generation.status, 'index_backend': generation.index_backend,
            'embedding_version': '' if stale else generation.embedding_version,
            'embedding_dimension': 0 if stale else generation.embedding_dimension,
            'model': configuration.get('model', ''), 'profile_id': configuration.get('profile_id'),
            'binding_revision': configuration.get('binding_revision', 0),
            'chunk_count': generation.chunk_count, 'error': 'embedding_rebuild_required' if stale else generation.error}


def _writer_configuration():
    try:
        return index_embedding_configuration(for_write=True)
    except (ValueError, TypeError) as error:
        raise EmbeddingPipelineError('Index writer unavailable') from error


def index_status(user, library_id):
    _library(user, library_id)
    snapshot, version = _writer_configuration()
    # Read the latest attempt and every searchable generation together. A
    # healthy writer may coexist with older, read-only generations.
    generations = IndexGeneration.objects.filter(knowledge_base_id=library_id).order_by('-generation')
    rows = list(generations.filter(
        Q(status=IndexGeneration.Status.ACTIVE) | Q(pk__in=generations.values('pk')[:1])))
    active = next((g for g in rows if g.status == IndexGeneration.Status.ACTIVE and g.write_active), None)
    try:
        states = {g.pk: _generation_status(g) for g in rows}
    except EmbeddingPipelineError:
        # The stored fingerprint alone cannot prove the active snapshot is
        # intact. Only expose the concurrency token needed for a guarded repair.
        result = {'detail': 'Internal embedding pipeline unavailable',
                  'error': 'embedding_rebuild_required', 'needs_rebuild': True,
                  'can_rebuild': bool(snapshot), 'expected_generation': active.generation if active else 0}
    else:
        result = {'knowledge_base_id': library_id, 'can_rebuild': bool(snapshot),
                  'active': states[active.pk] if active else None, 'latest': states[rows[0].pk] if rows else None,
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
    snapshot, fingerprint = _writer_configuration()
    if not snapshot:
        raise EmbeddingPipelineError('Embedding model is not configured')
    generation = start_generation(library_id, actor=user)
    if generation.embedding_version != fingerprint:
        raise IndexConflict('Embedding configuration changed')
    def require_rebuild_scope():
        _library(user, library_id)
        library.refresh_from_db()
        if library.policy_version != policy_version or _writer_configuration()[1] != fingerprint:
            raise IndexConflict('Index authorization or embedding configuration changed')
    build_generation(generation.pk, deadline=monotonic() + 120, execution_guard=require_rebuild_scope)
    require_rebuild_scope()
    if not publish_generation(generation.pk):
        # Keep the failed attempt and old active generation visible to managers.
        # The view translates this result into 503 after the transaction commits.
        return False, index_status(user, library_id)
    result = index_status(user, library_id)
    if result.get('error'):
        raise EmbeddingPipelineError('Index failed validation after publication')
    return True, result
