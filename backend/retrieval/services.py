"""授权过滤后的混合召回和可回滚索引代次。"""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from datetime import date, datetime
from collections import deque
from concurrent.futures import FIRST_COMPLETED, Future, wait
from itertools import islice
from threading import BoundedSemaphore, Event, Lock, Thread
from time import monotonic

from django.conf import settings
from django.db import DatabaseError, connections, transaction
from django.db.models import Exists, F, OuterRef, Prefetch, Q
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Now

from django.utils import timezone

from documents.models import DocumentVersion, StandardGovernanceRevision
from documents.read_binding import bind_read_service
from documents.standard_governance import CODE_RE, _query_moment, _standard_context, standard_applicability
from ingestion.models import ContentChunk
from knowledge_bases.services import visible_to
from knowledge_bases.models import (
    KnowledgeBase,
    OrganizationMembership,
    Project,
    ProjectMembership,
)

from .models import EmbeddingCache, IndexGeneration, IndexedChunk
from .embedding_cache import cached_vector, cached_vectors, remember
from .embedding_pipeline import (EmbeddingPipelineError, checked_vector,
                                 generation_embedder, index_embedding_configuration,
                                 validate_generation_configuration)
from .milvus_backend import MilvusIndex
from .query_focus import query_clause_numbers, query_document_focus, query_standard_identities
from .workbook_evidence import record_scope, rule_view
from .formula_evidence import (expand_formula_candidates as _with_docx_formula_groups,
    has_formula, formula_question, section_scope, source_registry, prioritize_formula_numbers)


TOKEN_RE = re.compile(r'[\u4e00-\u9fff]|[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*')
IDENTIFIER_RE = re.compile(r'(?i)\b[A-Z]{1,12}[\s_-]*\d{2,8}(?:[._/-]\d+)*\b')
# Keep numeric provenance separate from identifier provenance.  A generated
# prefix must not introduce a bare value (for example ``压力为 999``) merely
# because it has no unit or equipment-number shape.
NUMBER_RE = re.compile(
    r'(?<![\w.])[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?'
    r'(?:[eE][-+]?\d+)?%?(?![\w.])',
)
_FANOUT_SLOTS = BoundedSemaphore(settings.MCP_RAG_SEARCH_FANOUT_WORKERS)
STANDARD_SCOPE_LIMIT = 1000
_SOURCE_PARENT_DEPTH = 4
_INDEX_PROJECTION_WINDOW = 64


class StandardScopeIncomplete(RuntimeError):
    """The bounded authoritative standard scope could not be fully checked."""


def validate_standard_query_codes(region_code=None, purpose_code=None):
    for value in (region_code, purpose_code):
        if value is not None and (not isinstance(value, str) or CODE_RE.fullmatch(value) is None):
            raise ValueError('Invalid standard query code')


def _tokens(value):
    return [item.lower() for item in TOKEN_RE.findall(value or '')]


def normalize_identifier(value):
    """标准号/位号规范化，保留数字和版本分隔符。"""
    if not isinstance(value, str):
        return ''
    return re.sub(r'[\s_]+', '', value).upper().replace('－', '-')


def _safe_embedding(embedder, text):
    if not callable(embedder):
        raise EmbeddingPipelineError('Configured index embedding pipeline required')
    return _normalized_embedding(embedder(text))


def _normalized_embedding(output):
    value = list(output)
    if not value or len(value) > 4096 or any(
            type(item) not in (int, float) or not math.isfinite(item)
            for item in value):
        raise ValueError('Embedding provider returned invalid vector')
    scale = max(abs(item) for item in value)
    if not scale:
        return [0.0] * len(value)
    scaled = [float(item / scale) for item in value]
    norm = math.hypot(*scaled)
    return [item / norm for item in scaled]


def _metadata(chunk):
    version = chunk.version
    document = version.document
    values = dict(version.metadata) if isinstance(version.metadata, dict) else {}
    values.update({
        'knowledge_base_id': document.knowledge_base_id,
        'project_id': document.knowledge_base.project_id,
        'organization_id': document.knowledge_base.project.organization_id,
        'document_id': document.pk,
        'document_name': document.name,
        'version_id': version.pk,
        'version': version.version,
        'sha256': version.sha256,
        'security_level': document.knowledge_base.security_level,
        'published': document.knowledge_base.published,
        'status': version.status,
        'standard_number': version.standard_number or document.standard_number,
        'equipment_tag': version.equipment_tag or document.equipment_tag,
        'discipline': version.discipline or document.discipline,
        'content_category': version.content_category or document.content_category,
        'effective_from': version.effective_from.isoformat()
        if version.effective_from else None,
        'effective_to': version.effective_to.isoformat() if version.effective_to else None,
        'locator': chunk.locator,
    })
    project_basis = _applicable_project_ids(version)
    values['applicable_project_ids'] = (
        sorted(project_basis) if project_basis is not None else None)
    return values


def _applicable_project_ids(version):
    """Return the explicit project basis for a version, fail-closed.

    A version without the optional governance field applies only to the
    knowledge base's owning project.  Cross-project standards must opt in by
    listing positive project IDs; malformed or empty lists never broaden
    applicability.
    """
    if version.metadata is None:
        metadata = {}
    elif isinstance(version.metadata, dict):
        metadata = version.metadata
    else:
        return None
    configured = metadata.get('applicable_project_ids')
    if configured is None:
        return {version.document.knowledge_base.project_id}
    if (not isinstance(configured, list)
            or any(type(item) is not int or item < 1 for item in configured)):
        return None
    return set(configured)


def _matches_project_basis(user, version, project_ids, *, readable_version_ids=None):
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) and not (
            version.pk in readable_version_ids if readable_version_ids is not None
            else _can_read_version(user, version)):
        return False
    basis = _applicable_project_ids(version)
    if basis is None or not basis:
        return False
    targets = basis if project_ids is None else basis.intersection(project_ids)
    if not targets:
        return False
    owner_project_id = version.document.knowledge_base.project_id
    if owner_project_id in targets:
        return True
    if not getattr(user, 'is_authenticated', False):
        return False
    active = Q(expires_at__isnull=True) | Q(expires_at__gt=Now())
    roles = ('reader', 'uploader', 'reviewer', 'manager')
    # Applicability IDs may name projects outside the knowledge base's owning
    # organization.  Resolve each target's organization before applying the
    # membership/denial rules; using the owner organization here would let a
    # member of that organization read a standard explicitly scoped to an
    # unrelated project (or deny a valid member of the target organization).
    target_projects = dict(Project.objects.filter(pk__in=targets).values_list('pk', 'organization_id'))
    if not target_projects:
        return False
    target_project_ids = set(target_projects)
    target_organization_ids = set(target_projects.values())
    project_denied = set(ProjectMembership.objects.filter(
        user_id=user.pk, project_id__in=target_project_ids, denied=True,
    ).filter(active).values_list('project_id', flat=True))
    organization_denied = set(OrganizationMembership.objects.filter(
        user_id=user.pk, organization_id__in=target_organization_ids,
        denied=True,
    ).filter(active).values_list('organization_id', flat=True))
    project_allowed = set(ProjectMembership.objects.filter(
        user_id=user.pk, project_id__in=target_project_ids, role__in=roles,
        denied=False, clearance__gte=version.document.knowledge_base.security_level,
    ).filter(active).values_list('project_id', flat=True))
    organization_allowed = set(OrganizationMembership.objects.filter(
        user_id=user.pk, organization_id__in=target_organization_ids,
        role__in=roles, denied=False,
        clearance__gte=version.document.knowledge_base.security_level,
    ).filter(active).values_list('organization_id', flat=True))
    return any(
        project_id not in project_denied
        and target_projects[project_id] not in organization_denied
        and (project_id in project_allowed
             or target_projects[project_id] in organization_allowed)
        for project_id in target_project_ids
    )


def _source_parent_rows(chunks, *, staged_artifacts=()):
    """Resolve exact parents. Only prewarming can inspect a staged parse artifact."""
    parents = {}
    visited = set()
    for _ in range(_SOURCE_PARENT_DEPTH):
        keys = {(row.version_id, row.parse_artifact_id, row.parser_version, row.parent_id)
                for row in chunks if row.parent_id} - visited
        if not keys:
            break
        visited.update(keys)
        keys = list(keys)
        chunks = []
        for offset in range(0, len(keys), 256):
            groups = {}
            for version_id, artifact_id, parser, parent_id in keys[offset:offset + 256]:
                groups.setdefault((version_id, artifact_id, parser), []).append(parent_id)
            scope = Q()
            for (version_id, artifact_id, parser), parent_ids in groups.items():
                scope |= Q(version_id=version_id, parse_artifact_id=artifact_id,
                           parser_version=parser, chunk_id__in=parent_ids)
            # During reparse the staged tree is still invisible. Its entire
            # artifact will become current together. Legacy rows have no
            # artifact identity and must always use the current-only rule.
            visible = Q(is_current=True)
            if staged_artifacts:
                visible |= Q(parse_artifact_id__in=staged_artifacts)
            rows = (ContentChunk.objects.filter(scope, visible)
                    .select_related('version__document').only(
                        'version_id', 'version__document__knowledge_base_id', 'parse_artifact_id',
                        'parser_version', 'chunk_id', 'parent_id', 'text', 'locator', 'content_kind',
                        'source_spans', 'section_path', 'table_data', 'context_header').order_by('pk'))
            for row in rows:
                key = (row.version_id, row.parse_artifact_id, row.parser_version, row.chunk_id)
                if key not in parents:
                    parents[key] = row
                    chunks.append(row)
    return parents


def _parent_chain(chunk, *, max_depth=_SOURCE_PARENT_DEPTH, version_ids=None, parent_rows=None):
    """Resolve same-version parent chunks without crossing an authorization domain."""
    if version_ids is not None and chunk.version_id not in version_ids:
        return []
    parents = []
    seen = {getattr(chunk, 'chunk_id', None)}
    current = chunk
    for _ in range(max_depth):
        parent_id = getattr(current, 'parent_id', None)
        if not parent_id or parent_id in seen:
            break
        if parent_rows is None:
            parent = (ContentChunk.objects.filter(
                version_id=current.version_id, chunk_id=parent_id,
                parse_artifact_id=current.parse_artifact_id, parser_version=current.parser_version,
                is_current=True,
            ).select_related(
                'version__document__knowledge_base__project__organization',
                'version__deletion_request').first())
        else:
            parent = parent_rows.get((
                current.version_id, current.parse_artifact_id, current.parser_version, parent_id))
        if parent is None:
            break
        if parent.version.document.knowledge_base_id != chunk.version.document.knowledge_base_id:
            break
        parents.append(parent)
        seen.add(parent.chunk_id)
        current = parent
    return parents


