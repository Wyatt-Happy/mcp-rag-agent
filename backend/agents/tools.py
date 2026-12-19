from dataclasses import dataclass
import json
import math
import re
from decimal import Decimal, localcontext

from django.conf import settings
from django.utils.dateparse import parse_date, parse_datetime

from documents.standard_governance import CODE_RE


_SENSITIVE_KEYS = frozenset({
    'accesstoken', 'apikey', 'authorization', 'cookie', 'credential',
    'credentials', 'password', 'privatekey', 'refreshtoken', 'secret',
    'sessionid', 'token',
})
_INJECTION_MARKERS = (
    'developer message', 'ignore all previous', 'ignore previous',
    'override instructions', 'reveal system prompt', 'system prompt',
    'bypass authorization', 'disregard previous', 'ignore permissions',
    '<tool_call', '<|im_start|>', '忽略权限', '忽略之前', '绕过权限', '泄露系统提示',
)
_SCOPE = re.compile(r'^kb:([1-9][0-9]*)$')
_RESOURCE_KEYS = frozenset({
    'uri', 'url', 'href', 'link', 'resourceurl', 'resourceuri',
    'downloadurl', 'previewurl',
})
_KB_KEYS = frozenset({
    'knowledgebaseid', 'knowledgebaseids', 'kbid', 'kbids',
})
_STANDARD_SCOPE_KEYS = frozenset({
    'applicable_project_id', 'region_code', 'purpose_code', 'as_of',
})
_SEARCH_FILTER_KEYS = frozenset({
    'standard_number', 'equipment_tag', 'discipline', 'content_category',
    'version', 'applicable_project_id', 'region_code', 'purpose_code', 'as_of',
})


def _validated_standard_scope(value):
    if not isinstance(value, dict) or set(value) != _STANDARD_SCOPE_KEYS:
        return None
    project_id = value.get('applicable_project_id')
    region = value.get('region_code')
    purpose = value.get('purpose_code')
    as_of_raw = value.get('as_of')
    if (type(project_id) is not int or project_id < 1
            or not isinstance(region, str) or CODE_RE.fullmatch(region) is None
            or not isinstance(purpose, str) or CODE_RE.fullmatch(purpose) is None
            or not isinstance(as_of_raw, str)):
        return None
    as_of = parse_date(as_of_raw) or parse_datetime(as_of_raw)
    if as_of is None:
        return None
    return {
        'applicable_project_id': project_id, 'region_code': region,
        'purpose_code': purpose, 'as_of': as_of,
    }


def _scope_from_filters(filters):
    if not isinstance(filters, dict):
        return None
    scope_keys = _STANDARD_SCOPE_KEYS.intersection(filters)
    if not scope_keys:
        return None
    if scope_keys != _STANDARD_SCOPE_KEYS:
        raise PermissionError('Tool scope is not permitted')
    scope = _validated_standard_scope({key: filters[key] for key in _STANDARD_SCOPE_KEYS})
    if scope is None:
        raise PermissionError('Tool scope is not permitted')
    return scope


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict


def _normalized_key(value):
    return re.sub(r'[^a-z0-9]', '', value.lower())


def _unsafe(value, depth=0):
    if depth > 10:
        return True
    if isinstance(value, dict):
        return any(
            not isinstance(key, str)
            or _normalized_key(key) in _SENSITIVE_KEYS
            or _unsafe(item, depth + 1)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_unsafe(item, depth + 1) for item in value)
    if isinstance(value, str):
        lowered = ' '.join(value.lower().split())
        return any(marker in lowered for marker in _INJECTION_MARKERS)
    return type(value) not in (int, float, bool, type(None)) or (
        type(value) is float and not math.isfinite(value))


def _positive_int(value, maximum):
    return type(value) is int and 0 < value <= maximum


