"""Frozen query scope and shared standard proofs for every conversation exit."""
from time import monotonic

from django.db import DatabaseError

from documents.standard_governance import _code
from knowledge_bases.services import visible_projects
from .automatic_scope import run_library_ids


def freeze_applicability_context(user, context):
    if context is None or context == {}:
        return {}
    if (not isinstance(context, dict) or set(context) != {
            'applicable_project_id', 'region_code', 'purpose_code'}
            or type(context['applicable_project_id']) is not int or context['applicable_project_id'] < 1):
        raise ValueError('An explicit project, region and purpose are required')
    _code(context['region_code'])
    _code(context['purpose_code'])
    if not visible_projects(user, 'read').filter(pk=context['applicable_project_id']).exists():
        raise PermissionError('Project is not available')
    return dict(context)


def resolve_source_contexts(user, run, version_ids, *, deadline=None):
    from retrieval.services import standard_search_contexts
    context = freeze_applicability_context(user, run.applicability_context)
    return standard_search_contexts(user, version_ids,
        knowledge_base_ids=run_library_ids(run, require_selected=True),
        applicable_project_ids=[context['applicable_project_id']] if context else None,
        region_code=context.get('region_code'), purpose_code=context.get('purpose_code'),
        as_of=run.query_as_of, deadline=deadline)


def attach_source_contexts(user, run, chunks):
    sources = {source.pk: source for chunk in chunks
               for source in [chunk, *getattr(chunk, 'parent_chunks', ())]}
    current = resolve_source_contexts(user, run, {source.version_id for source in sources.values()})
    for source in sources.values():
        context = current.get(source.version_id)
        previous = getattr(source, 'standard_context', None)
        if (context is None or context['status'] == 'unavailable'
                or previous is not None and previous != context):
            raise PermissionError('Standard proof changed')
        source.standard_context = context


def standard_sources_current(user, run, version_ids, *, deadline=None):
    from retrieval.services import StandardScopeIncomplete
    try:
        expected = run.standard_source_contexts
        if not isinstance(expected, dict):
            return False
        deadline = deadline or monotonic() + 1
        if (expected == {} and run.applicability_context == {}
                and isinstance(version_ids, (list, tuple, set)) and bool(version_ids)
                and all(type(value) is int and value > 0 for value in version_ids)):
            # Prove the ordinary-document case in one fresh query. Historical
            # governance also excludes this path: clearing a classification
            # must never erase an existing standard decision.
            from django.conf import settings
            from django.db.models import Exists, OuterRef
            from documents.models import DocumentVersion, StandardGovernanceRevision
            from documents.standard_governance import _query_moment
            from documents.workspace import visible_file_versions
            if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
                _query_moment(run.query_as_of)
                requested = set(version_ids)
                if monotonic() >= deadline:
                    raise DatabaseError('Authorization check expired')
                ordinary = DocumentVersion.objects.filter(
                    pk__in=requested, status='searchable', deletion_request__isnull=True,
                    document__knowledge_base_id__in=run_library_ids(run, require_selected=True),
                    standard_number='', document__standard_number='',
                ).filter(pk__in=visible_file_versions(user, purpose='qa').values('pk')).filter(
                    ~Exists(StandardGovernanceRevision.objects.filter(version_id=OuterRef('pk'))))
                current_ids = set(ordinary.values_list('pk', flat=True))
                if monotonic() >= deadline:
                    raise DatabaseError('Authorization check expired')
                if current_ids == requested:
                    return True
        current = resolve_source_contexts(user, run, version_ids, deadline=deadline)
        bound = {}
        for version_id in version_ids:
            context = current.get(version_id)
            if context is None or context['status'] == 'unavailable':
                return False
            key = str(version_id)
            # Ungoverned historical runs have no invented approval. Ordinary
            # sources keep their old behavior; controlled sources need proof.
            if context.get('binding') is not None or key in expected:
                bound[key] = context
        return bound == expected
    except (PermissionError, ValueError, TypeError, DatabaseError, StandardScopeIncomplete):
        return False
