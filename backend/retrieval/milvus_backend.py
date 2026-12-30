"""Private Milvus projection for one PostgreSQL index generation."""

import hashlib
import json
import math
from bisect import bisect_right
from collections import deque
from dataclasses import dataclass
from http.client import (
    BadStatusLine,
    HTTPConnection,
    HTTPException,
    HTTPSConnection,
    IncompleteRead,
    RemoteDisconnected,
    _CS_IDLE,
)
from ipaddress import IPv4Address, IPv4Network
from itertools import pairwise
from threading import Lock
from time import monotonic, sleep
from urllib.parse import urlsplit

from django.conf import settings

from .embedding_pipeline import EmbeddingPipelineError, checked_vector


_INT_FIELDS = ('chunk_id', 'generation_id', 'knowledge_base_id', 'version_id')
_IDENTITY_FIELDS = ('source_fingerprint', 'projection_fingerprint', 'embedding_version')
_LEXICAL_FIELDS = ('content', 'identifiers')
# Existing Jieba collections index spaces as ordinary terms. U+FDD0 is a
# Unicode noncharacter reserved here for internal query boundaries. New
# collections drop that boundary and whitespace via the same analyzer.
_QUERY_BOUNDARY = '\ufdd0'
_PROJECTION_FIELDS = _INT_FIELDS + _IDENTITY_FIELDS + _LEXICAL_FIELDS
_PRIVATE_NETWORKS = tuple(IPv4Network(value) for value in (
    '127.0.0.0/8', '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16',
))
_MAX_ID = (1 << 63) - 1
_MAX_TEMPLATE_ID = (1 << 53) - 1
_WRITE_BATCH = 256
_FILTER_BATCH = 20_000
_TEMPLATE_BATCH = 500_000
_COMPLEMENT_MIN_RANGES = 32
_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_MILVUS_POOL_MAX_PER_KEY = 4
_MILVUS_POOL_IDLE_TTL = 15.0
_MILVUS_POOL_LOCK = Lock()
_MILVUS_POOL: dict[tuple[str, str, int], deque[tuple[float, HTTPConnection]]] = {}


def _acquire_milvus_connection(scheme, host, port):
    key = (scheme, host, port)
    now = monotonic()
    with _MILVUS_POOL_LOCK:
        bucket = _MILVUS_POOL.get(key)
        while bucket:
            expires_at, conn = bucket.pop()
            if expires_at > now and conn.sock is not None and getattr(conn, '_HTTPConnection__state', None) == _CS_IDLE:
                return conn
            try:
                conn.close()
            except OSError:
                pass
    return None


def _release_milvus_connection(scheme, host, port, conn, response):
    if (conn is None or response is None or response.will_close or not response.isclosed()
            or conn.sock is None or getattr(conn, '_HTTPConnection__state', None) != _CS_IDLE):
        if conn is not None:
            conn.close()
        return
    key = (scheme, host, port)
    now = monotonic()
    evicted = None
    with _MILVUS_POOL_LOCK:
        bucket = _MILVUS_POOL.setdefault(key, deque())
        while bucket and bucket[0][0] <= now:
            _, stale = bucket.popleft()
            try:
                stale.close()
            except OSError:
                pass
        if len(bucket) >= _MILVUS_POOL_MAX_PER_KEY:
            _, evicted = bucket.popleft()
        bucket.append((now + _MILVUS_POOL_IDLE_TTL, conn))
    if evicted is not None:
        try:
            evicted.close()
        except OSError:
            pass


class MilvusIndexError(EmbeddingPipelineError):
    pass


@dataclass(frozen=True)
class MilvusHit:
    id: str
    fields: dict
    score: float


def _private_endpoint(url):
    try:
        parts = urlsplit(url)
        host = IPv4Address(parts.hostname)
        port = parts.port
        if (parts.scheme not in ('http', 'https') or parts.username is not None
                or parts.path not in ('', '/') or parts.query or parts.fragment
                or port == 0
                or not any(host in network for network in _PRIVATE_NETWORKS)):
            raise ValueError
    except (TypeError, ValueError, AttributeError):
        raise MilvusIndexError('milvus_endpoint_invalid') from None
    default_port = 443 if parts.scheme == 'https' else 80
    return parts.scheme, str(host), port if port is not None else default_port


def _positive_id(value):
    if type(value) is str and 0 < len(value) <= 19 and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 < value <= _MAX_ID:
        raise MilvusIndexError('milvus_identity_invalid')
    return value


def milvus_collection_name(generation):
    identity = hashlib.sha256(generation.created_at.isoformat().encode()).hexdigest()[:16]
    return (f'mra_kb_{_positive_id(generation.knowledge_base_id)}'
            f'_generation_{_positive_id(generation.pk)}_{identity}')