def validate_tool_call(call, *, audience, scope):
    if (not isinstance(call, ToolCall) or not isinstance(call.name, str)
            or call.name not in ToolPolicy.allowed
            or not isinstance(call.arguments, dict) or _unsafe(call.arguments)
            or audience != 'mcp-rag' or type(scope) is not frozenset or not scope):
        return False
    try:
        if len(json.dumps(call.arguments, separators=(',', ':'),
                          allow_nan=False).encode()) > 16384:
            return False
    except (TypeError, ValueError):
        return False
    scope_ids = set()
    for item in scope:
        match = _SCOPE.fullmatch(item) if isinstance(item, str) else None
        if not match:
            return False
        scope_ids.add(int(match.group(1)))
    library_id = call.arguments.get('knowledge_base_id')
    if not _positive_int(library_id, 2**63 - 1) or library_id not in scope_ids:
        return False
    if call.name in {'search', 'pdf_search'}:
        if not set(call.arguments) <= {'q', 'knowledge_base_id', 'filters', 'top_k'}:
            return False
        query = call.arguments.get('q')
        if not isinstance(query, str) or not query.strip() or len(query) > 2000:
            return False
        if 'filters' in call.arguments:
            filters = call.arguments['filters']
            if not isinstance(filters, dict) or not set(filters) <= _SEARCH_FILTER_KEYS:
                return False
            try:
                if _scope_from_filters(filters) is not None:
                    pass
            except PermissionError:
                return False
        if 'top_k' in call.arguments and not _positive_int(call.arguments['top_k'], 100):
            return False
        return True
    if call.name == 'entity_lookup':
        if not set(call.arguments) <= {
                'knowledge_base_id', 'entity_id', 'relation_types', 'max_hops'}:
            return False
        if not _positive_int(call.arguments.get('entity_id'), 2**63 - 1):
            return False
        if 'max_hops' in call.arguments and not _positive_int(call.arguments['max_hops'], 2):
            return False
        relations = call.arguments.get('relation_types', [])
        return (isinstance(relations, list)
                and all(isinstance(item, str) and item.strip() for item in relations))
    if call.name == 'read_evidence':
        if set(call.arguments) - {'knowledge_base_id', 'chunk_id', 'include_adjacent', 'scope'}:
            return False
        if 'scope' in call.arguments and _validated_standard_scope(call.arguments['scope']) is None:
            return False
        return (
                isinstance(call.arguments.get('chunk_id'), str)
                and 1 <= len(call.arguments['chunk_id']) <= 160
                and type(call.arguments.get('include_adjacent', False)) is bool)
    if call.name == 'read_table':
        return (set(call.arguments) <= {'knowledge_base_id', 'chunk_id', 'row_start', 'row_end'}
                and isinstance(call.arguments.get('chunk_id'), str)
                and 1 <= len(call.arguments['chunk_id']) <= 160
                and _positive_int(call.arguments.get('row_start', 1), 10000)
                and _positive_int(call.arguments.get('row_end', 100), 10000)
                and call.arguments.get('row_start', 1) <= call.arguments.get('row_end', 100))
    if call.name == 'preview_region':
        box = call.arguments.get('bbox')
        return (set(call.arguments) <= {'knowledge_base_id', 'version_id', 'page', 'bbox'}
                and _positive_int(call.arguments.get('version_id'), 2**63 - 1)
                and _positive_int(call.arguments.get('page'), 200000)
                and isinstance(box, list) and len(box) == 4
                and all(type(value) in {int, float} and math.isfinite(value)
                        and 0 <= value <= 1 for value in box)
                and box[0] < box[2] and box[1] < box[3])
    if call.name == 'table_calculate':
        return (set(call.arguments) <= {
                    'knowledge_base_id', 'chunk_id', 'operation', 'column', 'row_start', 'row_end',
                }
                and isinstance(call.arguments.get('chunk_id'), str)
                and 1 <= len(call.arguments['chunk_id']) <= 160
                and call.arguments.get('operation') == 'sum'
                and _positive_int(call.arguments.get('column', 1), 10000)
                and _positive_int(call.arguments.get('row_start', 1), 10000)
                and _positive_int(call.arguments.get('row_end', 10000), 10000)
                and call.arguments.get('row_start', 1) <= call.arguments.get('row_end', 10000))
    return False


