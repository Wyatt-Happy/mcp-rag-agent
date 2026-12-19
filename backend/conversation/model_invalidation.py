"""Persistent dependency gates and bounded model-transition reconciliation.

The binding/availability revision is the authority. Reconciliation never waits
for a worker holding asset locks; those workers must pass the same gate before
their next output or publication transaction.
"""
from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone


def _retired_dependency(candidate, retired):
    if not isinstance(candidate, dict) or not isinstance(retired, dict):
        return False
    if retired.get('profile_id') is not None:
        if candidate.get('profile_id') != retired.get('profile_id'):
            return False
        revision = 'availability_revision' if 'availability_revision' in retired else 'binding_revision'
        return revision not in retired or candidate.get(revision, 0) == retired[revision]
    return (candidate.get('profile_id') is None
            and all(candidate.get(key) == retired.get(key) for key in (
                'provider', 'endpoint', 'model', 'binding_revision')))


def _nonblocking(query):
    if connection.features.has_select_for_update_skip_locked:
        return query.select_for_update(skip_locked=True)
    return query.select_for_update()


def _dependency_filter(prefix, retired):
    if retired.get('profile_id') is not None:
        query = Q(**{prefix + '__profile_id': retired['profile_id']})
        revision = 'availability_revision' if 'availability_revision' in retired else 'binding_revision'
        if revision in retired:
            revision_query = Q(**{prefix + '__' + revision: retired[revision]})
            if retired[revision] == 0:
                revision_query |= Q(**{prefix + '__' + revision + '__isnull': True})
            query &= revision_query
        return query
    return Q(**{prefix + '__' + key: retired.get(key) for key in (
        'provider', 'endpoint', 'model', 'binding_revision')})


def invalidate_configuration_dependents(snapshot, purpose):
    """Called only by the admitted gateway transition inside its transaction."""
    from model_gateway.models import ModelDependencyInvalidation
    if not transaction.get_connection().in_atomic_block:
        raise ValueError('Model invalidation requires a transaction')
    # Persist only the dependency selector, never credentials or key material.
    retired = ({key: snapshot[key] for key in ('profile_id', 'availability_revision', 'binding_revision')
                if key in snapshot} if snapshot.get('profile_id') is not None else {
        key: snapshot.get(key) for key in ('provider', 'endpoint', 'model', 'binding_revision')})
    work = ModelDependencyInvalidation.objects.create(purpose=purpose, retired=retired)
    _advance_invalidation(work, limit=200)


def _advance_invalidation(work, *, limit):
    from .models import ConversationRun
    from .services import _cancel_locked_run
    from documents.models import UploadSession
    from documents.model_dependencies import interrupt_upload_locked
    from retrieval.models import IndexGeneration
    snapshot, purpose = work.retired, work.purpose
    remaining = False
    if purpose == 'chat':
        # Match before bounding: unrelated active runs never occupy this batch.
        runs = _nonblocking(ConversationRun.objects.filter(
            _dependency_filter('model_configuration', snapshot),
            status__in=('queued', 'running', 'awaiting_input'), pk__gt=work.after_run_id).order_by('pk'))[:limit]
        runs = list(runs)
        for run in runs:
            _cancel_locked_run(run, reason='model_changed', defer_quota=True)
            work.after_run_id = run.pk
        remaining |= len(runs) == limit
    if purpose == 'embedding':
        generations = list(_nonblocking(IndexGeneration.objects.filter(
            Q(embedding_configuration={}) | _dependency_filter('embedding_configuration', snapshot),
            status__in=('active', 'building'), pk__gt=work.after_generation_id).order_by('pk'))[:limit])
        for generation in generations:
            if (not generation.embedding_configuration
                    or _retired_dependency(generation.embedding_configuration, snapshot)):
                generation.status = IndexGeneration.Status.SUPERSEDED
                generation.error = 'embedding_rebuild_required'
                generation.save(update_fields=['status', 'error'])
            work.after_generation_id = generation.pk
        remaining |= len(generations) == limit
    # An actual model-use snapshot is required; merely uploading bytes is not
    # a model dependency and does not make unrelated uploads disposable.
    sessions = list(_nonblocking(UploadSession.objects.filter(
        _dependency_filter('model_dependencies__' + purpose, snapshot),
        model_interrupted_at__isnull=True, pk__gt=work.after_upload_id).order_by('pk'))[:limit])
    for session in sessions:
        dependency = session.model_dependencies.get(purpose) if isinstance(session.model_dependencies, dict) else None
        if _retired_dependency(dependency, snapshot):
            interrupt_upload_locked(session)
        work.after_upload_id = session.pk
    remaining |= len(sessions) == limit
    if not remaining:
        # A skipped locked row must not be lost behind a cursor. Restart until
        # the persistent source confirms no remaining unfinished dependents.
        has_runs = purpose == 'chat' and ConversationRun.objects.filter(
            _dependency_filter('model_configuration', snapshot), status__in=('queued', 'running', 'awaiting_input')).exists()
        has_generations = purpose == 'embedding' and IndexGeneration.objects.filter(
            Q(embedding_configuration={}) | _dependency_filter('embedding_configuration', snapshot),
            status__in=('active', 'building')).exists()
        has_uploads = UploadSession.objects.filter(
            _dependency_filter('model_dependencies__' + purpose, snapshot), model_interrupted_at__isnull=True
        ).exclude(completed_version__status='searchable').exists()
        if has_runs or has_generations or has_uploads:
            work.after_run_id = work.after_generation_id = work.after_upload_id = 0
        else:
            work.completed_at = timezone.now()
    work.save(update_fields=['after_run_id', 'after_generation_id', 'after_upload_id', 'completed_at'])


def reconcile_model_changed_runs(*, limit=100):
    """Advance persisted switch work via the existing quota maintenance entry."""
    from model_gateway.models import ModelDependencyInvalidation
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError('Invalid model reconciliation bound')
    with transaction.atomic():
        work = _nonblocking(ModelDependencyInvalidation.objects.filter(
            completed_at__isnull=True).order_by('pk')).first()
        if work is None:
            return 0
        _advance_invalidation(work, limit=limit)
        return 1