def _membership(field, ids, *, template_values=None):
    values = sorted(ids)
    ranges, sparse = [], []
    start = 0
    for end in range(1, len(values) + 1):
        if end < len(values) and values[end] == values[end - 1] + 1:
            continue
        first, last = values[start], values[end - 1]
        if first == last:
            sparse.append(first)
        else:
            predicate = f'({field} >= {first} and {field} <= {last})'
            # Compare against the minimum CSV bytes removed, allowing for OR.
            # A gap always ends the run, so a range cannot admit an extra ID.
            if (end - start) * (len(str(first)) + 1) > len(predicate) + len(' or '):
                ranges.append(predicate)
            else:
                sparse.extend(values[start:end])
        start = end
    if template_values is not None and len(ranges) >= _COMPLEMENT_MIN_RANGES:
        first, last = values[0], values[-1]
        missing_count = last - first + 1 - len(values)
        name = f'{field}_excluded'
        complement = f'({field} >= {first} and {field} <= {last} and {field} not in {{{name}}})'
        # Bound enumeration and use the complement only when its wire size
        # is smaller than just the positive ranges, before any sparse IDs.
        if (0 < first <= last <= _MAX_TEMPLATE_ID
                and 0 < missing_count <= min(_TEMPLATE_BATCH, len(values) // 4)
                and len(complement) + len(name) + 8 + missing_count * (len(str(last)) + 1)
                < sum(map(len, ranges))):
            template_values[name] = tuple(missing for left, right in pairwise(values)
                                          for missing in range(left + 1, right))
            return complement
    predicates = []
    if template_values is not None and len(sparse) >= _FILTER_BATCH:
        # The Milvus REST template decoder reads JSON numerics as float64.
        # Keep higher Int64 IDs in the literal DSL where they stay exact.
        safe_count = bisect_right(sparse, _MAX_TEMPLATE_ID)
        if safe_count >= _FILTER_BATCH:
            for start in range(0, safe_count, _TEMPLATE_BATCH):
                name = f'{field}_{start // _TEMPLATE_BATCH}'
                template_values[name] = tuple(sparse[start:min(start + _TEMPLATE_BATCH, safe_count)])
                predicates.append(f'{field} in {{{name}}}')
            sparse = sparse[safe_count:]
    predicates.extend(f"{field} in [{','.join(map(str, sparse[start:start + _FILTER_BATCH]))}]"
                      for start in range(0, len(sparse), _FILTER_BATCH))
    return '(' + ' or '.join(predicates + ranges) + ')'


def _projection(row):
    if not isinstance(row, dict) or not all(isinstance(row.get(name), str)
                                            for name in _IDENTITY_FIELDS + _LEXICAL_FIELDS):
        raise MilvusIndexError('milvus_projection_invalid')
    fields = {name: _positive_id(row.get(name)) for name in _INT_FIELDS[1:]}
    fields.update({name: row[name] for name in _IDENTITY_FIELDS + _LEXICAL_FIELDS})
    fields['chunk_id'] = _positive_id(row.get('chunk_id', row.get('id')))
    if 'id' in row and _positive_id(row['id']) != fields['chunk_id']:
        raise MilvusIndexError('milvus_identity_mismatch')
    return fields


def _projection_batches(rows, dimension, fields):
    """Bound both directions, allowing for escaped text and JSON vector floats."""
    batch = []
    size = 0
    for row in rows:
        projection = fields(row, row.metadata)
        lengths = [len(projection[name].encode()) for name in _LEXICAL_FIELDS]
        if max(lengths) > 65535:
            raise MilvusIndexError('milvus_text_field_too_large')
        # Each control byte can become six JSON characters. Reserve additional
        # space for the fixed identity fields and leave 25% transport headroom.
        cost = 2048 + 32 * dimension + 6 * sum(lengths)
        if batch and (len(batch) == _WRITE_BATCH or size + cost > _MAX_RESPONSE_BYTES * 3 // 4):
            yield batch
            batch = []
            size = 0
        batch.append((row, projection))
        size += cost
    if batch:
        yield batch


def _collection_definition(dimension):
    fields = [
        {'fieldName': name, 'dataType': 'Int64', **({'isPrimary': True} if name == 'chunk_id' else {})}
        for name in _INT_FIELDS
    ]
    fields.extend({'fieldName': name, 'dataType': 'VarChar', 'elementTypeParams': {'max_length': '256'}}
                  for name in _IDENTITY_FIELDS)
    analyzer = json.dumps({'tokenizer': 'jieba', 'filter': [
        'lowercase', {'type': 'stop', 'stop_words': [' ', '\n', '\r', '\r\n', '\t', '\u3000', _QUERY_BOUNDARY]},
    ]})
    for name in _LEXICAL_FIELDS:
        fields.extend((
            {'fieldName': name, 'dataType': 'VarChar', 'elementTypeParams': {
                'max_length': '65535', 'enable_analyzer': 'true', 'analyzer_params': analyzer}},
            {'fieldName': name + '_bm25', 'dataType': 'SparseFloatVector'},
        ))
    fields.append({'fieldName': 'embedding', 'dataType': 'FloatVector',
                   'elementTypeParams': {'dim': str(dimension)}})
    functions = [{'name': name + '_function', 'type': 'BM25', 'inputFieldNames': [name],
                  'outputFieldNames': [name + '_bm25'], 'params': {}} for name in _LEXICAL_FIELDS]
    indexes = [{'fieldName': 'embedding', 'indexName': 'embedding_hnsw', 'metricType': 'IP',
                'params': {'index_type': 'HNSW', 'M': 16, 'efConstruction': 200}}]
    indexes.extend({'fieldName': name + '_bm25', 'indexName': name + '_inverted', 'metricType': 'BM25',
                    'params': {'index_type': 'SPARSE_INVERTED_INDEX'}} for name in _LEXICAL_FIELDS)
    indexes.extend({'fieldName': name, 'indexName': name + '_sorted',
                    'params': {'index_type': 'STL_SORT'}} for name in _INT_FIELDS[1:])
    return {'autoID': False, 'enableDynamicField': False, 'fields': fields, 'functions': functions}, indexes


class MilvusIndex:
    def __init__(self, generation, *, deadline=None, cancelled=None):
        self._scheme, self._host, self._port = _private_endpoint(
            getattr(settings, 'MCP_RAG_RETRIEVAL_MILVUS_URL', ''))
        self._token = getattr(settings, 'MCP_RAG_RETRIEVAL_MILVUS_TOKEN', '')
        self._generation = generation
        self._name = milvus_collection_name(generation)
        self._deadline = deadline
        self._cancelled = cancelled

    def _check(self):
        if ((self._cancelled is not None and self._cancelled.is_set())
                or (self._deadline is not None and monotonic() >= self._deadline)):
            raise TimeoutError('search_deadline')

    def _post(self, path, **payload):
        self._check()
        searching = path == 'entities/hybrid_search'
        timeout = 120 if self._deadline is None else max(0.001, self._deadline - monotonic())
        if searching:
            # Keep the handshake bounded independently of search execution.
            timeout = min(timeout, 120, settings.MCP_RAG_EXECUTION_TIMEOUT_SECONDS)
        headers = {'Content-Type': 'application/json', 'Accept-Type-Allow-Int64': 'true'}
        if self._token:
            headers['Authorization'] = 'Bearer ' + self._token
        body = json.dumps({'collectionName': self._name, **payload}, ensure_ascii=False,
                          allow_nan=False, separators=(',', ':')).encode()
        connection_type = HTTPSConnection if self._scheme == 'https' else HTTPConnection
        for attempt in range(2):
            pooled = _acquire_milvus_connection(self._scheme, self._host, self._port) if attempt == 0 else None
            reused = pooled is not None
            connection = pooled if reused else connection_type(self._host, self._port, timeout=timeout)
            response = None
            keep_alive = False
            try:
                req_timeout = timeout
                if searching:
                    if not reused:
                        connection.connect()
                    self._check()
                    req_timeout = settings.MCP_RAG_EXECUTION_TIMEOUT_SECONDS
                    if self._deadline is not None:
                        req_timeout = min(req_timeout, max(0.001, self._deadline - monotonic()))
                    connection.sock.settimeout(req_timeout)
                elif reused and connection.sock is not None:
                    connection.sock.settimeout(req_timeout)
                headers['Request-Timeout'] = str(math.ceil(req_timeout))
                connection.request('POST', '/v2/vectordb/' + path, body, headers)
                response = connection.getresponse()
                if response.status == 429 or 500 <= response.status <= 599:
                    raise MilvusIndexError('milvus_transport_unavailable')
                if response.status != 200:
                    raise MilvusIndexError('milvus_http_failed')
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
                if len(raw) > _MAX_RESPONSE_BYTES:
                    raise MilvusIndexError('milvus_response_too_large')
                result = json.loads(raw)
                response.close()
                keep_alive = True
                break
            except (RemoteDisconnected, BadStatusLine, BrokenPipeError, ConnectionResetError):
                if reused and attempt == 0:
                    continue
                self._check()
                raise MilvusIndexError('milvus_transport_unavailable') from None
            except MilvusIndexError:
                raise
            except TimeoutError:
                self._check()
                raise MilvusIndexError('milvus_request_timeout') from None
            except (OSError, IncompleteRead):
                self._check()
                raise MilvusIndexError('milvus_transport_unavailable') from None
            except (HTTPException, ValueError, TypeError):
                raise MilvusIndexError('milvus_request_failed') from None
            finally:
                if keep_alive:
                    _release_milvus_connection(self._scheme, self._host, self._port, connection, response)
                else:
                    if response is not None:
                        response.close()
                    connection.close()
        self._check()
        if not isinstance(result, dict) or type(result.get('code')) is not int or result['code'] != 0:
            raise MilvusIndexError('milvus_operation_failed')
        return result.get('data')

    def _count(self, expression=None):
        filter_options = {'filter': expression} if expression is not None else {}
        result = self._post('entities/query', outputFields=['count(*)'], consistencyLevel='Strong',
                            **filter_options)
        if isinstance(result, list) and len(result) == 1 and isinstance(result[0], dict):
            count = result[0].get('count(*)')
            if (type(count) is int and count == 0) or count == '0':
                return 0
            return _positive_id(count)
        raise MilvusIndexError('milvus_count_invalid')

    def build(self, rows, *, dimension, fields, recheck, write_finished=None):
        """Create or replace this SQL-locked unpublished generation's collection."""
        if self._generation.status != 'building':
            raise MilvusIndexError('milvus_generation_immutable')
        if not rows:
            return
        if type(dimension) is not int or not 0 < dimension <= 4096:
            raise MilvusIndexError('milvus_dimension_invalid')

        recheck(force=True)
        if self._collection_exists():
            self._post('collections/drop')
        schema, indexes = _collection_definition(dimension)
        self._post('collections/create', schema=schema, indexParams=indexes,
                   params={'consistencyLevel': 'Strong'})
        self._write(rows, dimension=dimension, fields=fields, recheck=recheck, upsert=False)

        self._post('collections/flush')
        if write_finished is not None:
            write_finished()
        # Strong read visibility is sufficient even for small segments served
        # before background HNSW construction or compaction has finished.
        ready_by = monotonic() + 180
        while monotonic() < ready_by:
            recheck()
            state = self._post('collections/get_load_state')
            if not isinstance(state, dict):
                raise MilvusIndexError('milvus_collection_check_failed')
            if state.get('loadState') == 'LoadStateLoaded' and self._count() == len(rows):
                recheck(force=True)
                return
            sleep(1)
        raise MilvusIndexError('milvus_collection_not_ready')

    def _collection_exists(self):
        result = self._post('collections/has')
        if not isinstance(result, dict) or type(result.get('has')) is not bool:
            raise MilvusIndexError('milvus_collection_check_failed')
        return result['has']

    def delete_version(self, version_id):
        """Delete one version in this exact Milvus generation and prove query absence."""
        if self._generation.index_backend != 'milvus':
            raise MilvusIndexError('milvus_generation_backend_mismatch')
        version_id = _positive_id(version_id)
        if not self._collection_exists():
            return
        expression = (f'generation_id == {_positive_id(self._generation.pk)} and '
                      f'knowledge_base_id == {_positive_id(self._generation.knowledge_base_id)} and '
                      f'version_id == {version_id}')
        self._post('entities/delete', filter=expression)
        if self._count(expression) != 0:
            raise MilvusIndexError('milvus_version_still_indexed')

    def upsert(self, rows, *, dimension, fields, recheck):
        """Stage new SQL chunk IDs. The caller holds the generation lock and checks existing IDs."""
        if self._generation.status != 'active':
            raise MilvusIndexError('milvus_generation_not_active')
        if self._generation.index_backend != 'milvus':
            raise MilvusIndexError('milvus_generation_backend_mismatch')
        if (type(dimension) is not int or not 0 < dimension <= 4096
                or dimension != self._generation.embedding_dimension):
            raise MilvusIndexError('milvus_dimension_invalid')
        if not rows:
            return

        recheck(force=True)
        # Milvus acknowledges the WAL append. Keep growing segments available
        # to strong reads and let Milvus seal and index them in the background.
        self._write(rows, dimension=dimension, fields=fields, recheck=recheck, upsert=True)
        recheck(force=True)

    def _write(self, rows, *, dimension, fields, recheck, upsert):
        operation = 'upsert' if upsert else 'insert'
        count_field = operation + 'Count'
        for projections in _projection_batches(rows, dimension, fields):
            recheck()
            batch = []
            for row, projection in projections:
                if (projection['chunk_id'] != row.chunk_id or projection['generation_id'] != self._generation.pk
                        or projection['knowledge_base_id'] != self._generation.knowledge_base_id):
                    raise MilvusIndexError('milvus_identity_mismatch')
                batch.append({**projection, 'embedding': checked_vector(row.embedding, dimension)})
            result = self._post('entities/' + operation, data=batch)
            if (not isinstance(result, dict) or type(result.get(count_field)) is not int
                    or result[count_field] != len(batch)):
                raise MilvusIndexError(f'milvus_{operation}_incomplete')

    def verify(self, rows, *, fields):
        """Match the persisted collection to the indexed SQL projection and its vectors."""
        return self._count() == len(rows) and self.verify_delta(rows, fields=fields)

    def verify_delta(self, rows, *, fields):
        """Re-read the exact staged rows, including all scalar fields and vectors."""
        dimension = self._generation.embedding_dimension
        for batch in _projection_batches(rows, dimension, fields):
            expected = {row.chunk_id: (row, projection) for row, projection in batch}
            if len(expected) != len(batch):
                return False
            records = self._post('entities/query', filter=_membership('chunk_id', expected),
                                 outputFields=[*_PROJECTION_FIELDS, 'embedding'],
                                 limit=len(batch), consistencyLevel='Strong')
            if not isinstance(records, list) or len(records) != len(expected):
                return False
            for record in records:
                projection = _projection(record)
                item = expected.pop(projection['chunk_id'], None)
                if item is None or projection != item[1]:
                    return False
                actual = checked_vector(record.get('embedding'), dimension)
                vector = checked_vector(item[0].embedding, dimension)
                if any(not math.isclose(left, right, rel_tol=1e-6, abs_tol=1e-7)
                       for left, right in zip(actual, vector)):
                    return False
            if expected:
                return False
        return True

    def query(self, *, words, identifiers, vector, version_ids, chunk_ids, topk, alias_words=''):
        self._check()
        versions = {_positive_id(value) for value in version_ids}
        chunks = {_positive_id(value) for value in chunk_ids}
        if not versions or not chunks:
            return []
        if type(topk) is not int or not 1 <= topk <= 100:
            raise MilvusIndexError('milvus_limit_invalid')
        generation_id = _positive_id(self._generation.pk)
        kb_id = _positive_id(self._generation.knowledge_base_id)
        template_values = {}
        expression = ' and '.join((
            f'generation_id == {generation_id}', f'knowledge_base_id == {kb_id}',
            _membership('version_id', versions, template_values=template_values),
            _membership('chunk_id', chunks, template_values=template_values),
        ))
        common = {'limit': topk, 'filter': expression}
        branches = [{'annsField': name + '_bm25', 'data': [value], 'metricType': 'BM25', **common}
                    for name, value in zip(_LEXICAL_FIELDS, (words, identifiers)) if value]
        if alias_words:
            branches.append({'annsField': 'content_bm25', 'data': [alias_words],
                             'metricType': 'BM25', **common})
        # A single published version can span many chunks. Use the eligible
        # chunk count to pick the search breadth measured on the million-row index.
        if len(chunks) >= 100_000:
            ef = 2048
        elif len(chunks) > 2_000:
            ef = 1024
        else:
            ef = 512
        branches.append({'annsField': 'embedding',
                         'data': [checked_vector(vector, self._generation.embedding_dimension)],
                         'metricType': 'IP', 'params': {'ef': ef, 'radius': 1e-6}, **common})
        if template_values:
            for branch in branches:
                branch['exprParams'] = template_values.copy()
        records = self._post('entities/hybrid_search', search=branches, limit=topk,
                             outputFields=list(_PROJECTION_FIELDS), consistencyLevel='Strong',
                             rerank={'strategy': 'rrf', 'params': {'k': 60}})
        if not isinstance(records, list) or len(records) > topk:
            raise MilvusIndexError('milvus_query_response_invalid')
        hits = []
        for record in records:
            projection = _projection(record)
            chunk_id = projection['chunk_id']
            if (projection['generation_id'] != generation_id or projection['knowledge_base_id'] != kb_id
                    or projection['version_id'] not in versions or chunk_id not in chunks):
                raise MilvusIndexError('milvus_query_scope_mismatch')
            score = record.get('distance')
            if type(score) not in (int, float) or not -math.inf < score < math.inf:
                raise MilvusIndexError('milvus_query_response_invalid')
            hits.append(MilvusHit(str(chunk_id), projection, float(score)))
        return hits