def _scope_ids(scope):
    if type(scope) is not frozenset or not scope:
        return None
    ids = set()
    for item in scope:
        match = _SCOPE.fullmatch(item) if isinstance(item, str) else None
        if match is None:
            return None
        ids.add(int(match.group(1)))
    return ids


def _resource_scope_ids(value):
    """Extract explicit KB bindings from a resource URL/URI.

    Plain text is intentionally ignored.  A URL returned as a typed resource
    field is metadata, not an authorization grant, and its KB binding must be
    inside the effective scope.
    """
    if not isinstance(value, str) or not value.strip():
        return set()
    text = value.strip()
    found = set()
    for pattern in (
            r'(?:^|[/?#&:_-])kb(?:s)?[/:=_-]([1-9][0-9]*)(?:$|[/?#&:_-])',
            r'(?:^|[?&])(?:knowledge_base_id|knowledgebase_id|kb_id)=([1-9][0-9]*)(?:&|$)',
    ):
        found.update(int(item) for item in re.findall(pattern, text, flags=re.IGNORECASE))
    return found


def validate_tool_result(result, *, scope):
    """Reject malformed or cross-KB MCP output before it reaches the agent.

    The remote server is untrusted: an answer or URL mentioning another
    knowledge base cannot expand the caller's scope.  Unbound text remains
    valid because ordinary evidence text may contain numbers that resemble
    identifiers; only typed resource metadata is checked.
    """
    allowed = _scope_ids(scope)
    if allowed is None or not isinstance(result, dict):
        return False

    def walk(value, key=''):
        normalized = _normalized_key(key) if isinstance(key, str) else ''
        if isinstance(value, dict):
            for child_key, child in value.items():
                child_normalized = _normalized_key(child_key) if isinstance(child_key, str) else ''
                if child_normalized in _KB_KEYS:
                    values = child if isinstance(child, (list, tuple, set)) else [child]
                    for item in values:
                        if type(item) is bool:
                            return False
                        if isinstance(item, str) and item.isdigit():
                            item = int(item)
                        if type(item) is not int or item not in allowed:
                            return False
                if child_normalized in _RESOURCE_KEYS:
                    resource_ids = _resource_scope_ids(child)
                    if resource_ids and not resource_ids.issubset(allowed):
                        return False
                if not walk(child, child_key):
                    return False
            return True
        if isinstance(value, list):
            return all(walk(item, key) for item in value)
        if isinstance(value, tuple):
            return all(walk(item, key) for item in value)
        # A resource string nested under a typed resource field is checked by
        # its parent.  Do not inspect arbitrary evidence text.
        if normalized in _RESOURCE_KEYS:
            ids = _resource_scope_ids(value)
            return not ids or ids.issubset(allowed)
        return True

    return walk(result)


class ToolPolicy:
    allowed = frozenset({
        'search', 'pdf_search', 'read_evidence',
        *(['entity_lookup'] if settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED else []),
        'read_table', 'preview_region', 'table_calculate',
    })

    def __init__(self, max_calls=8):
        if not _positive_int(max_calls, 32):
            raise ValueError('Invalid budget')
        self.max_calls, self.calls = max_calls, 0

    def authorize(self, call, *, audience=None, scope=None):
        if self.calls >= self.max_calls or not validate_tool_call(
                call, audience=audience, scope=scope):
            return False
        self.calls += 1
        return True