def _source_fingerprint(chunk, *, parent_rows=None):
    """Hash the chunk and all source-backed parents used by its projection."""
    parents = _parent_chain(chunk, parent_rows=parent_rows)
    payload = {
        'text': chunk.text, 'metadata': _metadata(chunk),
        'parser_version': chunk.parser_version,
        'content_kind': chunk.content_kind, 'source_spans': chunk.source_spans,
        'section_path': chunk.section_path, 'table_data': chunk.table_data,
        'parent_id': chunk.parent_id, 'parse_artifact_id': chunk.parse_artifact_id,
        'context_header': getattr(chunk, 'context_header', ''),
        'parents': [
            {
                'pk': parent.pk, 'chunk_id': parent.chunk_id,
                'text': parent.text, 'locator': parent.locator,
                'content_kind': parent.content_kind,
                'source_spans': parent.source_spans,
                'section_path': parent.section_path,
                'table_data': parent.table_data,
                'context_header': getattr(parent, 'context_header', ''),
                'parse_artifact_id': parent.parse_artifact_id,
                'parent_id': parent.parent_id,
            }
            for parent in parents
        ],
    }
    return hashlib.sha256(json.dumps(
        payload, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode()).hexdigest()


def _deterministic_context(chunk, *, parent_rows=None):
    version = chunk.version
    document = version.document
    values = [f'文件：{document.name}', f'版本：{version.version}']
    source_ids = [f'document:{document.pk}:name', f'version:{version.pk}:version']
    standard_number = version.standard_number or document.standard_number
    if standard_number:
        values.append(f'标准编号：{standard_number}')
        source_ids.append(f'version:{version.pk}:standard_number')
    locator = chunk.locator if isinstance(chunk.locator, dict) else {}
    section_path = getattr(chunk, 'section_path', None) or locator.get('section_path')
    if isinstance(section_path, (list, tuple)) and all(
            isinstance(item, str) for item in section_path):
        clean_path = [item.strip() for item in section_path if item.strip()]
        if clean_path:
            values.append('章节：' + ' / '.join(clean_path))
            source_ids.append(f'chunk:{chunk.pk}:section_path')
    else:
        section = locator.get('section') or locator.get('heading')
        if isinstance(section, str) and section.strip():
            values.append('章节：' + section.strip())
            source_ids.append(f'chunk:{chunk.pk}:section')
    header_path = (
        locator.get('header_path') or locator.get('table_headers')
        or (chunk.table_data or {}).get('headers')
        or (chunk.table_data or {}).get('header')
    )
    if isinstance(header_path, str):
        header_path = [header_path]
    if isinstance(header_path, (list, tuple)) and all(
            isinstance(item, str) for item in header_path):
        clean_headers = [item.strip() for item in header_path if item.strip()]
        if clean_headers:
            values.append('表头：' + ' / '.join(clean_headers))
            source_ids.append(f'chunk:{chunk.pk}:table_headers')
    # Parent content is source-backed context, never a generated citation. It
    # is added only after same-version/domain checks in _parent_chain().
    for parent in reversed(_parent_chain(chunk, parent_rows=parent_rows)):
        parent_text = parent.text.strip()
        if parent_text:
            values.append('父级：' + parent_text)
            source_ids.append(f'chunk:{parent.pk}:text')
        parent_header = getattr(parent, 'context_header', '')
        if isinstance(parent_header, str) and parent_header.strip():
            values.append('父级结构上下文：' + parent_header.strip())
            source_ids.append(f'chunk:{parent.pk}:context_header')
    context_header = getattr(chunk, 'context_header', '')
    if isinstance(context_header, str) and context_header.strip():
        values.append('结构上下文：' + context_header.strip())
        source_ids.append(f'chunk:{chunk.pk}:context_header')
    return '\n'.join(values), source_ids


def _context_projection(chunk, contextualizer, *, parent_rows=None):
    deterministic, source_ids = _deterministic_context(chunk, parent_rows=parent_rows)
    metadata = {'model_context_status': 'disabled'}
    if contextualizer is None:
        return deterministic, source_ids, metadata
    if not callable(contextualizer):
        raise ValueError('Contextualizer must be callable')
    candidate = contextualizer(chunk, deterministic)
    metadata['model_context_status'] = 'rejected'
    if not isinstance(candidate, str) or not candidate.strip() or len(candidate) > 2000:
        return deterministic, source_ids, metadata
    source_text = deterministic + '\n' + chunk.text + '\n' + '\n'.join(
        parent.text for parent in _parent_chain(chunk, parent_rows=parent_rows))
    source_identifiers = set(_query_terms(source_text)[1])
    candidate_identifiers = set(_query_terms(candidate)[1])
    if not candidate_identifiers.issubset(source_identifiers):
        return deterministic, source_ids, metadata
    source_numbers = _numeric_literals(source_text)
    candidate_numbers = _numeric_literals(candidate)
    if not candidate_numbers.issubset(source_numbers):
        return deterministic, source_ids, metadata
    # Prevent a model prefix from inventing numeric/unit facts even when the
    # value is not formatted as an equipment/standard identifier.
    unit_pattern = re.compile(
        r'(?i)\b\d+(?:\.\d+)?\s*(?:mpa|kpa|pa|bar|psi|kv|v|a|℃|°c|mm|cm|m|kg|t)\b')
    source_units = {item.lower().replace(' ', '') for item in unit_pattern.findall(source_text)}
    candidate_units = {item.lower().replace(' ', '') for item in unit_pattern.findall(candidate)}
    if not candidate_units.issubset(source_units):
        return deterministic, source_ids, metadata
    metadata['model_context_status'] = 'accepted'
    return deterministic + '\n' + candidate.strip(), source_ids, metadata


def _workspace_versions(user):
    if not getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        return None
    from documents.workspace import visible_file_versions
    return visible_file_versions(user, purpose='qa')


def _can_read_version(user, version):
    versions = _workspace_versions(user)
    if versions is not None:
        return versions.filter(pk=version.pk).exists()
    return visible_to(user, 'read').filter(pk=version.document.knowledge_base_id).exists()


def _authorized_kb_ids(user, knowledge_base_ids=None, project_ids=None):
    versions = _workspace_versions(user)
    libraries = (KnowledgeBase.objects.filter(pk__in=versions.values('document__knowledge_base_id'))
                 if versions is not None else visible_to(user, 'read'))
    allowed = set(libraries.values_list('pk', flat=True))
    if knowledge_base_ids is not None:
        try:
            allowed &= {int(item) for item in knowledge_base_ids}
        except (TypeError, ValueError):
            return set()
    if project_ids is not None:
        try:
            project_values = [int(item) for item in project_ids]
        except (TypeError, ValueError):
            return set()
        allowed &= set(libraries.filter(
            project_id__in=project_values).values_list('pk', flat=True))
    return allowed


def _query_terms(query):
    terms = _tokens(query)
    identifiers = [normalize_identifier(item) for item in IDENTIFIER_RE.findall(query.upper())]
    compact = normalize_identifier(query)
    if compact and re.fullmatch(r'[A-Z]{1,12}\d{2,8}(?:[._/-]\d+)*', compact):
        identifiers.append(compact)
    return terms, sorted(set(item for item in identifiers if item))


def _numeric_literals(value):
    """Return normalized numeric literals for source-backed prefix checks."""
    normalized = unicodedata.normalize('NFKC', value or '')
    return {
        item.replace(',', '').lower()
        for item in NUMBER_RE.findall(normalized)
    }


def _expand_aliases(query, kb_ids, *, user=None, version_ids=None):
    if (not settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED or not query.strip() or not kb_ids
            or version_ids is not None and not version_ids):
        return [query]
    from knowledge_graph.expansion import expand
    return expand(query, kb_ids, versions=_workspace_versions(user), version_ids=version_ids)


def _order_graph_evidence(rows, query, user, kb_ids, version_ids, groups):
    if (not settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED or not settings.MCP_RAG_KNOWLEDGE_GRAPH_PATHS
            or len(rows) < 3 or groups or not kb_ids or not query.strip()):
        return rows
    from knowledge_graph.paths import order_originals
    return order_originals(rows, query, kb_ids, versions=_workspace_versions(user), version_ids=version_ids)


def _as_datetime(value):
    if isinstance(value, datetime):
        return timezone.make_aware(value) if timezone.is_naive(value) else value
    if isinstance(value, date):
        # Day precision means business-timezone midnight, with an exclusive end.
        return timezone.make_aware(
            datetime.combine(value, datetime.min.time()),
            timezone.get_default_timezone())
    return None


def _effective(version, as_of):
    if as_of is None:
        return True
    moment = _as_datetime(as_of)
    if moment is None:
        return False
    if version.effective_from is None:
        # 上传时间不能被推断为生效时间。
        # 普通知识类资料没有标准生效日期；日期未知的标准仍拒绝。
        return not (version.standard_number or version.document.standard_number)
    return (version.effective_from <= moment
            and (version.effective_to is None or version.effective_to > moment))


def _effective_for_context(version, as_of, context):
    """Project adoption intervals supersede an expired native interval only."""
    if context and context.get('status') == 'project_basis_only':
        return True
    return _effective(version, as_of)


def _standard_number(version):
    return normalize_identifier(version.standard_number or version.document.standard_number)


def _standard_scope_versions(user, kb_ids, standard_numbers, *, version=None):
    """Find all visible searchable revisions in a bounded authorized scope."""
    query = DocumentVersion.objects.filter(
        status=DocumentVersion.Status.SEARCHABLE,
        deletion_request__isnull=True,
        document__knowledge_base_id__in=kb_ids,
    ).select_related('document__knowledge_base__project')
    versions = _workspace_versions(user)
    if versions is not None:
        query = query.filter(pk__in=versions.values('pk'))
    if version is not None:
        query = query.filter(pk=version)
    # Standard numbers have historical spelling variants; the final normalized
    # check below prevents a database collation from widening the scope.
    rows = [row for row in query.order_by('pk')
            if _standard_number(row) in standard_numbers]
    if len(rows) > STANDARD_SCOPE_LIMIT:
        raise StandardScopeIncomplete('standard_scope_limit')
    return rows


@bind_read_service('read')
def standard_search_contexts(user, version_ids, *, knowledge_base_ids=None,
                             applicable_project_ids=None, region_code=None,
                             purpose_code=None, as_of=None, deadline=None,
                             cancelled=None):
    """Resolve authoritative standard contexts and all in-scope overlaps.

    The returned map is keyed by integer version ID.  Only source versions
    visible through the current knowledge-base/project grants participate; a
    branch or caller supplied context is never trusted as governance proof.
    """
    validate_standard_query_codes(region_code, purpose_code)
    try:
        requested = {int(item) for item in version_ids}
    except (TypeError, ValueError):
        raise ValueError('Invalid standard version scope') from None
    if any(item < 1 for item in requested):
        raise ValueError('Invalid standard version scope')
    if applicable_project_ids is not None:
        try:
            project_ids = {int(item) for item in applicable_project_ids}
        except (TypeError, ValueError):
            raise ValueError('Invalid applicability scope') from None
        if any(item < 1 for item in project_ids):
            raise ValueError('Invalid applicability scope')
    else:
        project_ids = None
    # Applicability projects are a standard's proof scope, not the owning
    # project filter for the knowledge-base read grant.  Restricting the KB
    # query by them would hide a source library whose standard is explicitly
    # adopted by another project.
    kb_ids = _authorized_kb_ids(user, knowledge_base_ids, None)
    if not kb_ids:
        return {item: {'status': 'unavailable', 'eligible_for_answer': False,
                       'project_basis_only': False, 'reason': 'scope_unavailable',
                       'binding': None, 'adoption_id': None,
                       'mandatory_rule_review_status': 'unverified',
                       'automatic_exemption_allowed': False} for item in requested}
    _check_retrieval_deadline(deadline, cancelled)
    requested_query = DocumentVersion.objects.filter(
        pk__in=requested, document__knowledge_base_id__in=kb_ids,
        status=DocumentVersion.Status.SEARCHABLE,
        deletion_request__isnull=True,
    ).select_related('document__knowledge_base').only(
        'pk', 'standard_number', 'document__standard_number', 'document__knowledge_base__project',
    ).annotate(has_standard_governance=Exists(StandardGovernanceRevision.objects.filter(
        version_id=OuterRef('pk')))).order_by('pk')
    versions = _workspace_versions(user)
    if versions is not None:
        requested_query = requested_query.filter(pk__in=versions.values('pk'))
    else:
        requested_query = requested_query.filter(
            document__knowledge_base_id__in=visible_to(user, 'read').values('pk'))
    requested_rows = list(requested_query)
    if requested_rows:
        _query_moment(as_of)
    result = {}
    numbers = set()
    resolved = {}
    for row in requested_rows:
        _check_retrieval_deadline(deadline, cancelled)
        number = _standard_number(row)
        if number:
            numbers.add(number)
        if not (row.standard_number or row.document.standard_number or row.has_standard_governance):
            # This statement checked current scope, publication, deletion and
            # absence of governance at the same snapshot for ordinary sources.
            result[row.pk] = _standard_context('normal')
            continue
        # Registered and formerly classified standards retain the original
        # approval, digest and source freshness verification.
        selected_projects = sorted(project_ids) if project_ids else [row.document.knowledge_base.project_id]
        contexts_for_row = []
        for selected_project in selected_projects:
            cache_key = (row.pk, selected_project)
            context = resolved.get(cache_key)
            if context is None:
                context = standard_applicability(
                    user, row.pk, applicable_project_id=selected_project,
                    region_code=region_code, purpose_code=purpose_code, as_of=as_of)
                resolved[cache_key] = context
            contexts_for_row.append((selected_project, context))
        owner_project = row.document.knowledge_base.project_id
        result[row.pk] = next(
            (context for project_id, context in contexts_for_row
             if project_id == owner_project and context.get('status') != 'unavailable'),
            next((context for _, context in contexts_for_row
                  if context.get('status') != 'unavailable'), contexts_for_row[0][1]))
    missing = requested.difference(result)
    for item in missing:
        result[item] = {'status': 'unavailable', 'eligible_for_answer': False,
                        'project_basis_only': False, 'reason': 'source_unavailable',
                        'binding': None, 'adoption_id': None,
                        'mandatory_rule_review_status': 'unverified',
                        'automatic_exemption_allowed': False}
    if not numbers:
        return result
    all_rows = _standard_scope_versions(user, kb_ids, numbers)
    if len(all_rows) > STANDARD_SCOPE_LIMIT:
        raise StandardScopeIncomplete('standard_scope_limit')
    # Resolve every candidate under every explicitly requested project.  The
    # default scope uses each candidate's owner project, so one project can
    # never inherit another project's adoption record.
    contexts = {}
    scope_projects = sorted(project_ids) if project_ids else None
    for row in all_rows:
        _check_retrieval_deadline(deadline, cancelled)
        candidate_projects = scope_projects or [row.document.knowledge_base.project_id]
        for project_id in candidate_projects:
            _check_retrieval_deadline(deadline, cancelled)
            cache_key = (row.pk, project_id)
            context = resolved.get(cache_key)
            if context is None:
                context = standard_applicability(
                    user, row.pk, applicable_project_id=project_id,
                    region_code=region_code, purpose_code=purpose_code, as_of=as_of)
                resolved[cache_key] = context
            if context.get('binding') is not None:
                contexts.setdefault(row.pk, []).append(context)
    # A conflict is scoped by normalized number, project, region, purpose and
    # query instant.  Do not reveal versions that the actor cannot read.
    groups = {}
    for row in all_rows:
        number = _standard_number(row)
        for context in contexts.get(row.pk, ()):
            binding = context['binding']
            key = (number, binding.get('project_id'), binding.get('region_code'),
                   binding.get('purpose_code'), binding.get('as_of'))
            groups.setdefault(key, []).append((row.pk, context))
    by_version = {}
    for values in groups.values():
        distinct = {item[0]: item[1] for item in values}
        if len(distinct) < 2:
            continue
        conflicting_ids = sorted(distinct)
        conflicting_bindings = {str(item): distinct[item]['binding'] for item in conflicting_ids}
        for item in conflicting_ids:
            original = result.get(item)
            if original is not None:
                by_version[item] = {**original,
                    'status': 'overlap_conflict', 'eligible_for_answer': False,
                    'project_basis_only': False, 'reason': 'overlapping_standard_revisions',
                    'conflicting_version_ids': conflicting_ids,
                    'conflicting_bindings': conflicting_bindings}
    for item, context in by_version.items():
        result[item] = context
    return result


def _version_scope(version_ids):
    """Freeze actual version row IDs, independently of a logical version filter."""
    if version_ids is None:
        return None
    if (not isinstance(version_ids, (list, tuple, set, frozenset))
            or any(type(item) is not int or item < 1 for item in version_ids)):
        raise ValueError('Invalid version scope')
    return frozenset(version_ids)


def source_version_prefetch(path):
    """Load the current source hierarchy and fingerprint metadata once per version."""
    return Prefetch(path, queryset=DocumentVersion.objects.select_related(
        'document__knowledge_base__project__organization'))


def _candidate_queryset(kb_ids, *, version=None, filters=None, user=None,
                        version_ids=None):
    filters = filters or {}
    # Keep version-wide ACLs in one distinct subquery. Inlining the joins
    # can repeat a workspace permission check for every paragraph in a DOCX.
    versions = DocumentVersion.objects.filter(
        document__knowledge_base_id__in=kb_ids, status=DocumentVersion.Status.SEARCHABLE,
        deletion_request__isnull=True)
    readable = _workspace_versions(user)
    if readable is not None:
        versions = versions.filter(pk__in=readable.values('pk'))
    if version_ids is not None:
        versions = versions.filter(pk__in=version_ids)
    if version is not None:
        try:
            versions = versions.filter(version=int(version))
        except (TypeError, ValueError):
            return ContentChunk.objects.none()
    if filters.get('document_id'):
        versions = versions.filter(document_id=filters['document_id'])
    return (ContentChunk.objects.filter(is_current=True,
                version_id__in=versions.order_by().values('pk').distinct())
            .exclude(content_kind='parent').prefetch_related(source_version_prefetch('version'))
            .order_by('pk'))


def _active_index_entries(kb_ids, *, chunk_ids=None, user=None, version_ids=None,
                          verify_fingerprints=True):
    active = IndexGeneration.objects.filter(
        knowledge_base_id__in=kb_ids, status=IndexGeneration.Status.ACTIVE)
    active_libraries = set(active.values_list('knowledge_base_id', flat=True))
    if not active_libraries:
        return set(), []
    query = IndexedChunk.objects.filter(
        generation_id__in=active.values('pk'),
        chunk__version__document__knowledge_base_id__in=kb_ids,
        chunk__version__status=DocumentVersion.Status.SEARCHABLE,
        chunk__version__deletion_request__isnull=True,
        chunk__is_current=True,
    )
    if chunk_ids is not None:
        query = query.filter(chunk_id__in=chunk_ids)
    if version_ids is not None:
        query = query.filter(chunk__version_id__in=version_ids)
    versions = _workspace_versions(user)
    if versions is not None:
        query = query.filter(chunk__version_id__in=versions.values('pk'))
    # The index holds the vectors. Hit proof uses index metadata for just the
    # returned chunks, so do not repeat the version's JSON in every SQL row.
    # Keep original version metadata in the separately prefetched source for
    # every fresh fingerprint check.
    entries = list(query.select_related('chunk').prefetch_related(
        'generation', source_version_prefetch('chunk__version')).defer(
            'embedding', 'metadata', 'context_text', 'context_source_ids'))
    entries = [entry for entry in entries
               if entry.generation.knowledge_base_id == entry.chunk.version.document.knowledge_base_id
               if entry.chunk.content_kind != 'parent']
    if verify_fingerprints:
        parents = _source_parent_rows(entry.chunk for entry in entries)
        entries = [entry for entry in entries
                   if entry.context_metadata.get('source_fingerprint') == _source_fingerprint(
                       entry.chunk, parent_rows=parents)]
    return active_libraries, entries


@bind_read_service('read')
def expand_parent_context(user, chunks, *, max_chars=6000, version_ids=None):
    """Resolve parent windows for already-authorized child hits.

    Parent rows stay out of the recall list; they are attached only after the
    child passed current authorization and are bounded before reranking or
    generation.  The returned mapping contains source model rows, never an
    unbound text blob.
    """
    if type(max_chars) is not int or not 0 < max_chars <= 100000:
        raise ValueError('Invalid parent context bound')
    version_ids = _version_scope(version_ids)
    if version_ids is not None and not version_ids:
        return {}
    result = {}
    chunks = list(chunks or ())
    # One current scope read per expansion: per-row scope queries dominated a
    # PostgreSQL search. Parents share their child's version (_parent_chain).
    versions = _workspace_versions(user)
    currents = {}
    if versions is not None or version_ids is not None:
        # A plugin's cached/forged model attributes cannot authorize a row.
        current_query = ContentChunk.objects.filter(
            pk__in=[getattr(chunk, 'pk', None) for chunk in chunks], is_current=True)
        if versions is not None:
            current_query = current_query.filter(version_id__in=versions.values('pk'))
        if version_ids is not None:
            current_query = current_query.filter(version_id__in=version_ids)
        # This refetch provides the relationship keys for the parent walk. The
        # parent query itself reloads every admitted source and deletion state.
        currents = {row.pk: row for row in current_query.select_related('version__document').only(
            'pk', 'chunk_id', 'parent_id', 'parse_artifact', 'parser_version',
            'version__document__knowledge_base')}
    visible_libraries = (set(visible_to(user, 'read').values_list('pk', flat=True))
                         if versions is None else None)
    pending = []
    for chunk in chunks:
        current = chunk
        if versions is not None or version_ids is not None:
            current = currents.get(getattr(chunk, 'pk', None))
            if current is None:
                continue
        kb_id = getattr(getattr(getattr(current, 'version', None), 'document', None),
                        'knowledge_base_id', None)
        if kb_id is None or (versions is None and kb_id not in visible_libraries):
            continue
        parents = []
        used = 0
        for parent in _parent_chain(current, version_ids=version_ids):
            if parent.version.status != DocumentVersion.Status.SEARCHABLE or hasattr(parent.version, 'deletion_request'):
                break
            # Never admit an oversized first parent: doing so would violate the
            # caller's bound while still presenting it to rerank/model stages.
            parent_header = getattr(parent, 'context_header', '')
            parent_size = len(parent.text) + (
                len(parent_header.strip()) if isinstance(parent_header, str) else 0)
            if used + parent_size > max_chars:
                break
            parents.append(parent)
            used += parent_size
        if parents:
            pending.append((chunk.pk, current.version_id, parents))
    # Read current scope after every parent row was selected, so a revocation
    # during expansion still removes the result.
    readable = (set(versions.filter(pk__in={version for _, version, _ in pending}).values_list('pk', flat=True))
                if versions is not None else None)
    for chunk_id, version_id, parents in pending:
        if readable is None or version_id in readable:
            result[chunk_id] = parents
    return result


def _attach_parent_context(user, chunks, *, max_chars=6000, version_ids=None):
    expanded = expand_parent_context(user, chunks, max_chars=max_chars,
                                     version_ids=version_ids)
    for chunk in chunks or ():
        parents = expanded.get(getattr(chunk, 'pk', None), [])
        chunk.parent_chunks = parents
        parts = []
        source_ids = []
        for parent in parents:
            header = getattr(parent, 'context_header', '')
            if isinstance(header, str) and header.strip():
                parts.append(header.strip())
                source_ids.append(f'chunk:{parent.pk}:context_header')
            parts.append(parent.text)
            source_ids.append(f'chunk:{parent.pk}:text')
        chunk.parent_text = '\n\n'.join(parts)
        chunk.parent_context_source_ids = source_ids
    return expanded


def _check_retrieval_deadline(deadline, cancelled):
    if (cancelled is not None and cancelled.is_set()) or (deadline is not None and monotonic() >= deadline):
        raise TimeoutError('search_deadline')


def _fts_query(terms):
    """Keep the same joined tokens as the Milvus Jieba analyzer, plus their components."""
    text = unicodedata.normalize('NFKC', ' '.join(terms))
    words = re.findall(r'[^\W_]+', text)
    # Milvus indexes e.g. A-101 and 3.25 as complete terms. Never add
    # standalone punctuation, which would match unrelated document separators.
    words.extend(re.findall(r'[A-Za-z0-9]+[.-][A-Za-z0-9]+', text))
    return ' '.join(dict.fromkeys(words))


_WRITTEN_IDENTIFIER_RE = re.compile(r'\b[A-Z]{1,12}[\s_-]*\d{2,8}(?:[._/-]\d+)*\b')


def _identifier_tokens(*values, compact=False):
    """Separator-free standard/equipment numbers, kept out of jieba splitting.

    Numbers are written with an uppercase prefix (GB 50123, A-101). Matching
    case-insensitively turned prose such as "and 30" or "part194" into IDs.
    """
    found = []
    for value in values:
        text = unicodedata.normalize('NFKC', str(value or ''))
        found.extend(_WRITTEN_IDENTIFIER_RE.findall(text))
        if compact:
            whole = normalize_identifier(text.upper())
            if re.fullmatch(r'[A-Z]{1,12}\d{2,8}(?:[._/-]\d+)*', whole):
                found.append(whole)
    return ' '.join(dict.fromkeys(re.sub(r'[^0-9A-Z]', '', normalize_identifier(item))
                                  for item in found))


def _index_projection_fields(entry, metadata):
    return {
        'generation_id': entry.generation_id,
        'knowledge_base_id': entry.generation.knowledge_base_id,
        'version_id': entry.chunk.version_id,
        'chunk_id': entry.chunk_id,
        'source_fingerprint': entry.context_metadata['source_fingerprint'],
        'projection_fingerprint': hashlib.sha256(entry.search_text.encode()).hexdigest(),
        'embedding_version': entry.generation.embedding_version,
        'content': entry.search_text,
        'identifiers': _identifier_tokens(entry.search_text, metadata.get('standard_number'),
                                          metadata.get('equipment_tag')),
    }


def _query_generation(generation, *, words, identifiers, vector, version_ids, chunk_ids,
                      focused, deadline, cancelled, alias_words=''):
    from .milvus_backend import _QUERY_BOUNDARY

    if generation.index_backend != IndexGeneration.Backend.MILVUS:
        raise EmbeddingPipelineError('index_backend_retired')
    # Recall within each explicitly named file so it gets its own candidate slots.
    version_scopes = [[version_id] for version_id in version_ids] if focused else [version_ids]
    topk = max(1, 100 // len(version_scopes))
    index = MilvusIndex(generation, deadline=deadline, cancelled=cancelled)
    hits = []
    for scope in version_scopes:
        _check_retrieval_deadline(deadline, cancelled)
        # Keep the exact indexed text, source proof and embedding query intact.
        hits.extend(index.query(words=_QUERY_BOUNDARY.join(words.split()),
                                alias_words=_QUERY_BOUNDARY.join(alias_words.split()),
                                identifiers=_QUERY_BOUNDARY.join(identifiers.split()), vector=vector,
                                version_ids=scope, chunk_ids=chunk_ids, topk=topk))
    return hits


def _matches_content_filters(metadata, filters):
    for field in ('standard_number', 'equipment_tag', 'discipline', 'content_category'):
        requested = filters.get(field)
        if requested:
            actual = metadata.get(field, '')
            if field in {'standard_number', 'equipment_tag'}:
                if normalize_identifier(actual) != normalize_identifier(requested):
                    return False
            elif str(actual).lower() != str(requested).lower():
                return False
    return True


@bind_read_service('read')
def _fresh_search_candidates(user, kb_ids, candidate_ids, *, version, filters,
                             as_of, applicable_project_ids, region_code=None,
                             purpose_code=None, index_by_chunk=None,
                             deadline=None, cancelled=None, version_ids=None):
    """Read current scope/time truth before a downstream stage sees candidates."""
    index_by_chunk = index_by_chunk or {}
    rows = list(_candidate_queryset(
        kb_ids, version=version, filters=filters, user=user,
        version_ids=version_ids).filter(pk__in=candidate_ids))
    contexts = standard_search_contexts(
        user, {row.version_id for row in rows}, knowledge_base_ids=kb_ids,
        applicable_project_ids=applicable_project_ids, region_code=region_code,
        purpose_code=purpose_code, as_of=as_of, deadline=deadline,
        cancelled=cancelled)
    accepted = {}
    current_generations = set(IndexGeneration.objects.filter(
        pk__in={entry.generation_id for entry in index_by_chunk.values()},
        status=IndexGeneration.Status.ACTIVE).values_list('pk', flat=True))
    # One current read-scope query per stage; per-row checks were N+1.
    workspace = _workspace_versions(user)
    readable = (set(workspace.filter(pk__in={row.version_id for row in rows}).values_list('pk', flat=True))
                if workspace is not None else None)
    admission = {}
    parents = _source_parent_rows(row for row in rows if row.pk in index_by_chunk)
    for row in rows:
        context = contexts.get(row.version_id)
        if row.version_id not in admission:
            admission[row.version_id] = (context is not None and context.get('status') != 'unavailable'
                and _matches_project_basis(user, row.version, applicable_project_ids, readable_version_ids=readable)
                and _effective_for_context(row.version, as_of, context)
                and _matches_content_filters(_metadata(row), filters))
        if not admission[row.version_id]:
            continue
        # Match the entry observed when scoring began. Reading a different
        # active generation here would silently rebind an old score/replay.
        entry = index_by_chunk.get(row.pk)
        if entry is not None:
            if (entry.generation_id not in current_generations
                    or entry.context_metadata.get('source_fingerprint') != _source_fingerprint(
                        row, parent_rows=parents)):
                continue
        row.standard_context = context
        accepted[row.pk] = row
    return accepted


# Keep the configured cross-encoder's CPU work bounded. The deployed service
# accepts at most 64 documents per request; larger candidate sets are sequential.
RERANK_CANDIDATES = 140
RERANK_DOCUMENT_CHARS = 4000


def _truncate_rerank_document(search_text, chunk_text, max_chars=RERANK_DOCUMENT_CHARS):
    """Keep document identity headers and child chunk text intact under max_chars.

    search_text prepends file/section/parent context ahead of chunk.text.
    Slicing from the left alone drops the actual child clause whenever parent
    context exceeds max_chars; preserve identity lines + tail chunk_text instead.
    """
    if len(search_text) <= max_chars:
        return search_text
    body = (chunk_text or '').strip()
    if not body or not search_text.endswith(body):
        return search_text[:max_chars]
    prefix = search_text[:-len(body)].rstrip('\n')
    if len(body) >= max_chars:
        return body[:max_chars]
    lines = prefix.split('\n') if prefix else []
    identity = []
    parents = []
    for line in lines:
        if line.startswith(('文件：', '版本：', '标准编号：', '章节：', '表头：', '结构上下文：')):
            identity.append(line)
        else:
            parents.append(line)
    header = '\n'.join(identity)
    # Reserve space for the verbatim child chunk first, then identity headers,
    # then as much parent context as still fits within max_chars.
    remaining = max_chars - len(body) - 1
    if remaining <= 0:
        return body[:max_chars]
    if header:
        if len(header) >= remaining:
            return header[:remaining] + '\n' + body
        remaining -= len(header) + 1
    parent_block = '\n'.join(parents)
    parts = [p for p in (header, parent_block[:remaining] if parent_block and remaining > 0 else '', body) if p]
    return '\n'.join(parts)


class _SharedQueryVectors:
    """Request-scoped single-flight cache sharing one query embedding across fanout branches."""

    def __init__(self):
        self._lock = Lock()
        self._entries = {}

    def get_or_compute(self, key, compute):
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                entry = {'event': Event(), 'vector': None, 'error': None}
                self._entries[key] = entry
                owner = True
            else:
                owner = False
        if not owner:
            entry['event'].wait()
            if entry['error'] is not None:
                raise entry['error']
            return list(entry['vector'])
        try:
            vector = compute()
            entry['vector'] = list(vector)
            return list(vector)
        except BaseException as exc:
            entry['error'] = exc
            with self._lock:
                if self._entries.get(key) is entry:
                    del self._entries[key]
            raise
        finally:
            entry['event'].set()


def _configured_reranker(*, search_text_by_chunk=None, deadline=None, cancelled=None, validate_batch=None):
    """The bound rerank model as a search reranker, or None when none is bound.

    Its failure is reported as the rerank module's own error; search never
    silently returns the unreranked order instead.
    """
    from model_gateway.configuration import (client_from_configuration, configuration_snapshot,
        assert_configuration_current, ModelConfigurationChanged)
    configuration = configuration_snapshot('rerank')
    if configuration.get('disabled') or not configuration.get('profile_id'):
        return None
    try:
        client = client_from_configuration(configuration, timeout=settings.MCP_RAG_EXECUTION_TIMEOUT_SECONDS)
    except ModelConfigurationChanged:
        raise RuntimeError('rerank_configuration_changed') from None
    search_text_by_chunk = search_text_by_chunk or {}

    def rerank(query, chunks):
        head = list(chunks[:RERANK_CANDIDATES])
        if not head:
            return list(chunks)
        # Recall and reranking must see the same source-bound document context;
        # a bare clause loses the file identity that distinguishes it from a cover.
        # The caller supplies projections only after fresh scope/fingerprint checks.
        documents = []
        for chunk in head:
            text = search_text_by_chunk.get(chunk.pk) or chunk.text.strip() or chunk.chunk_id
            # Atomic equations must not lose their denominator/conditions. The
            # same immutable projection is still used; only its slice is removed.
            documents.append(text if has_formula(chunk) else _truncate_rerank_document(
                text, chunk.text, RERANK_DOCUMENT_CHARS))
        def validate(rows, budget):
            _check_retrieval_deadline(budget, cancelled)
            try:
                assert_configuration_current(configuration, 'rerank')
            except ModelConfigurationChanged:
                raise RuntimeError('rerank_configuration_changed') from None
            if validate_batch is not None:
                validate_batch(rows)
            _check_retrieval_deadline(budget, cancelled)
        if len(documents) <= 64:
            validate(head, deadline)
            scores = client.rerank(query, documents,
                timeout=max(.001, deadline - monotonic()) if deadline is not None else None,
                cancelled=cancelled)
        else:
            # The deployed pointwise scorer accepts at most 64 pairs/request.
            # Preserve its original overall budget; batches are never parallel.
            batch_deadline = monotonic() + client.timeout
            if deadline is not None:
                batch_deadline = min(batch_deadline, deadline)
            scores = []
            for start in range(0, len(documents), 64):
                validate(head[start:start + 64], batch_deadline)
                remaining = batch_deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError('search_deadline')
                scores.extend(client.rerank(query, documents[start:start + 64],
                    timeout=remaining, cancelled=cancelled))
                _check_retrieval_deadline(batch_deadline, cancelled)
        _check_retrieval_deadline(deadline, cancelled)
        try:
            assert_configuration_current(configuration, 'rerank')
        except ModelConfigurationChanged:
            raise RuntimeError('rerank_configuration_changed') from None
        if len(scores) != len(head) or any(type(score) not in (int, float) or not math.isfinite(score) for score in scores):
            raise RuntimeError('rerank_response_invalid')
        order = sorted(range(len(head)), key=lambda index: (-scores[index], index))
        return [head[index] for index in order] + list(chunks[len(head):])
    rerank.version = str(configuration.get('model', ''))[:64]
    return rerank


def _needs_normative_role(query):
    return (re.search(r'要求|规定|原则|应|必须|不得', query)
            and not re.search(r'条文说明|解释|原理|为何|为什么', query))


def _normative_role_scope(query, permitted):
    """Use source structure for an explicit normative request, never fixed pages.

    Both a standalone commentary marker and its nearby legal-status disclaimer
    must be current readable indexed sources. Unknown structure preserves all.
    """
    if not _needs_normative_role(query):
        return set(permitted), ()
    by_artifact = {}
    for row in permitted.values():
        if row.parse_artifact_id and getattr(row, 'ordinal', None) is not None:
            by_artifact.setdefault((row.version_id, row.parse_artifact_id), []).append(row)
    keep, proofs = set(permitted), []
    for rows in by_artifact.values():
        markers = [row for row in rows if row.content_kind in {'paragraph', 'heading'}
            and re.fullmatch(r'\s*条\s*文\s*说\s*明\s*[.。．]?\s*', row.text)
            and not any(re.search(r'目录|目次|contents', part, re.I) for part in row.section_path)]
        if len(markers) != 1:
            continue
        marker = markers[0]
        disclaimers = [row for row in rows if marker.ordinal < row.ordinal <= marker.ordinal + 12
            and re.search(r'不具备与.{0,12}(?:规范正文|标准正文|正文).{0,8}(?:同等|相同).{0,8}效力', row.text)]
        if len(disclaimers) != 1:
            continue
        resets = [row for row in rows if row.ordinal > disclaimers[0].ordinal and row.content_kind == 'heading'
            and (re.fullmatch(r'\s*(?:规范|标准)?正文\s*', row.text)
                 or re.match(r'^\s*附录\s*[A-Z一二三四五六七八九十0-9]+\s*[（(]\s*规范性\s*[）)]', row.text))]
        reset = min(resets, key=lambda row: row.ordinal) if resets else None
        keep -= {row.pk for row in rows if row.ordinal >= marker.ordinal
                 and (reset is None or row.ordinal < reset.ordinal)}
        proofs.extend((marker.pk, disclaimers[0].pk))
        if reset is not None:
            proofs.append(reset.pk)
    return keep, tuple(proofs)


def _role_binding(row, index):
    return {'source_id': row.pk, 'version_id': row.version_id, 'parse_artifact_id': row.parse_artifact_id,
            'ordinal': row.ordinal, 'content_kind': row.content_kind, 'locator': row.locator,
            'source_fingerprint': _source_fingerprint(row), 'generation_id': index.generation_id}


def _validate_role_bindings(current, bindings):
    for id, bound in bindings.items():
        row = current.get(id)
        if (row is None or row.version_id != bound['version_id']
                or row.parse_artifact_id != bound['parse_artifact_id'] or row.ordinal != bound['ordinal']
                or row.content_kind != bound['content_kind'] or row.locator != bound['locator']
                or _source_fingerprint(row) != bound['source_fingerprint']):
            raise RuntimeError('retrieval_role_source_changed')


def _clause_scope(query, permitted, *, workbook_rule=False):
    """Navigate explicit original clause anchors inside each immutable source.

    A complete bounded clause can retain its formulas and conditions together.
    Missing positions never prove a continuation or erase source ambiguity.
    """
    requested = query_clause_numbers(query)
    # Too many separate targets keep the original retrieval path, never silently
    # truncate the user's later clause references to fit a structure budget.
    if not requested or len(requested) > 4:
        return set(permitted), {}, ()
    positions, by_source = {}, {}
    for row in permitted.values():
        key = (row.version_id, row.parse_artifact_id, row.ordinal)
        positions[key] = row if key not in positions else None
        by_source.setdefault(key[:2], []).append(row)
    pattern = re.compile(r'^\s*(\d{1,3}(?:\.\d{1,3}){1,5})(?![\d.])(?=\s|[\u4e00-\u9fff]|$)')
    units = re.compile(r'\s*(?:(?:[pnumkMGT]?(?:Pa|bar|m|s|g|Hz|N|J|W|V|L)|min|h|d|psi|ft|in|lb|rpm)\b'
                       r'|[℃℉°%‰]|(?:兆帕|千帕|帕|千米|厘米|毫米|米|小时|分钟|秒|千克|公斤|克|吨|天|年)'
                       r'(?=$|[\s，,。;；:：、/·]|时|的|以上|以下))', re.I)
    # Plain document parsers can retain a title and a labelled article in the
    # same paragraph. The slice is evidence in this row only, never proof of a
    # following row. General searches retain the existing structural contract.
    keep = {row.pk for row in permitted.values() if workbook_rule and row.content_kind == 'paragraph'
            and row.parse_artifact_id and rule_view(row, query, require_article=True)}
    groups, proofs = {}, keep.copy()
    for anchor in permitted.values():
        match = pattern.match(anchor.text)
        if (anchor.content_kind not in {'paragraph', 'heading'} or not match or match[1] not in requested
                or not anchor.parse_artifact_id or not anchor.section_path
                or any(re.search(r'目录|目次|contents', part, re.I) for part in anchor.section_path)
                or re.search(r'\.{2,}|…|⋯', anchor.text)
                or units.match(anchor.text[match.end():])):
            continue
        key = (anchor.version_id, anchor.parse_artifact_id, anchor.ordinal)
        if positions[key] is not anchor:
            continue
        keep.add(anchor.pk)
        proofs.add(anchor.pk)
        members, skipped, boundary = [anchor], [], None
        for offset in range(1, 257):
            following = positions.get((anchor.version_id, anchor.parse_artifact_id, anchor.ordinal + offset))
            if following is None:
                break
            following_number = (pattern.match(following.text)
                                if following.content_kind in {'paragraph', 'heading'} else None)
            if following_number and units.match(following.text[following_number.end():]):
                following_number = None
            if (following_number and not following_number[1].startswith(match[1] + '.')
                    or following.content_kind == 'heading'
                    and following.section_path != anchor.section_path
                    and not (following_number and following_number[1].startswith(match[1] + '.'))):
                boundary = following
                break
            if following.content_kind == 'page_number':
                skipped.append(following)
                continue
            if (following.content_kind in {'header', 'footer'}
                    or following.section_path != anchor.section_path
                    and not any(re.match(r'^\s*' + re.escape(match[1]) + r'(?:\.|\s|$)', part)
                                for part in following.section_path)):
                break
            members.append(following)
        if boundary is None:
            # Unknown/gapped structure is not permission to discard old body
            # recall. Preserve its source's candidate scope, excluding only
            # blocks explicitly identified as a different clause/section.
            for row in by_source[(anchor.version_id, anchor.parse_artifact_id)]:
                labels = [pattern.match(part) for part in row.section_path]
                own = pattern.match(row.text) if row.content_kind in {'paragraph', 'heading'} else None
                if own and not units.match(row.text[own.end():]):
                    labels.append(own)
                numbers = [label[1] for label in labels if label]
                if all(value == match[1] or value.startswith(match[1] + '.')
                       or match[1].startswith(value + '.') for value in numbers):
                    keep.add(row.pk)
                    row.retrieval_list_coverage = 'partial'
            anchor.retrieval_list_coverage = 'partial'
            continue
        keep.update(row.pk for row in members)
        proofs.update(row.pk for row in (anchor, boundary, *skipped))
        if (len(members) > 16 or sum(len(row.text) for row in members) > 6000
                or any(row.pk in groups for row in members)):
            for row in members:
                row.retrieval_list_coverage = 'partial'
            continue
        ids = tuple(row.pk for row in members)
        groups.update((row.pk, ids) for row in members)
    return keep, groups, tuple(sorted(proofs))


def _with_clause_groups(scored, groups, permitted, *, added=0):
    """Add source-proven clause members within the existing forty-source cap."""
    result, admitted = list(scored), {}
    present, considered = {row.pk for _, row in scored}, set()
    for score, row in scored:
        ids = groups.get(row.pk)
        if not ids or ids in considered:
            continue
        considered.add(ids)
        missing = [permitted[id] for id in ids if id not in present]
        if added + len(missing) > 40:
            row.retrieval_list_coverage = 'partial'
            continue
        result.extend([score, member] for member in missing)
        present.update(member.pk for member in missing)
        added += len(missing)
        admitted.update((id, ids) for id in ids)
    return result, admitted


def _with_formula_groups(scored, permitted, groups, *, added=0):
    """Follow an explicit numbered formula reference to its adjacent original.

    Matching numbers and contiguous source positions prove only this two-block
    relationship. Variable definitions or other neighboring text are not inferred.
    """
    positions = {}
    for row in permitted.values():
        key = (row.version_id, row.parse_artifact_id, row.ordinal)
        positions[key] = row if key not in positions else None
    reference = re.compile(r'(?:公式|式)\s*\(\s*(\d+(?:[.-]\d+)*)\s*\)')
    tag = re.compile(r'\\tag\s*\{\s*(\d+(?:[.-]\d+)*)\s*\}')
    result, admitted, proofs = list(scored), {}, set()
    present = {row.pk for _, row in scored}
    for score, intro in scored:
        if (intro.content_kind != 'paragraph' or not intro.parse_artifact_id or not intro.section_path
                or any(re.search(r'目录|目次|contents', part, re.I) for part in intro.section_path)):
            continue
        numbers = set(reference.findall(unicodedata.normalize('NFKC', intro.text)))
        if len(numbers) != 1:
            continue
        source = permitted.get(intro.pk)
        if source is None or positions.get((intro.version_id, intro.parse_artifact_id, intro.ordinal)) is not source:
            continue
        formula = positions.get((intro.version_id, intro.parse_artifact_id, intro.ordinal + 1))
        if (formula is None or formula.content_kind != 'formula' or formula.section_path != intro.section_path
                or set(tag.findall(unicodedata.normalize('NFKC', formula.text))) != numbers
                or len(intro.text) + len(formula.text) > 6000):
            continue
        ids = (intro.pk, formula.pk)
        # An existing larger clause/list group already owns its boundary. Do not
        # overwrite it with a shorter group or create overlapping atomic groups.
        if any(id in groups or id in admitted for id in ids):
            continue
        if formula.pk not in present:
            if added >= 40:
                continue
            result.append([score, formula])
            present.add(formula.pk)
            added += 1
        admitted.update((id, ids) for id in ids)
        proofs.update(ids)
    return result, admitted, tuple(sorted(proofs))


def _section_seed(chunk):
    # MinerU may emit a bilingual term label as a paragraph, followed by
    # its separate definition. This is structure navigation, not a new ranker.
    return (chunk.content_kind == 'heading' or
            chunk.content_kind == 'paragraph' and len(chunk.text) <= 160
            and re.search(r'[\u4e00-\u9fff].*\s+[A-Za-z][A-Za-z -]{3,}$', chunk.text.strip())
            and not re.search(r'[。；;:：!?！？]', chunk.text))


def _with_section_followers(scored, permitted):
    """Recall up to two source-bound body blocks following a recalled heading.

    These are independent indexed candidates, never text attached to the
    heading's citation. The caller must freshly validate every returned row.
    """
    noise = {'header', 'footer', 'page_number'}
    scored = [item for item in scored if item[1].content_kind not in noise]
    by_position = {}
    for chunk in permitted.values():
        key = (chunk.version_id, chunk.parse_artifact_id, chunk.ordinal)
        # Ambiguous source positions must not select an arbitrary continuation.
        by_position[key] = chunk if key not in by_position else None
    result, seen = [], set()
    for index, (score, chunk) in enumerate(scored):
        if chunk.pk not in seen:
            result.append([score, chunk])
            seen.add(chunk.pk)
        if index >= 10 or not _section_seed(chunk) or not chunk.parse_artifact_id or not chunk.section_path:
            continue
        for distance in (1, 2):
            following = by_position.get((chunk.version_id, chunk.parse_artifact_id,
                                         chunk.ordinal + distance))
            if (following is None or following.section_path != chunk.section_path
                    or following.content_kind in noise | {'heading'}):
                break
            if following.pk not in seen:
                result.append([score, following])
                seen.add(following.pk)
    return result


def _list_marker(text):
    match = re.match(r'^\s*(?:[(（]([a-zA-Z]|\d{1,2})[)）]|([a-zA-Z]|\d{1,2})[.)）、](?!\d))', text)
    if not match:
        # A numbered requirement list is often rendered as ``1 应…``. Decimal
        # clauses, numeric quantities and English units must not become markers.
        plain = re.match(r'^\s*(\d{1,2})\s+(?=[\u4e00-\u9fff])', text)
        return ('number', int(plain[1])) if plain else None
    marker = next(value for value in match.groups() if value is not None).lower()
    return ('number', int(marker)) if marker.isdigit() else ('letter', ord(marker) - ord('a') + 1)


def _with_list_groups(scored, permitted, *, added=0):
    """Add complete bounded enumerations, retaining each original source ID.

    Only explicit consecutive markers establish a group. Missing/ambiguous
    positions, broken sequences and oversized lists never create partial groups.
    """
    positions = {}
    for chunk in permitted.values():
        key = (chunk.version_id, chunk.parse_artifact_id, chunk.ordinal)
        positions[key] = chunk if key not in positions else None
    groups, additions, present = {}, added, {row.pk for _, row in scored}
    expanded = []
    for score, intro in scored:
        expanded.append([score, intro])
        if (intro.content_kind not in {'paragraph', 'heading'} or not intro.text.rstrip().endswith((':', '：'))
                or not intro.parse_artifact_id or not intro.section_path):
            continue
        members, chars, marker_kind, valid = [intro], len(intro.text), None, True
        for offset in range(1, 14):
            following = positions.get((intro.version_id, intro.parse_artifact_id, intro.ordinal + offset))
            if following is None:
                # Require a visible terminator; a missing last item must not
                # turn a revoked/stale list tail into a supposedly complete list.
                valid = False
                break
            if following.content_kind in {'header', 'footer', 'page_number'}:
                valid = False
                break
            boundary = (following.content_kind == 'heading'
                and not re.match(r'^\s*(?:注|注意|说明|例外|条件|前提|除|当|若)', following.text))
            boundary = boundary or bool(re.match(r'^\s*\d+(?:\.\d+)+\s+\S', following.text))
            if following.section_path != intro.section_path or following.content_kind != 'paragraph':
                valid = boundary
                break
            marker = _list_marker(following.text)
            if marker is None:
                # An unmarked paragraph may carry a trailing qualification.
                # Only a proven next heading/clause establishes a list boundary.
                valid = boundary
                break
            intro.retrieval_list_coverage = 'partial'
            if offset > 12 or marker[1] != offset or marker_kind not in (None, marker[0]):
                valid = False
                break
            marker_kind = marker[0]
            members.append(following)
            chars += len(following.text)
            if chars > 6000:
                valid = False
                break
        if not valid or len(members) < 3:
            continue
        missing = [row for row in members if row.pk not in present]
        if additions + len(missing) > 40:
            continue
        ids = tuple(row.pk for row in members)
        groups.update((row.pk, ids) for row in members)
        expanded.extend([score, row] for row in missing)
        present.update(row.pk for row in missing)
        additions += len(missing)
    seen = set()
    result = []
    for item in expanded:
        if item[1].pk not in seen:
            result.append(item)
            seen.add(item[1].pk)
    return result, groups


def _select_complete_groups(rows, limit, groups, *, seed_ids=()):
    """Greedy ranked selection; never split an admitted independent-source group."""
    by_id = {row.pk: row for row in rows}
    selected, selected_ids, considered = [], set(), set()
    for row in rows:
        if row.pk in selected_ids:
            continue
        ids = groups.get(row.pk, (row.pk,))
        if ids not in considered and len(selected) + len(ids) <= limit and all(pk in by_id for pk in ids):
            considered.add(ids)
            selected.extend(by_id[pk] for pk in ids)
            selected_ids.update(ids)
            if row.pk in groups:
                for pk in ids:
                    by_id[pk].retrieval_list_coverage = 'complete'
        elif row.pk in seed_ids and len(selected) < limit:
            considered.add(ids)
            row.retrieval_list_coverage = 'partial'
            selected.append(row)
            selected_ids.add(row.pk)
    return selected


# A complete, current ID filter still precedes every Milvus request. Avoid
# materializing thousands of source bodies just to select one eligible version.
def _compact_index_scope(user, kb_ids, generation, *, version_ids, version, filters):
    candidates = _candidate_queryset(kb_ids, version=version, filters=filters,
                                     user=user, version_ids=version_ids)
    # This path is restricted to the one selected generation in one library.
    if set(kb_ids) != {generation.knowledge_base_id}:
        return {}
    active = IndexGeneration.objects.filter(pk=generation.pk, knowledge_base_id__in=kb_ids,
                                            status=IndexGeneration.Status.ACTIVE)
    entries = candidates.filter(Exists(active), indexedchunk__generation=generation).order_by()
    return {pk: (index_id, version_id, artifact, ordinal, fingerprint)
            for pk, index_id, version_id, artifact, ordinal, fingerprint in entries.values_list(
                'pk', 'indexedchunk__pk', 'version_id', 'parse_artifact_id',
                'ordinal', KeyTextTransform('source_fingerprint', 'indexedchunk__context_metadata'))}


def _matches_scope(entry, scope, generation):
    row = entry.chunk
    return (entry.generation_id == generation.pk and scope.get(row.pk) ==
            (entry.pk, row.version_id, row.parse_artifact_id, row.ordinal,
             entry.context_metadata.get('source_fingerprint')))


def _initial_recall_entries(user, kb_ids, generations, query, *, version_ids, version,
                            filters, focused, workbook):
    # A representative is sufficient only when all pre-recall predicates are
    # version-wide. Explicit sections, clause proofs and workbook duplicate
    # detection need the full, authenticated source pool before retrieval.
    if (len(generations) == 1 and len(kb_ids) == 1 and generations[0].chunk_count > 1000
            and generations[0].index_backend == IndexGeneration.Backend.MILVUS
            and not workbook and not query_clause_numbers(query) and not formula_question(query)
            and not query_standard_identities(query)
            and (not _needs_normative_role(query) if focused else
                 query_document_focus(query, ())['mode'] == 'general')):
        generation = generations[0]
        scope = _compact_index_scope(user, kb_ids, generation, version_ids=version_ids,
                                     version=version, filters=filters)
        representatives = {}
        for pk, key in scope.items():
            version_id = key[1]
            representatives[version_id] = min(representatives.get(version_id, pk), pk)
        _, entries = _active_index_entries(kb_ids, user=user, version_ids=version_ids,
                                           chunk_ids=list(representatives.values()))
        # A stale first row must not discard other valid rows of the version.
        if (len(entries) == len(representatives)
                and all(_matches_scope(entry, scope, generation) for entry in entries)):
            return scope, entries
    _, entries = _active_index_entries(kb_ids, user=user, version_ids=version_ids,
                                       verify_fingerprints=False)
    return None, entries


def _neighbor_ids(rows, scope):
    """Only positions the regular heading, list and formula passes can visit."""
    positions = set()
    for row in rows:
        if not row.parse_artifact_id or not row.section_path or row.content_kind not in {'paragraph', 'heading'}:
            continue
        # A seed may bring in two followers; each can introduce a list of up
        # to twelve items and its terminator. A paragraph may point to a
        # formula one position later. Keep duplicates at every position so
        # the ordinary ambiguity checks can reject them.
        if _section_seed(row):
            reach = 2 + 13 + 1
        elif row.text.rstrip().endswith((':', '：')):
            reach = 13 + 1
        elif '式' in unicodedata.normalize('NFKC', row.text):
            reach = 1
        else:
            continue
        positions.update((row.version_id, row.parse_artifact_id, row.ordinal + offset)
                         for offset in range(reach + 1))
    if not positions:
        return set()
    return {pk for pk, (_, version, artifact, ordinal, _) in scope.items()
            if (version, artifact, ordinal) in positions}


def _compact_recall(user, generation, scope, entries, current, kb_ids, *, recall, refresh,
                    version, filters, deadline, cancelled):
    """Recheck the original scope after embedding; hydrate only verified hits and neighbors."""
    versions = {entry.chunk.version_id for entry in entries}
    live = _compact_index_scope(user, kb_ids, generation, version_ids=versions,
                                version=version, filters=filters)
    scope = {pk: key for pk, key in live.items() if scope.get(pk) == key}
    _check_retrieval_deadline(deadline, cancelled)

    def hydrate(ids):
        if not ids:
            return {}, {}
        _check_retrieval_deadline(deadline, cancelled)
        _, loaded = _active_index_entries(kb_ids, user=user, version_ids=versions,
                                          chunk_ids=ids, verify_fingerprints=False)
        by_id = {entry.chunk_id: entry for entry in loaded if _matches_scope(entry, scope, generation)}
        rows = refresh(user, kb_ids, by_id, index_by_chunk=by_id)
        return rows, by_id

    if scope and len(current) == len(entries):
        hits = recall(list(scope), {key[1] for key in scope.values()})
        hit_ids = {int(hit.id) for hit in hits if int(hit.id) in scope}
        rows, by_id = hydrate(hit_ids)
        # Even a short page can change the RRF winner when a stale hit
        # precedes a valid one in only one channel. Reuse the same vector
        # and deadline with the exhaustive, freshly checked filter.
        if len(rows) == len(hit_ids):
            nearby, indexes = hydrate(_neighbor_ids(rows.values(), scope) - hit_ids)
            rows.update(nearby)
            by_id.update(indexes)
            return hits, rows, by_id
    # Also handle a representative disappearing while its version still
    # contains other eligible rows. Nothing new may enter this frozen scope.
    rows, by_id = hydrate(list(scope))
    hits = recall(list(rows), {row.version_id for row in rows.values()}) if rows else []
    return hits, rows, by_id


@bind_read_service('read')
def search(user, query, limit=20, *, knowledge_base_ids=None, project_ids=None,
           standard_number=None, equipment_tag=None, discipline=None,
           content_category=None, as_of=None, version=None, embedder=None,
           reranker=None, applicable_project_ids=None, region_code=None,
           purpose_code=None, deadline=None, cancelled=None, version_ids=None,
           _candidate_only=False, _document_focus_ids=None, _workbook_record=None, _workbook_rule=False,
           _shared_query_vectors=None):
    """Query the authorized readable Milvus generations after current source filtering."""
    if (not isinstance(query, str) or not query.strip() or type(limit) is not int
            or not 0 < limit <= 100):
        return []
    if (applicable_project_ids is not None and (
            not isinstance(applicable_project_ids, (list, tuple, set))
            or any(type(item) is not int or item < 1
                   for item in applicable_project_ids))):
        return []
    version_ids = _version_scope(version_ids)
    if version_ids is not None and not version_ids:
        return []
    try:
        validate_standard_query_codes(region_code, purpose_code)
    except ValueError:
        raise
    # Default engineering queries use one current business date. Explicit
    # dates/timestamps keep their existing semantics. Non-standard knowledge
    # without an effective date remains eligible under _effective.
    if as_of is None:
        as_of = _as_datetime(timezone.localdate())
    _check_retrieval_deadline(deadline, cancelled)
    kb_ids = _authorized_kb_ids(user, knowledge_base_ids, project_ids)
    if not kb_ids:
        return []
    active_generations = list(IndexGeneration.objects.filter(
        knowledge_base_id__in=kb_ids, status='active'))
    if IndexGeneration.objects.filter(knowledge_base_id__in=kb_ids,
            error='embedding_rebuild_required').exclude(
                knowledge_base_id__in=[item.knowledge_base_id for item in active_generations]).exists():
        raise EmbeddingPipelineError('embedding_rebuild_required')
    filters = {
        'standard_number': standard_number,
        'equipment_tag': equipment_tag,
        'discipline': discipline,
        'content_category': content_category,
    }
    candidates = _candidate_queryset(kb_ids, version=version, filters=filters,
                                      user=user, version_ids=version_ids)
    if candidates.exclude(version__document__knowledge_base_id__in=[
            item.knowledge_base_id for item in active_generations]).exists():
        raise EmbeddingPipelineError('embedding_rebuild_required')
    compact, indexed = _initial_recall_entries(
        user, kb_ids, active_generations, query, version_ids=version_ids, version=version,
        filters=filters, focused=_document_focus_ids is not None,
        workbook=_workbook_record is not None or _workbook_rule)
    index_by_chunk = {entry.chunk_id: entry for entry in indexed}
    permitted = _fresh_search_candidates(user, kb_ids, list(index_by_chunk),
        version=version, filters=filters, as_of=as_of,
        applicable_project_ids=applicable_project_ids, region_code=region_code,
        purpose_code=purpose_code, index_by_chunk=index_by_chunk,
        deadline=deadline, cancelled=cancelled, version_ids=version_ids)
    if not permitted:
        return []
    if _document_focus_ids is None:
        focus = query_document_focus(query, source_registry(permitted.values()))
        focused_ids = focus['version_ids']
        query = focus['query']
    else:
        focused_ids = _version_scope(_document_focus_ids)
    if focused_ids is not None:
        version_ids = frozenset(focused_ids).intersection(version_ids if version_ids is not None else focused_ids)
        permitted = {id: row for id, row in permitted.items() if row.version_id in version_ids}
        if not permitted:
            return []
    if _workbook_record is not None:
        # Resolve duplicates across all current, fingerprint-checked rows in
        # the focused workbook before retrieval can discard a lower-ranked hit.
        permitted = record_scope(permitted, _workbook_record)
        if not permitted:
            return []
    permitted = {row.pk: row for row in section_scope(query, permitted.values())}
    role_ids, role_proofs = set(permitted), ()
    if focused_ids is not None:
        role_ids, role_proofs = _normative_role_scope(query, permitted)
    role_bindings = {id: _role_binding(permitted[id], index_by_chunk[id]) for id in role_proofs}
    permitted = {id: row for id, row in permitted.items() if id in role_ids}
    clause_ids, clause_groups, clause_proofs = _clause_scope(
        query, permitted, workbook_rule=_workbook_rule and focused_ids is not None and len(focused_ids) == 1)
    partial_clause_ids = {id for id, row in permitted.items()
                          if getattr(row, 'retrieval_list_coverage', '') == 'partial'}
    role_bindings.update((id, _role_binding(permitted[id], index_by_chunk[id])) for id in clause_proofs)
    permitted = {id: row for id, row in permitted.items() if id in clause_ids}
    def refresh_candidates(actor, libraries, ids, **options):
        requested = set(ids)
        current = _fresh_search_candidates(actor, libraries, requested | set(role_bindings), **options)
        _validate_role_bindings(current, role_bindings)
        return {id: row for id, row in current.items() if id in requested}
    if embedder is not None and any(entry.generation.embedding_configuration for entry in indexed):
        raise EmbeddingPipelineError('Managed index cannot use an unbound query embedder')
    generation_vectors = {}
    queried_generations = []
    scored = []
    identifier_matches = set()

    for generation in active_generations:
        _check_retrieval_deadline(deadline, cancelled)
        entries = [entry for entry in indexed if entry.generation_id == generation.pk
                   and entry.chunk_id in permitted]
        if not entries:
            continue
        validate_generation_configuration(generation)
        queried_generations.append(generation)
        key = (generation.embedding_version, generation.embedding_dimension)
        if key not in generation_vectors:
            def _compute_query_vector():
                provider = generation_embedder(generation, input_type='query',
                    deadline=deadline, cancelled=cancelled) if generation.embedding_configuration else embedder
                # Only the original question goes to Gemma. Graph/alias names
                # are current-scope lexical expansion inside the local engine.
                return checked_vector(_safe_embedding(provider, query), generation.embedding_dimension)

            try:
                if _shared_query_vectors is not None and generation.embedding_configuration:
                    generation_vectors[key] = _shared_query_vectors.get_or_compute(
                        (key, query), _compute_query_vector)
                else:
                    generation_vectors[key] = _compute_query_vector()
            except (ValueError, TypeError, RuntimeError):
                raise EmbeddingPipelineError('Index embedding service unavailable') from None
        validate_generation_configuration(generation)
        _check_retrieval_deadline(deadline, cancelled)
        # The embedding call may have observed a concurrent revocation. Build
        # both engine branches from the same newly authorized source IDs.
        current_kb_ids = _authorized_kb_ids(user, knowledge_base_ids, project_ids)
        current = refresh_candidates(user, current_kb_ids,
            [entry.chunk_id for entry in entries], version=version, filters=filters,
            as_of=as_of, applicable_project_ids=applicable_project_ids,
            region_code=region_code, purpose_code=purpose_code,
            index_by_chunk=index_by_chunk, deadline=deadline, cancelled=cancelled,
            version_ids=version_ids)
        requested_identifiers = set()

        def recall(ids, authorized_versions):
            _check_retrieval_deadline(deadline, cancelled)
            expanded = _expand_aliases(query, {generation.knowledge_base_id}, user=user,
                                       version_ids=authorized_versions)
            # Keep the user's terms intact. Only distinct, authorized graph
            # terms can contribute one extra lexical list to the same RRF.
            original = _fts_query([query])
            existing = set(original.casefold().split())
            additions = ' '.join(word for word in _fts_query(expanded[1:]).split()
                                 if word.casefold() not in existing)
            identifiers = _identifier_tokens(*expanded, compact=True)
            # A compact recall can be retried after an ACL or version change.
            # Only the final request for this generation can break a tie.
            requested_identifiers.clear()
            requested_identifiers.update(identifiers.split())
            return _query_generation(
                generation, words=original, alias_words=additions, identifiers=identifiers,
                vector=generation_vectors[key], version_ids=sorted(authorized_versions),
                chunk_ids=ids, focused=focused_ids is not None,
                deadline=deadline, cancelled=cancelled)

        if compact is None:
            entries = [entry for entry in entries if entry.chunk_id in current]
            if not entries:
                continue
            hits = recall([entry.chunk_id for entry in entries],
                          {entry.chunk.version_id for entry in entries})
        else:
            def refresh(actor, libraries, ids, *, index_by_chunk):
                return refresh_candidates(actor, libraries, ids, version=version, filters=filters,
                    as_of=as_of, applicable_project_ids=applicable_project_ids, region_code=region_code,
                    purpose_code=purpose_code, index_by_chunk=index_by_chunk,
                    deadline=deadline, cancelled=cancelled, version_ids=version_ids)
            hits, current, index_by_chunk = _compact_recall(
                user, generation, compact, entries, current, current_kb_ids,
                recall=recall, refresh=refresh, version=version, filters=filters,
                deadline=deadline, cancelled=cancelled)
            permitted = current
        _check_retrieval_deadline(deadline, cancelled)
        hit_rows = [(int(hit.id), hit) for hit in hits]
        index_metadata = dict(IndexedChunk.objects.filter(generation_id=generation.pk,
            chunk_id__in={chunk_id for chunk_id, _ in hit_rows if chunk_id in current})
            .values_list('chunk_id', 'metadata'))
        for chunk_id, hit in hit_rows:
            entry = index_by_chunk.get(chunk_id)
            if (chunk_id in current and entry is not None
                    and entry.generation_id == generation.pk
                    and chunk_id in index_metadata
                    and hit.fields == _index_projection_fields(entry, index_metadata[chunk_id])
                    and type(hit.score) in (int, float) and math.isfinite(hit.score)):
                scored.append([float(hit.score), current[chunk_id]])
                if requested_identifiers and not requested_identifiers.isdisjoint(hit.fields['identifiers'].split()):
                    identifier_matches.add(chunk_id)
        _check_retrieval_deadline(deadline, cancelled)
    # On an exact RRF tie a proven identifier is more useful than insertion
    # order. Only hits with matching index projections can reach this point.
    scored.sort(key=lambda item: (-item[0], item[1].pk not in identifier_matches, item[1].pk))
    scored = scored[:100]
    # Use only the already indexed/authorized source pool. The immediate fresh
    # pass below revalidates added rows before expansion or reranking sees them.
    recalled_ids = {row.pk for _, row in scored}
    scored = _with_section_followers(scored, permitted)
    scored, admitted_clauses = _with_clause_groups(scored, clause_groups, permitted,
        added=len({row.pk for _, row in scored} - recalled_ids))
    scored, list_groups = _with_list_groups(scored, permitted,
        added=len({row.pk for _, row in scored} - recalled_ids))
    # Clause groups can contain nested lists/formulas; retain their full boundary.
    list_groups.update(admitted_clauses)
    scored, formula_groups, formula_proofs = _with_formula_groups(scored, permitted, list_groups,
        added=len({row.pk for _, row in scored} - recalled_ids))
    list_groups.update(formula_groups)
    role_bindings.update((id, _role_binding(permitted[id], index_by_chunk[id])) for id in formula_proofs)
    scored, docx_groups, docx_proofs = _with_docx_formula_groups(query, scored, permitted, list_groups,
        added=len({row.pk for _, row in scored} - recalled_ids))
    list_groups.update(docx_groups)
    role_bindings.update((id, _role_binding(permitted[id], index_by_chunk[id])) for id in docx_proofs)
    partial_lists = partial_clause_ids | {row.pk for _, row in scored
        if getattr(row, 'retrieval_list_coverage', '') == 'partial'}
    kb_ids = _authorized_kb_ids(user, knowledge_base_ids, project_ids)
    fresh = refresh_candidates(user, kb_ids, [chunk.pk for _, chunk in scored],
        version=version, filters=filters, as_of=as_of, applicable_project_ids=applicable_project_ids,
        region_code=region_code, purpose_code=purpose_code, index_by_chunk=index_by_chunk,
        deadline=deadline, cancelled=cancelled, version_ids=version_ids)
    scored = [[score, fresh[chunk.pk]] for score, chunk in scored if chunk.pk in fresh]
    # Parent expansion happens after lexical/vector recall and before any
    # reranker/model sees the candidate.  Rechecks in expand_parent_context
    # keep a revoked parent out of the downstream input.
    _attach_parent_context(user, [item[1] for item in scored[:RERANK_CANDIDATES]],
                           version_ids=version_ids)
    # Expansion has its own fresh authorization check. A denial observed in
    # that window also removes the child before any external reranker sees it.
    kb_ids = _authorized_kb_ids(user, knowledge_base_ids, project_ids)
    fresh = refresh_candidates(user, kb_ids, [chunk.pk for _, chunk in scored],
        version=version, filters=filters, as_of=as_of, applicable_project_ids=applicable_project_ids,
        region_code=region_code, purpose_code=purpose_code, index_by_chunk=index_by_chunk,
        deadline=deadline, cancelled=cancelled, version_ids=version_ids)
    scored = [item for item in scored if item[1].pk in fresh]
    if reranker is None and not _candidate_only:
        def validate_rerank_batch(rows):
            batch_ids = {row.pk for row in rows}
            current = refresh_candidates(user,
                _authorized_kb_ids(user, knowledge_base_ids, project_ids), batch_ids,
                version=version, filters=filters, as_of=as_of, applicable_project_ids=applicable_project_ids,
                region_code=region_code, purpose_code=purpose_code, index_by_chunk=index_by_chunk,
                deadline=deadline, cancelled=cancelled, version_ids=version_ids)
            if set(current) != batch_ids:
                raise RuntimeError('rerank_source_changed')
        reranker = _configured_reranker(deadline=deadline, cancelled=cancelled,
            validate_batch=validate_rerank_batch, search_text_by_chunk={
            chunk.pk: index_by_chunk[chunk.pk].search_text
            for _, chunk in scored if chunk.pk in index_by_chunk})
    if reranker is not None:
        _check_retrieval_deadline(deadline, cancelled)
        if not callable(reranker):
            raise ValueError('Reranker must be callable')
        ranked = list(reranker(query, [item[1] for item in scored[:RERANK_CANDIDATES]]))
        if all(hasattr(item, 'pk') for item in ranked):
            order = {item.pk: index for index, item in enumerate(ranked)}
            scored.sort(key=lambda item: (order.get(item[1].pk, len(order)), item[1].pk))
    # A committed applicability/effective-date change during reranking must
    # remove the candidate, not merely recheck that its ID still exists.
    kb_ids = _authorized_kb_ids(user, knowledge_base_ids, project_ids)
    fresh = refresh_candidates(user, kb_ids, [chunk.pk for _, chunk in scored],
        version=version, filters=filters, as_of=as_of, applicable_project_ids=applicable_project_ids,
        region_code=region_code, purpose_code=purpose_code, index_by_chunk=index_by_chunk,
        deadline=deadline, cancelled=cancelled, version_ids=version_ids)
    scored = [[score, fresh[chunk.pk]] for score, chunk in scored if chunk.pk in fresh]
    for score, chunk in scored:
        chunk.retrieval_score = score
        chunk.retrieval_mode = 'hybrid'
        indexed_entry = index_by_chunk.get(chunk.pk)
        chunk.replay_index = _index_proof(indexed_entry, hybrid=True, embedder=embedder, reranker=reranker)
    result_limit = RERANK_CANDIDATES if _candidate_only else limit
    rows = [chunk for _, chunk in scored]
    if not _candidate_only:
        rows = _order_graph_evidence(rows, query, user, kb_ids, version_ids, list_groups)
    rows = prioritize_formula_numbers(rows, query)
    if _candidate_only and focused_ids is not None and len(focused_ids) > 1:
        rows = _balanced_document_candidates(rows, result_limit, focused_ids)
    results = _select_complete_groups(rows, result_limit, list_groups, seed_ids=recalled_ids)
    # A revocation may race the reranker; remove attached parent material and
    # the child itself if the authoritative read grant changed meanwhile.
    _attach_parent_context(user, results, version_ids=version_ids)
    kb_ids = _authorized_kb_ids(user, knowledge_base_ids, project_ids)
    fresh = refresh_candidates(user, kb_ids, [chunk.pk for chunk in results],
        version=version, filters=filters, as_of=as_of, applicable_project_ids=applicable_project_ids,
        region_code=region_code, purpose_code=purpose_code, index_by_chunk=index_by_chunk,
        deadline=deadline, cancelled=cancelled, version_ids=version_ids)
    # Filter the already-bound rows instead of replacing them here: source
    # fingerprints were rechecked, so retain parent context and score/replay.
    results = [chunk for chunk in results if chunk.pk in fresh]
    results = _select_complete_groups(results, result_limit, list_groups, seed_ids=recalled_ids)
    for chunk in results:
        if role_bindings:
            chunk.retrieval_role_proofs = role_bindings
        chunk.retrieval_seed = chunk.pk in recalled_ids
        if chunk.pk in list_groups:
            chunk.retrieval_group_ids = list_groups[chunk.pk]
        elif chunk.pk in partial_lists:
            chunk.retrieval_list_coverage = 'partial'
    for generation in queried_generations:
        validate_generation_configuration(generation)
    _check_retrieval_deadline(deadline, cancelled)
    return results


def _balanced_document_candidates(rows, limit, version_ids):
    """Bounded per-named-document recall quota, preserving each semantic ranking.

    This is candidate allocation only: irrelevant files receive no guaranteed
    final evidence slot. The configured cross-encoder still selects final facts.
    """
    branches = [deque(row for row in rows if row.version_id == id) for id in sorted(version_ids)]
    selected = []
    while len(selected) < limit and any(branches):
        for branch in branches:
            if branch and len(selected) < limit:
                selected.append(branch.popleft())
    return selected


def _rrf_fuse(branch_results, *, rank_constant=60, limit=20):
    """Fuse already ranked branch results without exposing branch contents.

    Each branch is expected to have applied its own authorization and filters.
    The caller still performs a final authorization check before returning the
    fused rows.  A chunk contributes once per branch so duplicate rows cannot
    gain score merely because a backend repeated them.
    """
    if (not isinstance(branch_results, dict) or type(rank_constant) is not int
            or rank_constant < 1 or type(limit) is not int or not 0 < limit <= RERANK_CANDIDATES):
        raise ValueError('Invalid fusion bounds')
    scores = {}
    rows = {}
    for branch_id, rows_for_branch in sorted(branch_results.items(), key=lambda item: item[0]):
        if not isinstance(rows_for_branch, (list, tuple)):
            continue
        seen = set()
        for rank, row in enumerate(rows_for_branch, 1):
            row_id = getattr(row, 'pk', None)
            if row_id is None or row_id in seen or not hasattr(row, 'version'):
                continue
            seen.add(row_id)
            rows.setdefault(row_id, row)
            scores[row_id] = scores.get(row_id, 0.0) + 1.0 / (rank_constant + rank)
    ordered = sorted(rows, key=lambda row_id: (-scores[row_id], row_id))
    return [(rows[row_id], scores[row_id]) for row_id in ordered[:limit]]


def _fanout_error_code(error):
    """Map branch failures to a bounded diagnostic code, never raw details."""
    if isinstance(error, TimeoutError):
        return 'branch_timeout'
    if isinstance(error, PermissionError):
        return 'branch_not_authorized'
    if isinstance(error, ValueError):
        return 'branch_invalid_result'
    return 'branch_failed'


def _run_search_branch(future, searcher, user, query, knowledge_base_id, options,
                       deadline, cancelled, global_slots, request_slots,
                       shared_query_vectors=None):
    """Each worker owns and closes its database connection and capacity slots."""
    try:
        if not future.set_running_or_notify_cancel():
            return
        _check_retrieval_deadline(deadline, cancelled)
        branch_options = ({**options, '_shared_query_vectors': shared_query_vectors}
                          if searcher is _search_without_rerank and shared_query_vectors is not None else options)
        rows = searcher(user, query, knowledge_base_ids=[knowledge_base_id],
                        deadline=deadline, cancelled=cancelled, **branch_options)
        _check_retrieval_deadline(deadline, cancelled)
        maximum = RERANK_CANDIDATES if searcher is _search_without_rerank else options['limit']
        if (not isinstance(rows, (list, tuple)) or len(rows) > maximum
                or any(not isinstance(row, ContentChunk) or type(row.pk) is not int or row.pk < 1 for row in rows)):
            raise ValueError('searcher_result_invalid')
        future.set_result((monotonic(), list(rows)))
    except Exception as error:
        future.set_exception(error)
    finally:
        try:
            connections.close_all()
        finally:
            request_slots.release()
            global_slots.release()


def _search_without_rerank(*args, **kwargs):
    return search(*args, **kwargs, _candidate_only=True)


def _parallel_branch_results(user, query, allowed, searchers, options, max_parallel,
                             total_timeout_seconds, branch_timeout_seconds,
                             request_cancelled=None):
    pending = deque(sorted(allowed))
    running, results, failed = {}, {}, []
    total_deadline = monotonic() + total_timeout_seconds
    global_slots = _FANOUT_SLOTS
    request_slots = BoundedSemaphore(max_parallel)
    shared_query_vectors = _SharedQueryVectors() if len(allowed) > 1 else None
    try:
        while pending or running:
            _check_retrieval_deadline(None, request_cancelled)
            while pending and len(running) < max_parallel:
                knowledge_base_id = pending.popleft()
                searcher = searchers.get(knowledge_base_id, _search_without_rerank)
                code = None
                if monotonic() >= total_deadline:
                    code = 'branch_timeout'
                elif not callable(searcher):
                    code = 'invalid_searcher'
                elif not global_slots.acquire(blocking=False):
                    code = 'branch_capacity'
                elif not request_slots.acquire(blocking=False):
                    global_slots.release()
                    code = 'branch_capacity'
                if code:
                    failed.append({'knowledge_base_id': knowledge_base_id, 'error': code})
                    continue
                deadline = min(total_deadline, monotonic() + branch_timeout_seconds)
                cancelled, future = Event(), Future()
                running[future] = (knowledge_base_id, deadline, cancelled)
                worker = Thread(target=_run_search_branch,
                    args=(future, searcher, user, query, knowledge_base_id, options,
                          deadline, cancelled, global_slots, request_slots, shared_query_vectors), daemon=True,
                    name='mra-search-branch')
                try:
                    worker.start()
                except Exception:
                    running.pop(future)
                    request_slots.release()
                    global_slots.release()
                    failed.append({'knowledge_base_id': knowledge_base_id, 'error': 'branch_failed'})
            if not running:
                break
            poll_timeout = max(0, min(item[1] for item in running.values()) - monotonic())
            if request_cancelled is not None:
                poll_timeout = min(.1, poll_timeout)
            wait(running, timeout=poll_timeout,
                 return_when=FIRST_COMPLETED)
            _check_retrieval_deadline(None, request_cancelled)
            for future, (knowledge_base_id, deadline, cancelled) in list(running.items()):
                code = None
                if future.done():
                    try:
                        completed_at, rows = future.result()
                        if completed_at <= deadline:
                            results[knowledge_base_id] = rows
                        else:
                            code = 'branch_timeout'
                    except (DatabaseError, PermissionError):
                        # An unavailable authorization truth is never optional recall.
                        raise
                    except Exception as error:
                        code = _fanout_error_code(error)
                    running.pop(future)
                elif monotonic() >= deadline:
                    cancelled.set()
                    future.cancel()
                    running.pop(future)
                    code = 'branch_timeout'
                if code:
                    failed.append({'knowledge_base_id': knowledge_base_id, 'error': code})
    finally:
        for future, (_, _, cancelled) in running.items():
            cancelled.set()
            future.cancel()
    # Uncooperative adapters may outlive a request, but retain their slots;
    # they cannot grow an unbounded queue or admit their late result.
    return results, sorted(failed, key=lambda item: item['knowledge_base_id'])


def _fanout_replay_index(original, current):
    """Carry only the same branch/source proof, never resolve a newer index."""
    if (original.version_id != current.version_id or original.chunk_id != current.chunk_id
            or original.parse_artifact_id != current.parse_artifact_id
            or original.parser_version != current.parser_version
            or _source_fingerprint(original) != _source_fingerprint(current)):
        raise ValueError('searcher_source_changed')
    proof = getattr(original, 'replay_index', None)
    if not isinstance(proof, dict):
        raise ValueError('searcher_index_proof_missing')
    if proof != {'status': 'unindexed'}:
        if (set(proof) != {'generation_id', 'generation', 'parser_version', 'embedding_version',
                           'reranker_version', 'context_version', 'projection_fingerprint'}
                or any(type(proof[key]) is not int or not 0 < proof[key] < 2**63
                       for key in ('generation_id', 'generation'))
                or any(not isinstance(proof[key], str) or len(proof[key]) > 64
                       for key in ('parser_version', 'embedding_version', 'reranker_version', 'context_version'))
                or not isinstance(proof['projection_fingerprint'], str)
                or re.fullmatch('[a-f0-9]{64}', proof['projection_fingerprint']) is None):
            raise ValueError('searcher_index_proof_invalid')
    return dict(proof)


def _index_proof(entry, *, hybrid=False, embedder=None, reranker=None):
    if entry is None:
        return {'status': 'unindexed'}
    generation = entry.generation
    return {
        'generation_id': generation.pk, 'generation': generation.generation,
        'parser_version': generation.parser_version,
        'embedding_version': (generation.embedding_version
                              if hybrid and (embedder or generation.embedding_configuration) else 'not-used'),
        'reranker_version': getattr(reranker, 'version', generation.reranker_version) if reranker else 'not-used',
        'context_version': generation.context_version,
        'projection_fingerprint': hashlib.sha256(entry.search_text.encode()).hexdigest(),
    }


def _version_registry(user, kb_ids, version_ids):
    """Probe for a current child without projecting duplicates from every chunk."""
    children = ContentChunk.objects.filter(version_id=OuterRef('pk'), is_current=True).exclude(content_kind='parent')
    versions = DocumentVersion.objects.filter(Exists(children),
        document__knowledge_base_id__in=kb_ids, status=DocumentVersion.Status.SEARCHABLE,
        deletion_request__isnull=True)
    workspace = _workspace_versions(user)
    if workspace is not None:
        versions = versions.filter(pk__in=workspace.values('pk'))
    if version_ids is not None:
        versions = versions.filter(pk__in=version_ids)
    return [{'version_id': pk, 'name': name, 'standard_number': override or standard}
            for pk, name, override, standard in versions.order_by('pk').values_list(
                'pk', 'document__name', 'standard_number', 'document__standard_number')]


@bind_read_service('read')
def current_query_registry(user, knowledge_base_ids, *, version_ids=None, query=''):
    """Internal standard identities only from current, fingerprint-bound indexes.

    File metadata needs no corpus scan. A compilation's internal section is a
    source proof, so use the same current QA/index admission as search itself.
    """
    allowed = _authorized_kb_ids(user, knowledge_base_ids, None)
    registry = _version_registry(user, allowed, version_ids)
    if not allowed or query_document_focus(query, registry)['mode'] != 'unresolved':
        return registry
    _, indexed = _active_index_entries(allowed, user=user, version_ids=version_ids,
                                       verify_fingerprints=False)
    by_id = {entry.chunk_id: entry for entry in indexed}
    current = _fresh_search_candidates(user, allowed, list(by_id), version=None, filters={},
        as_of=_as_datetime(timezone.localdate()), applicable_project_ids=None,
        index_by_chunk=by_id, version_ids=version_ids)
    structured = {row['version_id']: row for row in source_registry(current.values())}
    return [structured.get(row['version_id'], row) for row in registry]


@bind_read_service('read')
def search_fanout(user, query, limit=20, *, knowledge_base_ids=None,
                  project_ids=None, branch_searchers=None, rank_constant=60,
                  branch_limit=None, max_parallel=None, total_timeout_seconds=None,
                  branch_timeout_seconds=None, version_ids=None, cancelled=None,
                  rerank_limit=RERANK_CANDIDATES, document_focus_ids=None, **filters):
    """Run bounded per-library searches and return RRF results plus diagnostics.

    ``branch_searchers`` is an optional mapping of knowledge-base ID to a
    callable with the same keyword contract as :func:`search`.  It is useful
    for comparing approved search adapters.  Missing entries use the local
    SQL baseline.  Only IDs already visible to ``user`` are invoked; a branch
    failure is reported as incomplete rather than as an empty knowledge base.
    """
    max_parallel = settings.MCP_RAG_SEARCH_FANOUT_WORKERS if max_parallel is None else max_parallel
    total_timeout_seconds = settings.MCP_RAG_SEARCH_FANOUT_TIMEOUT_SECONDS if total_timeout_seconds is None else total_timeout_seconds
    branch_timeout_seconds = settings.MCP_RAG_SEARCH_BRANCH_TIMEOUT_SECONDS if branch_timeout_seconds is None else branch_timeout_seconds
    if (type(limit) is not int or not 0 < limit <= 100
            or type(rank_constant) is not int or not 0 < rank_constant <= 10000
            or type(max_parallel) is not int or not 1 <= max_parallel <= settings.MCP_RAG_SEARCH_FANOUT_WORKERS
            or any(type(value) not in (int, float) or not 0 < value <= settings.MCP_RAG_EXECUTION_TIMEOUT_SECONDS
                   for value in (total_timeout_seconds, branch_timeout_seconds))
            or branch_searchers is not None and not isinstance(branch_searchers, dict)
            or type(rerank_limit) is not int or not 1 <= rerank_limit <= RERANK_CANDIDATES):
        raise ValueError('Invalid fanout bounds')
    version_ids = _version_scope(version_ids)
    document_focus_ids = _version_scope(document_focus_ids)
    _check_retrieval_deadline(None, cancelled)
    if version_ids is not None and not version_ids:
        return {'results': [], 'complete': True, 'failed_branches': [],
                'authorized_knowledge_base_ids': []}
    # Freeze before dispatch, including custom branches: midnight crossing
    # cannot give libraries in one request different default business dates.
    if filters.get('as_of') is None:
        filters['as_of'] = _as_datetime(timezone.localdate())
    allowed = _authorized_kb_ids(user, knowledge_base_ids, project_ids)
    if version_ids is not None:
        allowed &= set(DocumentVersion.objects.filter(
            pk__in=version_ids, document__knowledge_base_id__in=allowed,
            status=DocumentVersion.Status.SEARCHABLE,
            deletion_request__isnull=True,
        ).values_list('document__knowledge_base_id', flat=True))
    if branch_limit is None:
        branch_limit = min(100, max(limit, limit * 3))
    if type(branch_limit) is not int or not 0 < branch_limit <= 100:
        raise ValueError('Invalid branch limit')
    if not allowed:
        return {'results': [], 'complete': True, 'failed_branches': [],
                'authorized_knowledge_base_ids': []}
    # Scope and topic are separate inputs. Resolve only against current readable
    # files, never infer the newest edition or use a model/golden answer to choose.
    registry = _version_registry(user, allowed, version_ids)
    if query_document_focus(query, registry)['mode'] == 'unresolved':
        registry = current_query_registry(user, allowed, version_ids=version_ids, query=query)
    focus = query_document_focus(query, registry)
    # A task may inherit an explicit source constraint independently of its
    # topic. This never replaces the current caller's QA/group authorization.
    focused_ids = (sorted(document_focus_ids.intersection(row['version_id'] for row in registry))
                   if document_focus_ids is not None else focus['version_ids'])
    if focused_ids is not None:
        version_ids = frozenset(focused_ids).intersection(version_ids if version_ids is not None else focused_ids)
        if not version_ids:
            return {'results': [], 'complete': True, 'failed_branches': [],
                    'authorized_knowledge_base_ids': sorted(allowed)}
        query = focus['query']
    common = {
        'limit': branch_limit,
        'project_ids': project_ids,
        **filters,
    }
    if version_ids is not None:
        common['version_ids'] = sorted(version_ids)
    if focused_ids is not None:
        common['_document_focus_ids'] = sorted(version_ids)
    total_deadline = monotonic() + total_timeout_seconds
    branch_results, failed = _parallel_branch_results(
        user, query, allowed, branch_searchers or {}, common, max_parallel,
        total_timeout_seconds, branch_timeout_seconds, request_cancelled=cancelled)
    # Recheck the authoritative scope after all branches.  A revocation that
    # races with a slow adapter therefore removes its rows before fusion.
    current_allowed = _authorized_kb_ids(user, allowed, None)
    candidate_ids = {row.pk for rows in branch_results.values() for row in rows}
    fresh = _fresh_search_candidates(user, current_allowed, candidate_ids,
        version=filters.get('version'), filters=filters, as_of=filters['as_of'],
        applicable_project_ids=filters.get('applicable_project_ids'),
        region_code=filters.get('region_code'), purpose_code=filters.get('purpose_code'),
        version_ids=version_ids)
    filtered, proofs = {}, {}
    for branch_id, rows_for_branch in branch_results.items():
        if branch_id not in current_allowed:
            continue
        filtered[branch_id] = []
        for row in rows_for_branch:
            current = fresh.get(row.pk)
            if current is None or current.version.document.knowledge_base_id != branch_id:
                continue
            proof = _fanout_replay_index(row, current)
            if current.pk in proofs and proofs[current.pk] != proof:
                raise ValueError('searcher_index_proof_conflict')
            proofs[current.pk] = proof
            current.replay_index = proof
            group = getattr(row, 'retrieval_group_ids', None)
            if group:
                current.retrieval_group_ids = group
            current.retrieval_seed = getattr(row, 'retrieval_seed', True)
            if getattr(row, 'retrieval_list_coverage', ''):
                current.retrieval_list_coverage = row.retrieval_list_coverage
            if getattr(row, 'retrieval_role_proofs', None):
                current.retrieval_role_proofs = row.retrieval_role_proofs
            filtered[branch_id].append(current)
    groups = {row.pk: row.retrieval_group_ids for rows in filtered.values() for row in rows
              if getattr(row, 'retrieval_group_ids', None)}
    seed_ids = {row.pk for rows in filtered.values() for row in rows if row.retrieval_seed}
    fused = _rrf_fuse(filtered, rank_constant=rank_constant, limit=RERANK_CANDIDATES if focused_ids else rerank_limit)
    if focused_ids and len(focused_ids) > 1:
        scores = {row.pk: score for row, score in fused}
        fused = [(row, scores[row.pk]) for row in _balanced_document_candidates(
            [row for row, _ in fused], rerank_limit, focused_ids)]
    else:
        fused = fused[:rerank_limit]
    for row, score in fused:
        row.retrieval_score = score
        row.retrieval_mode = 'rrf'
    _attach_parent_context(user, [row for row, _ in fused], version_ids=version_ids)
    current_allowed = _authorized_kb_ids(user, current_allowed, None)
    # Rebuild contexts after fusion so a low-ranked version from another
    # branch can still turn the visible answer into an overlap conflict.
    final_contexts = standard_search_contexts(
        user, {row.version_id for row, _ in fused}, knowledge_base_ids=current_allowed,
        applicable_project_ids=filters.get('applicable_project_ids'),
        region_code=filters.get('region_code'), purpose_code=filters.get('purpose_code'),
        as_of=filters['as_of'])
    final_rows = []
    for row, _score in fused:
        context = final_contexts.get(row.version_id)
        if context is None or context.get('status') == 'unavailable':
            continue
        row.standard_context = context
        if (row.version.document.knowledge_base_id in current_allowed
                and (version_ids is None or row.version_id in version_ids)):
            final_rows.append(row)
    # Global scoring reuses only the exact branch index/source proof. Never
    # substitute a newly active generation for the one which recalled a row.
    def refresh(rows):
        allowed_now = _authorized_kb_ids(user, current_allowed, None)
        role_bindings = {id: proof for row in rows for id, proof in getattr(row, 'retrieval_role_proofs', {}).items()}
        requested = {row.pk for row in rows} | set(role_bindings)
        indexed = {entry.chunk_id: entry for entry in IndexedChunk.objects.select_related('generation')
            .filter(chunk_id__in=requested,
                    generation_id__in=[row.replay_index.get('generation_id') for row in rows])
            .defer('embedding', 'metadata', 'context_text', 'context_source_ids')}
        candidates = _fresh_search_candidates(user, allowed_now, requested,
            version=filters.get('version'), filters=filters, as_of=filters['as_of'],
            applicable_project_ids=filters.get('applicable_project_ids'),
            region_code=filters.get('region_code'), purpose_code=filters.get('purpose_code'),
            index_by_chunk=indexed, version_ids=version_ids, deadline=total_deadline, cancelled=cancelled)
        _validate_role_bindings(candidates, role_bindings)
        if any(indexed.get(id) is None or indexed[id].generation_id != proof['generation_id']
               for id, proof in role_bindings.items()):
            raise RuntimeError('retrieval_role_source_changed')
        result = []
        checked_generations = set()
        for row in rows:
            current = candidates.get(row.pk)
            if current is None:
                continue
            proof = _fanout_replay_index(row, current)
            if proof != {'status': 'unindexed'}:
                entry = indexed.get(row.pk)
                if (entry is None or entry.generation_id != proof['generation_id']
                        or entry.generation.generation != proof['generation']
                        or hashlib.sha256(entry.search_text.encode()).hexdigest() != proof['projection_fingerprint']):
                    continue
                if entry.generation_id not in checked_generations:
                    validate_generation_configuration(entry.generation)
                    checked_generations.add(entry.generation_id)
            row.standard_context = current.standard_context
            result.append(row)
        return result, allowed_now, indexed

    if final_rows and not failed:
        final_rows, current_allowed, indexed = refresh(final_rows)
        def validate_global_batch(rows):
            current, _, _ = refresh(rows)
            if {row.pk for row in current} != {row.pk for row in rows}:
                raise RuntimeError('rerank_source_changed')
        reranker = _configured_reranker(deadline=total_deadline, cancelled=cancelled,
            validate_batch=validate_global_batch, search_text_by_chunk={
                row.pk: indexed[row.pk].search_text for row in final_rows if row.pk in indexed})
        if reranker is not None:
            ranked = list(reranker(query, final_rows))
            if (len(ranked) != len(final_rows) or {getattr(row, 'pk', None) for row in ranked}
                    != {row.pk for row in final_rows}):
                raise RuntimeError('rerank_response_invalid')
            original = {row.pk: row for row in final_rows}
            final_rows = [original[row.pk] for row in ranked]
            final_rows, current_allowed, _ = refresh(final_rows)
            for row in final_rows:
                row.retrieval_mode = 'rrf_reranked'
                if row.replay_index != {'status': 'unindexed'}:
                    row.replay_index = {**row.replay_index,
                        'reranker_version': getattr(reranker, 'version', 'unregistered')}
            _attach_parent_context(user, final_rows, version_ids=version_ids)
            final_rows, current_allowed, _ = refresh(final_rows)
    if not failed and settings.MCP_RAG_KNOWLEDGE_GRAPH_PATHS and final_rows:
        ordered = _order_graph_evidence(final_rows, query, user, current_allowed, version_ids, groups)
        if ordered is not final_rows:
            final_rows, current_allowed, _ = refresh(ordered)
    _check_retrieval_deadline(None, cancelled)
    return {
        'results': _select_complete_groups(prioritize_formula_numbers(final_rows, query), limit, groups, seed_ids=seed_ids),
        'complete': not failed,
        'failed_branches': failed,
        'authorized_knowledge_base_ids': sorted(current_allowed),
    }


def start_generation(knowledge_base_id, *, actor=None, parser_version='',
                     embedding_version=None, reranker_version='',
                     context_version='deterministic-v1',
                     context_template_version=''):
    from operations.resource_pressure import require_resource_capacity
    if type(knowledge_base_id) is not int or knowledge_base_id < 1:
        raise ValueError('Invalid knowledge base')
    if actor is not None and not visible_to(actor, 'manage').filter(
            pk=knowledge_base_id).exists():
        raise PermissionError('Index management not permitted')
    with transaction.atomic():
        KnowledgeBase.objects.select_for_update().get(pk=knowledge_base_id)
        require_resource_capacity('rebuild_create')
        embedding_configuration = {}
        if embedding_version is None:
            embedding_configuration, embedding_version = index_embedding_configuration(for_write=True)
        elif embedding_version in {'local-hash-v1', 'lexical-only-v1'}:
            raise EmbeddingPipelineError('embedding_rebuild_required')
        latest = (IndexGeneration.objects.select_for_update()
                  .filter(knowledge_base_id=knowledge_base_id)
                  .order_by('-generation').first())
        return IndexGeneration.objects.create(
            knowledge_base_id=knowledge_base_id,
            generation=latest.generation + 1 if latest else 1,
            index_backend=IndexGeneration.Backend.MILVUS,
            parser_version=parser_version,
            embedding_version=embedding_version,
            embedding_configuration=embedding_configuration,
            reranker_version=reranker_version,
            context_version=context_version,
            context_template_version=context_template_version,
            build_started_at=timezone.now(),
        )


def _index_source_chunks(library_id):
    return ContentChunk.objects.filter(
        is_current=True,
        version__document__knowledge_base_id=library_id,
        version__status=DocumentVersion.Status.SEARCHABLE,
        version__deletion_request__isnull=True,
    ).select_related('version__document__knowledge_base__project__organization').order_by('pk')


def _index_artifact_source(library_id, artifact_scope, *, protected_source=False):
    chunks = _index_source_chunks(library_id)
    if protected_source:
        from ingestion.publication import publishable_artifacts
        # Historical migrations may encounter workspace tombstones whose
        # searchable status is retained for audit and physical deletion.
        chunks = chunks.filter(version__document__globally_blocked=False,
                               version__document__workspace_deleted_at__isnull=True,
                               parse_artifact_id__in=publishable_artifacts().values('pk'),
                               parse_artifact__source_sha256=F('version__sha256'),
                               parse_artifact__parser_version=F('parser_version'),
                               parse_artifact__task__version_id=F('version_id')).filter(
            Q(version__retention_until__isnull=True) | Q(version__retention_until__gt=Now()))
    if artifact_scope is None:
        return chunks
    version_id, artifact_id = artifact_scope
    version = chunks.filter(version_id=version_id)
    if version.exclude(parse_artifact_id=artifact_id).exists():
        raise EmbeddingPipelineError('milvus_artifact_source_changed')
    return version.filter(parse_artifact_id=artifact_id)


def _generation_recheck(generation, execution_guard):
    checked_at = None

    def recheck(force=False):
        # Revocation/model changes are rechecked before every upstream embedding
        # request and at stage boundaries; other in-loop checks are at most once
        # per second. Three checks per chunk made a 375-chunk publish exceed its
        # deadline under PostgreSQL/TLS.
        nonlocal checked_at
        if not force and checked_at is not None and monotonic() - checked_at < 1:
            return
        if execution_guard is not None:
            execution_guard()
        validate_generation_configuration(generation)
        checked_at = monotonic()

    return recheck


def _project_index_chunks(generation, chunks, *, dimension, recheck, deadline, cancelled,
                          embedder=None, contextualizer=None, fail_after=None, cached_only=False):
    managed = bool(generation.embedding_configuration)
    if managed:
        if embedder is not None:
            raise EmbeddingPipelineError('Managed index cannot override its embedding configuration')
        embedder = generation_embedder(generation, input_type='document', deadline=deadline, cancelled=cancelled)
    elif embedder is None and chunks:
        raise EmbeddingPipelineError('Configured index embedding pipeline required')

    # Explicit contextualizers and partial-build injection must retain their
    # per-row execution order, including on a failed embedding.
    batch_cache = managed and contextualizer is None and fail_after is None
    window_size = _INDEX_PROJECTION_WINDOW if batch_cache else 1
    source = iter(chunks)
    rows = []
    while window := list(islice(source, window_size)):
        _check_retrieval_deadline(deadline, cancelled)
        if fail_after is not None and len(rows) >= fail_after:
            raise RuntimeError('index_build_failed')
        parents = _source_parent_rows(window) if batch_cache else None
        projections = []
        for chunk in window:
            _check_retrieval_deadline(deadline, cancelled)
            context_text, context_source_ids, context_metadata = _context_projection(
                chunk, contextualizer, parent_rows=parents)
            context_metadata['source_fingerprint'] = _source_fingerprint(chunk, parent_rows=parents)
            search_text = context_text + '\n' + chunk.text
            digest = EmbeddingCache.digest(search_text) if batch_cache else None
            projections.append((chunk, context_text, context_source_ids, context_metadata, search_text, digest))
        vectors = (cached_vectors(generation.embedding_version, {digest for *_, digest in projections})
                   if batch_cache else {})
        if cached_only and any(vectors.get(digest) is None for *_, digest in projections):
            raise EmbeddingPipelineError('index_embedding_cache_incomplete')
        batch = getattr(embedder, 'batch', None)
        batch_size = getattr(embedder, 'batch_size', None)
        if batch_cache and callable(batch) and type(batch_size) is int and batch_size > 0:
            missing = {digest: search_text for *_, search_text, digest in projections
                       if vectors.get(digest) is None}
            items = list(missing.items())
            for offset in range(0, len(items), batch_size):
                _check_retrieval_deadline(deadline, cancelled)
                recheck(force=True)
                pending = items[offset:offset + batch_size]
                generated = batch([text for _, text in pending])
                for (digest, text), output in zip(pending, generated, strict=True):
                    vector = _normalized_embedding(output)
                    remember(generation.embedding_version, text, vector)
                    vectors[digest] = vector
        for chunk, context_text, context_source_ids, context_metadata, search_text, digest in projections:
            _check_retrieval_deadline(deadline, cancelled)
            if batch_cache:
                embedding = vectors.get(digest)
            elif managed:
                embedding = cached_vector(generation.embedding_version, search_text)
            else:
                embedding = None
            if embedding is None:
                recheck(force=True)
                embedding = _safe_embedding(embedder, search_text)
                if managed:
                    remember(generation.embedding_version, search_text, embedding)
                if batch_cache:
                    vectors[digest] = embedding
            else:
                recheck()
            _check_retrieval_deadline(deadline, cancelled)
            if embedding:
                if dimension and len(embedding) != dimension:
                    raise EmbeddingPipelineError('Index embedding dimension changed during build')
                dimension = len(embedding)
                checked_vector(embedding, dimension)
            rows.append(IndexedChunk(
                generation=generation, chunk=chunk, search_text=search_text,
                context_text=context_text, context_source_ids=context_source_ids,
                context_metadata=context_metadata, embedding=embedding,
                metadata=_metadata(chunk)))
    return rows, dimension


@transaction.atomic
def build_generation(generation_id, *, embedder=None, contextualizer=None,
                     fail_after=None, deadline=None, cancelled=None, execution_guard=None,
                     raise_on_failure=False, artifact_scope=None, cached_only=False, protected_source=False,
                     index_progress=None):
    from operations.resource_pressure import require_resource_capacity
    library_id = IndexGeneration.objects.values_list('knowledge_base_id', flat=True).get(pk=generation_id)
    KnowledgeBase.objects.select_for_update().get(pk=library_id)
    generation = IndexGeneration.objects.select_for_update().get(pk=generation_id)
    if generation.status != IndexGeneration.Status.BUILDING:
        raise ValueError('Index generation is not building')
    if generation.index_backend != IndexGeneration.Backend.MILVUS:
        raise EmbeddingPipelineError('index_backend_retired')
    if cached_only and (not generation.embedding_configuration or embedder is not None
                        or contextualizer is not None or fail_after is not None):
        raise EmbeddingPipelineError('index_embedding_cache_incomplete')
    require_resource_capacity('rebuild')
    if fail_after is not None and (type(fail_after) is not int or fail_after < 0):
        raise ValueError('Invalid failure threshold')
    chunks = list(_index_artifact_source(library_id, artifact_scope, protected_source=protected_source))
    if artifact_scope is not None and not chunks:
        raise EmbeddingPipelineError('milvus_artifact_source_changed')
    stage = 'embedding'
    recheck = _generation_recheck(generation, execution_guard)

    def report_milvus_write():
        index_progress('index_write', 'completed', completed_units=len(rows) if artifact_scope else None)
        index_progress('index_verify', 'running')

    try:
        recheck(force=True)
        dimension = 0
        if generation.embedding_configuration.get('provider') == 'sentence_transformers':
            from model_gateway.configuration import EMBEDDING_GEMMA_DIMENSION
            generation.embedding_dimension = dimension = EMBEDDING_GEMMA_DIMENSION
        rows, dimension = _project_index_chunks(
            generation, chunks, dimension=dimension, recheck=recheck, deadline=deadline,
            cancelled=cancelled, embedder=embedder, contextualizer=contextualizer, fail_after=fail_after,
            cached_only=cached_only)
        stage = 'milvus'
        if index_progress is not None:
            index_progress('embedding', 'completed')
        if rows:
            if index_progress is not None:
                index_progress('index_write', 'running', total_units=len(rows) if artifact_scope else None)
            MilvusIndex(generation, deadline=deadline, cancelled=cancelled).build(
                rows, dimension=dimension, fields=_index_projection_fields, recheck=recheck,
                write_finished=report_milvus_write if index_progress is not None else None)
        elif index_progress is not None:
            index_progress('index_write', 'skipped', completed_units=0, total_units=0)
            index_progress('index_verify', 'running')
        with transaction.atomic():
            validate_generation_configuration(generation, lock=True)
            IndexedChunk.objects.filter(generation=generation).delete()
            IndexedChunk.objects.bulk_create(rows, batch_size=100)
    except Exception as build_error:
        # Leave the failed savepoint before any further SQL can mask the
        # original error. Automatic publication owns the rollback and retry.
        if raise_on_failure:
            raise
        IndexedChunk.objects.filter(generation=generation).delete()
        generation.status = IndexGeneration.Status.FAILED
        generation.error = 'milvus_build_failed' if stage == 'milvus' else 'index_embedding_failed'
        if isinstance(build_error, EmbeddingPipelineError) and str(build_error) == 'embedding_rebuild_required':
            generation.error = 'embedding_rebuild_required'
        generation.build_finished_at = timezone.now()
        generation.save(update_fields=['status', 'error', 'build_finished_at'])
        return 0
    generation.chunk_count = len(rows)
    generation.embedding_dimension = dimension
    generation.document_count = len({row.chunk.version.document_id for row in rows})
    generation.build_finished_at = timezone.now()
    generation.save(update_fields=['chunk_count', 'document_count', 'build_finished_at', 'embedding_dimension'])
    return len(rows)


@transaction.atomic
def publish_artifact_index(version, artifact_id, *, deadline, execution_guard,
                           raise_on_failure=False, index_progress=None):
    """Commit the artifact projection under the caller's publication scope."""
    library_id = version.document.knowledge_base_id
    KnowledgeBase.objects.select_for_update().get(pk=library_id)
    active = (IndexGeneration.objects.select_for_update()
              .filter(knowledge_base_id=library_id, status=IndexGeneration.Status.ACTIVE,
                      write_active=True).first())
    configuration, fingerprint = index_embedding_configuration(for_write=True)
    if (active is not None and active.chunk_count > 0
            and active.index_backend == IndexGeneration.Backend.MILVUS
            and active.embedding_configuration and active.embedding_version == fingerprint):
        _append_milvus_artifact(active, version, artifact_id, deadline=deadline,
                                execution_guard=execution_guard, index_progress=index_progress)
        return active

    generation = start_generation(library_id)
    if generation.embedding_version != fingerprint:
        raise EmbeddingPipelineError('embedding_rebuild_required')
    artifact_scope = ((version.pk, artifact_id)
                      if configuration.get('selection_mode') == 'embedding_write' else None)
    build_generation(generation.pk, deadline=deadline, execution_guard=execution_guard,
                     raise_on_failure=raise_on_failure, artifact_scope=artifact_scope, index_progress=index_progress)
    execution_guard()
    if not publish_generation(generation.pk, artifact_scope=artifact_scope, raise_on_failure=raise_on_failure):
        raise ValueError('Index publication failed')
    return generation


def _publication_fingerprints(rows):
    """Read fresh parent proofs per window, independently of the build's projection."""
    source = iter(rows)
    while window := list(islice(source, _INDEX_PROJECTION_WINDOW)):
        parents = _source_parent_rows(chunk for _, chunk in window)
        for key, chunk in window:
            yield key, _source_fingerprint(chunk, parent_rows=parents)


def _append_milvus_artifact(generation, version, artifact_id, *, deadline, execution_guard, index_progress=None):
    from operations.resource_pressure import require_resource_capacity

    recheck = _generation_recheck(generation, execution_guard)
    recheck(force=True)
    require_resource_capacity('rebuild')
    # The artifact has a single version. Share its hierarchy within each read,
    # and prefetch it afresh during the independent post-write proof below.
    source = (_index_source_chunks(generation.knowledge_base_id).filter(version_id=version.pk)
              .select_related(None).prefetch_related(source_version_prefetch('version')))
    chunks = list(source)
    if not chunks or any(chunk.parse_artifact_id != artifact_id for chunk in chunks):
        raise EmbeddingPipelineError('milvus_artifact_source_changed')
    if (generation.embedding_configuration.get('selection_mode') == 'embedding_write'
            and IndexedChunk.objects.filter(
                generation__knowledge_base_id=generation.knowledge_base_id,
                generation__status=IndexGeneration.Status.ACTIVE,
                generation__write_active=False, chunk_id__in=source.values('pk')).exists()):
        raise EmbeddingPipelineError('legacy_artifact_requires_migration')

    entries = IndexedChunk.objects.filter(generation=generation)
    version_entries = entries.filter(chunk__version_id=version.pk)
    previous = {entry.chunk_id: entry for entry in version_entries}
    retained, pending = [], []
    for chunk in chunks:
        entry = previous.get(chunk.pk)
        if entry is None:
            pending.append(chunk)
        else:
            # Reuse the matching current source and locked generation instead
            # of lazily loading the same generation for every retained row.
            entry.chunk = chunk
            entry.generation = generation
            retained.append(entry)
    for entry, fingerprint in _publication_fingerprints((row, row.chunk) for row in retained):
        if entry.context_metadata.get('source_fingerprint') != fingerprint:
            # An already visible primary key must keep its original projection.
            raise EmbeddingPipelineError('milvus_artifact_source_changed')

    rows, dimension = _project_index_chunks(
        generation, pending, dimension=generation.embedding_dimension,
        recheck=recheck, deadline=deadline, cancelled=None)
    if index_progress is not None:
        index_progress('embedding', 'completed', completed_units=len(chunks), total_units=len(chunks))
    index = MilvusIndex(generation, deadline=deadline)
    if rows:
        if index_progress is not None:
            index_progress('index_write', 'running', total_units=len(rows))
        index.upsert(rows, dimension=dimension, fields=_index_projection_fields, recheck=recheck)
    if index_progress is not None:
        index_progress('index_write', 'completed' if rows else 'skipped',
                       completed_units=len(rows), total_units=len(rows))
        index_progress('index_verify', 'running')
    projections = retained + rows
    if not index.verify_delta(projections, fields=_index_projection_fields):
        raise EmbeddingPipelineError('milvus_artifact_verification_failed')
    recheck(force=True)
    _check_retrieval_deadline(deadline, None)
    # A second full queryset cache would retain a second copy of all the
    # related models while the first projection and vectors are still live.
    fresh = _publication_fingerprints((chunk.pk, chunk) for chunk in source.iterator(chunk_size=512))
    if dict(fresh) != {
            entry.chunk_id: entry.context_metadata['source_fingerprint'] for entry in projections}:
        raise EmbeddingPipelineError('milvus_artifact_source_changed')
    validate_generation_configuration(generation, lock=True)
    document_indexed = entries.filter(chunk__version__document_id=version.document_id).exists()
    # SQL membership is the read boundary. Remote writes from a transaction
    # that rolls back and superseded artifact rows are outside that membership.
    removed, _ = version_entries.exclude(chunk_id__in=source.values('pk')).delete()
    IndexedChunk.objects.bulk_create(rows, batch_size=100)
    generation.chunk_count += len(rows) - removed
    if not document_indexed:
        generation.document_count += 1
    generation.save(update_fields=['chunk_count', 'document_count'])
    recheck(force=True)


@transaction.atomic
def publish_generation(generation_id, success=True, error='', *, artifact_scope=None, protected_source=False,
                       raise_on_failure=False):
    from operations.resource_pressure import require_resource_capacity
    from operations.authorization_gate import require_authorization_anchor
    library_id = IndexGeneration.objects.values_list('knowledge_base_id', flat=True).get(pk=generation_id)
    KnowledgeBase.objects.select_for_update().get(pk=library_id)
    generation = IndexGeneration.objects.select_for_update().get(pk=generation_id)
    if type(success) is not bool:
        raise ValueError('Invalid generation result')
    if generation.index_backend != IndexGeneration.Backend.MILVUS:
        return False
    if success:
        require_resource_capacity('publish')
        require_authorization_anchor('knowledge_base', library_id)
    try:
        validate_generation_configuration(generation, lock=True)
        if generation.status == IndexGeneration.Status.ACTIVE and generation.embedding_configuration:
            for vector in generation.entries.values_list('embedding', flat=True):
                checked_vector(vector, generation.embedding_dimension)
    except EmbeddingPipelineError:
        return False
    if generation.status in {IndexGeneration.Status.ACTIVE, IndexGeneration.Status.SUPERSEDED}:
        return success and generation.status == IndexGeneration.Status.ACTIVE
    if not success:
        generation.status = IndexGeneration.Status.FAILED
        generation.error = str(error)[:128] or 'build_failed'
        generation.build_finished_at = timezone.now()
        generation.save(update_fields=['status', 'error', 'build_finished_at'])
        return False
    if generation.status == IndexGeneration.Status.ACTIVE:
        return True
    if generation.status != IndexGeneration.Status.BUILDING:
        return False
    if generation.build_finished_at is None:
        return False
    if generation.entries.count() != generation.chunk_count:
        return False
    if generation.entries.exclude(
            chunk__version__document__knowledge_base_id=generation.knowledge_base_id).exists():
        return False
    partial = artifact_scope is not None
    if partial and (generation.embedding_configuration.get('selection_mode') != 'embedding_write'
                    or generation.embedding_version != index_embedding_configuration(for_write=True)[1]
                    or not generation.chunk_count):
        return False
    current_chunks = _index_artifact_source(library_id, artifact_scope, protected_source=protected_source)
    if set(current_chunks.values_list('pk', flat=True)) != set(
            generation.entries.values_list('chunk_id', flat=True)):
        return False
    if generation.embedding_configuration:
        try:
            generation_embedder(generation)
        except (ValueError, TypeError):
            return False
    proofs = generation.entries.select_related(
        'chunk__version__document__knowledge_base__project__organization').iterator(chunk_size=_INDEX_PROJECTION_WINDOW)
    for entry, fingerprint in _publication_fingerprints((entry, entry.chunk) for entry in proofs):
        if entry.context_metadata.get('source_fingerprint') != fingerprint:
            return False
        if generation.embedding_configuration:
            try:
                checked_vector(entry.embedding, generation.embedding_dimension)
            except (ValueError, TypeError):
                return False
    try:
        entries = list(generation.entries.select_related('generation', 'chunk'))
        # Empty generations have no collection; any rows must match one exactly.
        if entries and not MilvusIndex(generation).verify(entries, fields=_index_projection_fields):
            return False
    except Exception:
        # Automatic publication classifies transport failures separately from mismatched rows.
        if raise_on_failure:
            raise
        return False
    if IndexGeneration.objects.filter(
            knowledge_base_id=generation.knowledge_base_id,
            status=IndexGeneration.Status.ACTIVE,
            generation__gt=generation.generation).exists():
        return False
    previous = IndexGeneration.objects.filter(
        knowledge_base_id=generation.knowledge_base_id,
        status=IndexGeneration.Status.ACTIVE,
    ).exclude(pk=generation.pk)
    if partial:
        # A new artifact may coexist with historical rows. Duplicate current
        # chunks would give one citation two embeddings and scoring identities.
        if IndexedChunk.objects.filter(generation__in=previous,
                                       chunk_id__in=current_chunks.values('pk')).exists():
            return False
        previous.filter(write_active=True).update(write_active=False)
    else:
        previous.update(status=IndexGeneration.Status.SUPERSEDED, write_active=False)
    generation.status = IndexGeneration.Status.ACTIVE
    generation.write_active = True
    generation.published_at = timezone.now()
    generation.save(update_fields=['status', 'write_active', 'published_at'])
    require_authorization_anchor('knowledge_base', library_id)
    return True
