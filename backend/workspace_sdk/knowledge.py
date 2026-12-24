"""The built-in RAG capability. Only the trusted host supplies identity and adapters."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field

from agent_runtime.evidence import Evidence

__all__ = ('Context', 'Evidence', 'Identity', 'Knowledge', 'context_for_run')


@dataclass(frozen=True, slots=True)
class Identity:
    user_id: int


@dataclass(frozen=True, slots=True)
class Knowledge:
    _lookup: Callable[[str], tuple[Evidence, ...]] = field(repr=False)

    def search(self, query: str) -> tuple[Evidence, ...]:
        """Search within this turn. Scope, adapters and limits are not query inputs."""
        from conversation.services import MAX_QUESTION_LENGTH
        if type(query) is not str or not query.strip() or len(query) > MAX_QUESTION_LENGTH:
            raise ValueError('Invalid knowledge query')
        return self._lookup(query)


@dataclass(frozen=True, slots=True)
class Context:
    identity: Identity
    knowledge: Knowledge


def _search_turn(actor, run, query, *, cancelled, fanout, search_record, record=None,
                 registry=(), focus_ids=None):
    """Internal retrieval shared by streaming and SDK callers.

    Both hosts check the running turn before dispatch and validate exact source
    rows afterwards. Raw chunks are retained internally for replay and ranking.
    """
    from conversation.automatic_scope import run_library_ids, run_version_ids
    if run.scope_mode != 'auto':
        raise PermissionError('Automatic scope required')
    libraries = run_library_ids(run, require_selected=True)
    if not libraries:
        return []
    versions = run_version_ids(run)
    bounds = run.scope_snapshot['bounds']
    options = {
        'limit': bounds['retrieval_limit'], 'knowledge_base_ids': libraries,
        'branch_limit': bounds['branch_limit'], 'max_parallel': bounds['fanout_workers'],
        'total_timeout_seconds': bounds['fanout_timeout_seconds'],
        'branch_timeout_seconds': bounds['branch_timeout_seconds'],
        'rerank_limit': bounds.get('rerank_limit', 140), 'cancelled': cancelled, 'as_of': run.query_as_of,
    }
    if versions is not None:
        options['version_ids'] = versions
    if focus_ids is not None:
        options['document_focus_ids'] = focus_ids
    if context := run.applicability_context:
        options.update(applicable_project_ids=[context['applicable_project_id']],
                       region_code=context['region_code'], purpose_code=context['purpose_code'])
    result = (search_record(actor, record, registry, fanout, **options)
              if record else fanout(actor, query, **options))
    if (not result['complete'] or result['failed_branches']
            or result['authorized_knowledge_base_ids'] != libraries):
        raise RuntimeError('retrieval_incomplete')
    return result['results']


def context_for_run(actor, run_id: int, execution_generation: int) -> Context:
    """Bind a server-authenticated actor to one selected, actively executing turn."""
    context, _ = _bind_context(actor, run_id, execution_generation)
    return context


def current_sources(actor, chunks, libraries, *, version_ids):
    """One source projection for web and Python. Never trust adapter text or locators."""
    from conversation import services
    proofs = {}
    for hit in chunks:
        proof = getattr(hit, 'replay_index', {})
        if proofs.setdefault(hit.pk, proof) != proof:
            raise PermissionError('Conflicting evidence proofs')
    rows = services._workspace_chunks(actor, chunks, libraries, version_ids=version_ids)
    if len(rows) != len(chunks):
        raise PermissionError('Evidence unavailable')
    return rows


def merge_document_sources(first, extra, *, required_versions, limit):
    """Retain the best hit per selected version, then fill remaining slots in rank order."""
    wanted = set(required_versions)
    if not wanted or type(limit) is not int or limit < len(wanted):
        raise ValueError('Invalid document coverage budget')
    seen, best = {}, {}
    for chunk in [*first, *extra]:
        if chunk.version_id not in wanted:
            raise PermissionError('Evidence outside selected versions')
        previous = seen.setdefault(chunk.pk, chunk)
        if (previous.version_id != chunk.version_id or previous.text != chunk.text
                or getattr(previous, 'replay_index', None) != getattr(chunk, 'replay_index', None)):
            raise PermissionError('Conflicting evidence')
        best.setdefault(chunk.version_id, chunk.pk)
    keep = set(best.values())
    for pk in seen:
        if len(keep) == limit:
            break
        keep.add(pk)
    return [chunk for pk, chunk in seen.items() if pk in keep]


def _bind_context(actor, run_id: int, execution_generation: int, *, observe=None):
    """Let the trusted workspace retain a delivery check, never an agent-supplied proof."""
    from conversation import services
    from conversation.execution import stream_active
    from documents.read_binding import bind_document_reads
    from retrieval.models import IndexGeneration

    if type(execution_generation) is not int or execution_generation < 1:
        raise PermissionError('Run unavailable')

    def current():
        run = services.run_status(actor, run_id)
        if (run.scope_mode != 'auto' or run.scope_snapshot['state'] != 'selected'
                or run.concurrency_generation != execution_generation or not stream_active(run)):
            raise PermissionError('Run unavailable')
        return run

    bound = current()
    identity = Identity(actor.pk)

    def bound_run():
        run = current()
        if actor.pk != identity.user_id or run.scope_snapshot != bound.scope_snapshot:
            raise PermissionError('Run unavailable')
        return run

    def active_generations(chunks, libraries):
        generations = {proof['generation_id'] for chunk in chunks
                       if 'generation_id' in (proof := getattr(chunk, 'replay_index', {}))}
        return not generations or IndexGeneration.objects.filter(
            pk__in=generations, knowledge_base_id__in=libraries,
            status=IndexGeneration.Status.ACTIVE).count() == len(generations)

    def project(run, chunks):
        libraries = services.run_library_ids(run, require_selected=True)
        versions = services.run_version_ids(run)
        with bind_document_reads(actor):
            rows = current_sources(actor, chunks, libraries, version_ids=versions)
            services.attach_source_contexts(actor, run, rows)
            result = tuple(Evidence(text=row.text, **deepcopy(services._citation(row))) for row in rows)
        if (not services._run_is_running(actor, run_id, libraries, chunks=chunks,
                                         execution_generation=execution_generation)
                or not stream_active(run)):
            raise PermissionError('Evidence unavailable')
        # A replaced generation can retain the exact same source and projection.
        # Only fresh SDK hits need this fence. Partial releases may legitimately
        # keep more than one active reader, including non-writing generations.
        if not active_generations(chunks, libraries):
            raise PermissionError('Evidence unavailable')
        return result, rows

    def revalidate(rows):
        # The host gate locks the turn and checks current grants, versions,
        # original/parent fingerprints and the index projection in one read.
        libraries = services.run_library_ids(bound, require_selected=True)
        result = []

        def exact_projection(run, current):
            if (actor.pk != identity.user_id or run.scope_mode != 'auto'
                    or run.scope_snapshot != bound.scope_snapshot or not stream_active(run)):
                return False
            ordered = [current[row.pk] for row in rows]
            # Each parent's frozen standard context must still be applicable.
            services.attach_source_contexts(actor, run, list(current.values()))
            result.extend(Evidence(text=row.text, **deepcopy(services._citation(row))) for row in ordered)
            return active_generations(rows, libraries) and stream_active(run)

        if not services._run_is_running(actor, run_id, libraries, chunks=rows,
                execution_generation=execution_generation, verify_projection=exact_projection):
            raise PermissionError('Evidence unavailable')
        return tuple(result)

    def lookup(query):
        run = bound_run()
        libraries = services.run_library_ids(run, require_selected=True)
        versions = services.run_version_ids(run)
        cancelled = services._RunRetrievalCancellation(actor, run_id, execution_generation, None)
        record = services.record_query(query) if libraries else None
        registry = ()
        if record:
            registry = services.current_query_registry(actor, libraries, version_ids=versions, query=record.rule)
            if services.record_workbook_version(record, registry) is None:
                record = None
        chunks = _search_turn(actor, run, query, cancelled=cancelled, fanout=services.search_fanout,
                              search_record=services.search_record, record=record, registry=registry)
        result, rows = project(run, chunks)
        if observe is not None:
            # Retain only the original server projection for this execution. A
            # later search can hit identical text from a different generation.
            for row in rows:
                if hasattr(row, 'replay_index'):
                    row.replay_index = deepcopy(row.replay_index)
            observe(query, deepcopy(result), lambda: revalidate(rows))
        return result

    return Context(identity, Knowledge(lookup)), bound_run