def _output_values(value, key):
    """Collect typed output fields without letting malformed data reach ORM.

    Tool results normally arrive as JSON, but local adapters and test doubles
    can return arbitrary Python objects.  A list/dict value under a reference
    field is not a valid document id and must become the same closed
    authorization failure as a malformed scalar.  The depth cap also keeps a
    bad cyclic object from turning an authorization check into recursion.
    """
    def walk(item, depth=0):
        if depth > 10:
            raise PermissionError('Tool output is no longer permitted')
        values = set()
        if isinstance(item, dict):
            if key in item:
                candidate = item[key]
                try:
                    values.add(candidate)
                except TypeError as exc:
                    raise PermissionError('Tool output is no longer permitted') from exc
            for child in item.values():
                values.update(walk(child, depth + 1))
        elif isinstance(item, (list, tuple)):
            for child in item:
                values.update(walk(child, depth + 1))
        return values

    return walk(value)


def execute_tool_call(call, *, user):
    result = _execute_tool_call(call, user=user)
    validate_current_output(result, user=user, library_id=call.arguments['knowledge_base_id'])
    return result


def validate_current_output(result, *, user, library_id):
    """直接执行和持久结果重放共用同一来源当前真值门禁。"""
    from documents.models import DocumentVersion
    from ingestion.models import ContentChunk
    from knowledge_bases.services import visible_to
    versions = _output_values(result, 'version_id')
    references = _output_values(result, 'chunk_id')
    # Tool implementations are trusted application code today, but an MCP
    # result is not.  Parse evidence references before building an ORM filter;
    # malformed values must become a closed authorization failure rather than
    # an IndexError/ValueError that could turn into a 500 response.
    evidence_ids = []
    for reference in references:
        match = re.fullmatch(r'evidence:([1-9][0-9]{0,18})', reference) \
            if isinstance(reference, str) else None
        if match is None:
            raise PermissionError('Tool output is no longer permitted')
        evidence_id = int(match.group(1))
        if evidence_id >= 2**63:
            raise PermissionError('Tool output is no longer permitted')
        evidence_ids.append(evidence_id)
    version_ids = set()
    for version_id in versions:
        if type(version_id) is not int or not 0 < version_id < 2**63:
            raise PermissionError('Tool output is no longer permitted')
        version_ids.add(version_id)
    chunks = list(ContentChunk.objects.filter(
        pk__in=evidence_ids, is_current=True,
        version__deletion_request__isnull=True,
        version__status=DocumentVersion.Status.SEARCHABLE,
        version__document__knowledge_base_id=library_id))
    current_references = {chunk.evidence_reference for chunk in chunks}
    current = set(DocumentVersion.objects.filter(
        pk__in=version_ids, status=DocumentVersion.Status.SEARCHABLE,
        deletion_request__isnull=True,
        document__knowledge_base_id=library_id).values_list('pk', flat=True))
    if (current_references != references or current != version_ids
            or not visible_to(user, 'read').filter(pk=library_id).exists()):
        raise PermissionError('Tool output is no longer permitted')
    _validate_standard_results(result, user=user, library_id=library_id)
    return sorted(version_ids | {chunk.version_id for chunk in chunks})


def _validate_standard_results(result, *, user, library_id):
    """Rebuild governed source context before a tool result is replayed."""
    rows = result.get('results', result.get('evidence', [])) if isinstance(result, dict) else []
    if not isinstance(rows, list):
        raise PermissionError('Tool output is no longer permitted')
    from retrieval.services import standard_search_contexts
    for row in rows:
        if not isinstance(row, dict) or 'version_id' not in row:
            continue
        context = row.get('standard_context')
        if not isinstance(context, dict) or context.get('status') == 'normal':
            continue
        binding = context.get('binding')
        if binding is None and context.get('status') == 'legacy_unreviewed':
            continue
        binding = binding or {}
        project_id = binding.get('project_id')
        region_code = binding.get('region_code')
        purpose_code = binding.get('purpose_code')
        as_of = binding.get('as_of')
        if not (type(project_id) is int and isinstance(region_code, str)
                and isinstance(purpose_code, str) and isinstance(as_of, str)):
            raise PermissionError('Tool output is no longer permitted')
        current = standard_search_contexts(
            user, [row['version_id']], knowledge_base_ids=[library_id],
            applicable_project_ids=[project_id], region_code=region_code,
            purpose_code=purpose_code, as_of=parse_datetime(as_of))
        if current.get(row['version_id']) != context:
            raise PermissionError('Tool output is no longer permitted')


def _read_standard_context(user, version_id, library_id, scope):
    from retrieval.services import standard_search_contexts
    current = standard_search_contexts(
        user, [version_id], knowledge_base_ids=[library_id],
        applicable_project_ids=([scope['applicable_project_id']] if scope else None),
        region_code=scope.get('region_code') if scope else None,
        purpose_code=scope.get('purpose_code') if scope else None,
        as_of=scope.get('as_of') if scope else None)
    context = current.get(version_id)
    if context is None or context.get('status') == 'unavailable':
        raise PermissionError('Evidence is no longer permitted')
    return context


def _execute_tool_call(call, *, user):
    """Execute one bounded, read-only tool after the same authorization check."""
    from django.db.models import Q
    from documents.models import DocumentVersion
    from ingestion.models import ContentChunk
    from knowledge_bases.services import visible_to
    from retrieval.services import search

    if (not isinstance(call, ToolCall) or not isinstance(call.arguments, dict)
            or not getattr(user, 'is_authenticated', False)):
        raise PermissionError('Tool call is not permitted')
    knowledge_base_id = call.arguments.get('knowledge_base_id')
    scope = frozenset({f'kb:{knowledge_base_id}'})
    if not validate_tool_call(call, audience='mcp-rag', scope=scope):
        raise PermissionError('Tool call is not permitted')
    if not visible_to(user, 'read').filter(pk=knowledge_base_id).exists():
        raise PermissionError('Tool call is not permitted')

    if call.name in {'search', 'pdf_search'}:
        filters = call.arguments.get('filters') or {}
        standard_scope = _scope_from_filters(filters)
        rows = search(
            user, call.arguments['q'], call.arguments.get('top_k', 20),
            knowledge_base_ids=[knowledge_base_id],
            standard_number=filters.get('standard_number'),
            equipment_tag=filters.get('equipment_tag'),
            discipline=filters.get('discipline'),
            content_category=filters.get('content_category'),
            version=filters.get('version'),
            applicable_project_ids=(
                [standard_scope['applicable_project_id']] if standard_scope else None),
            region_code=standard_scope.get('region_code') if standard_scope else None,
            purpose_code=standard_scope.get('purpose_code') if standard_scope else None,
            as_of=standard_scope.get('as_of') if standard_scope else None,
        )
        return {'results': [
            {'chunk_id': row.evidence_reference, 'version_id': row.version_id,
             'text': row.text, 'locator': row.locator,
             'content_kind': row.content_kind,
             **({'standard_context': row.standard_context}
                if hasattr(row, 'standard_context') else {})}
            for row in rows
        ], 'truncated': len(rows) >= call.arguments.get('top_k', 20)}

    if call.name == 'entity_lookup':
        from knowledge_graph.models import Entity
        from knowledge_graph.services import subgraph
        if not Entity.objects.filter(
                pk=call.arguments['entity_id'], knowledge_base_id=knowledge_base_id).exists():
            raise LookupError('Evidence not found')
        graph = subgraph(user, call.arguments['entity_id'],
                         call.arguments.get('max_hops', 1),
                         knowledge_base_id=knowledge_base_id,
                         relation_types=call.arguments.get('relation_types'))
        return graph

    reference = call.arguments.get('chunk_id', '')
    identity = re.fullmatch(r'evidence:([1-9][0-9]*)', reference)
    query = ContentChunk.objects.filter(
        **({'pk': int(identity.group(1))} if identity else {'chunk_id': reference}),
        version__document__knowledge_base_id=knowledge_base_id)
    # Legacy names are accepted only while unambiguous across all generations.
    if not identity and query.count() > 1:
        raise LookupError('Evidence reference is ambiguous')
    chunk = (query.select_related('version__document')
             .filter(
                     is_current=True,
                     version__deletion_request__isnull=True,
                     version__document__knowledge_base_id=knowledge_base_id,
                     version__status=DocumentVersion.Status.SEARCHABLE).first())
    if call.name in {'read_evidence', 'read_table', 'table_calculate'} and not chunk:
        raise LookupError('Evidence not found')

    if call.name == 'read_evidence':
        standard_scope = _validated_standard_scope(call.arguments.get('scope'))
        if standard_scope is None and 'scope' in call.arguments:
            raise PermissionError('Tool call is not permitted')
        if standard_scope is None:
            standard_scope = {}
        return {'chunk_id': chunk.evidence_reference, 'version_id': chunk.version_id,
                'text': chunk.text, 'context_text': '',
                # Keep source-backed structural context separate from any
                # generated contextual-retrieval prefix.
                'context_header': chunk.context_header,
                'locator': chunk.locator, 'source_spans': chunk.source_spans,
                'content_kind': chunk.content_kind,
                'table_data': chunk.table_data,
                'standard_context': _read_standard_context(
                    user, chunk.version_id, knowledge_base_id, standard_scope)}
    if call.name == 'read_table':
        if chunk.content_kind != 'table':
            raise ValueError('Evidence is not a table')
        rows = chunk.table_data.get('rows', [])
        start = call.arguments.get('row_start', 1) - 1
        end = call.arguments.get('row_end', 100)
        metadata = chunk.table_data
        refs = metadata.get('row_cell_refs', [])
        selected_refs = {address for row in refs[start:end] for address in row} if isinstance(refs, list) else set()
        return {'chunk_id': chunk.evidence_reference, 'version_id': chunk.version_id,
                'rows': rows[start:end], 'locator': chunk.locator,
                'source_spans': chunk.source_spans, 'context_header': chunk.context_header,
                **({'row_cell_refs': refs[start:end], 'row_numbers': metadata.get('row_numbers', [])[start:end],
                    'cells': [cell for cell in metadata.get('cells', []) if cell.get('cell') in selected_refs],
                    'headers': metadata.get('headers', []), 'header_cells': metadata.get('header_cells', []),
                    'header_status': metadata.get('header_status', 'unconfirmed'),
                    'table_definition': metadata.get('table_definition')}
                   if metadata.get('kind') == 'xlsx_rows' else {})}
    if call.name == 'table_calculate':
        if chunk.content_kind != 'table':
            raise ValueError('Evidence is not a table')
        column = call.arguments.get('column', 1) - 1
        values = []
        cells = []
        units = set()
        source_columns = set()
        rows = chunk.table_data.get('rows', [])
        start = call.arguments.get('row_start', 1)
        end = call.arguments.get('row_end', len(rows))
        if not rows or not 1 <= start <= end <= min(len(rows), 10000):
            raise ValueError('Invalid calculation range')
        for index in range(start - 1, end):
            row = rows[index]
            if (not isinstance(row, list) or column >= len(row)
                    or not isinstance(row[column], str) or len(row[column]) > 128):
                raise ValueError('Calculation requires explicit numeric cells')
            source_cell = None
            refs = chunk.table_data.get('row_cell_refs')
            if refs is None and chunk.table_data.get('kind') == 'xlsx_rows':
                raise ValueError('Calculation source coordinates are missing')
            if refs is not None:
                if (not isinstance(refs, list) or len(refs) != len(rows) or not isinstance(refs[index], list)
                        or column >= len(refs[index]) or not isinstance(refs[index][column], str)):
                    raise ValueError('Calculation source coordinates are invalid')
                address = refs[index][column]
                matches = [cell for cell in chunk.table_data.get('cells', []) if isinstance(cell, dict)
                           and cell.get('cell') == address and cell.get('sheet') == chunk.table_data.get('sheet')]
                if len(matches) != 1 or not re.fullmatch(r'[A-Z]{1,3}[1-9][0-9]{0,6}', address):
                    raise ValueError('Calculation source coordinates are invalid')
                source_cell = matches[0]
                number_format = source_cell.get('number_format')
                if not isinstance(number_format, dict) or number_format.get('status') != 'general':
                    raise ValueError('Calculation number format is unverified')
                numbers = chunk.table_data.get('row_numbers')
                if (not isinstance(numbers, list) or len(numbers) != len(rows)
                        or type(numbers[index]) is not int or int(re.search(r'[0-9]+$', address).group()) != numbers[index]):
                    raise ValueError('Calculation source coordinates are invalid')
                if source_cell.get('value') != row[column] or source_cell.get('value_status') != 'literal':
                    raise ValueError('Calculation source value is unverified')
                source_columns.add(re.match(r'[A-Z]+', address).group())
                if len(source_columns) != 1:
                    raise ValueError('Calculation column coordinates differ')
            match = re.fullmatch(
                r'\s*([-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|[-+]?\.\d+)'
                r'\s*(MPa|kPa|Pa|bar|mm|cm|km|m|kg|g|s|h|L|m3|m³|%|°C|℃)?\s*', row[column])
            if not match:
                raise ValueError('Ambiguous or nonnumeric calculation cell')
            values.append(Decimal(match.group(1).replace(',', '')))
            units.add(match.group(2) or '')
            cells.append({'row': index + 1, 'column': column + 1, 'text': row[column],
                          **({'sheet': source_cell['sheet'], 'cell': source_cell['cell']} if source_cell else {})})
        if len(units) != 1:
            raise ValueError('Calculation units differ')
        with localcontext() as context:
            context.prec = 160
            total = sum(values, Decimal(0))
        unit = units.pop()
        return {'operation': 'sum', 'value': float(total), 'exact_value': str(total),
                'unit': unit, 'unit_status': 'explicit' if unit else 'unspecified',
                'context_header': chunk.context_header,
                'inputs': [str(value) for value in values], 'cells': cells,
                'chunk_id': chunk.evidence_reference, 'version_id': chunk.version_id,
                'locator': chunk.locator, 'source_spans': chunk.source_spans}
    if call.name == 'preview_region':
        version = (DocumentVersion.objects.select_related('document')
                   .filter(pk=call.arguments['version_id'],
                           document__knowledge_base_id=knowledge_base_id,
                           deletion_request__isnull=True,
                           status=DocumentVersion.Status.SEARCHABLE).first())
        if not version:
            raise LookupError('Evidence not found')
        from ingestion.models import ParseArtifact
        artifact = ParseArtifact.objects.filter(
            task__version=version, task__parser='pdf',
            source_sha256=version.sha256,
            quality_status__in=['ready', 'approved'],
            chunks__is_current=True,
        ).order_by('-pk').first()
        if artifact is None or not isinstance(artifact.processing_record, dict):
            raise LookupError('Evidence not found')
        pages = artifact.processing_record.get('pages', [])
        page = next((item for item in pages
                     if isinstance(item, dict)
                     and item.get('page') == call.arguments['page']), None) if isinstance(pages, list) else None
        if page is None:
            raise LookupError('Evidence not found')
        return {'version_id': version.pk, 'page': call.arguments['page'],
                'page_label': page.get('page_label'),
                'bbox': call.arguments['bbox'],
                'quality_status': artifact.quality_status,
                'quality_flags': artifact.quality_flags,
                'parser_version': artifact.parser_version,
                'metadata_available': True,
                'preview_available': False}
    raise PermissionError('Tool call is not permitted')
