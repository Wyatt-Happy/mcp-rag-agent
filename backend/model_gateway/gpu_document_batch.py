"""Private document batch transport for the verified BF16 service contract."""
import http.client
import json
import math
from threading import Event, Thread
from time import monotonic

from django.views.decorators.debug import sensitive_variables

from .configuration import EMBEDDING_GEMMA_DIMENSION, EMBEDDING_GEMMA_GPU_CONTRACT
from .embeddings import (
    HTTPEmbeddingClient, MAX_EMBEDDING_REQUEST_BYTES, _EmbeddingResponseSocket,
    _check_embedding_execution, _embedding_json_object,
)
from .gateway import _StreamTransport


GPU_DOCUMENT_BATCH_CONTRACT_SHA256 = EMBEDDING_GEMMA_GPU_CONTRACT
MAX_BATCH_ITEMS = 16
_MAX_RESPONSE_BYTES = 1024 * 1024
_MAX_INPUT_TOKENS = 8192


@sensitive_variables('client', 'texts', 'body', 'headers', 'raw', 'payload')
def document_batch(client, texts, *, deadline=None, cancelled=None):
    try:
        valid_deadline = deadline is None or type(deadline) in (float, int) and math.isfinite(deadline)
    except OverflowError:
        valid_deadline = False
    if (not GPU_DOCUMENT_BATCH_CONTRACT_SHA256 or not isinstance(client, HTTPEmbeddingClient)
            or client.provider != 'sentence_transformers'
            or client.contract_sha256 != GPU_DOCUMENT_BATCH_CONTRACT_SHA256
            or not isinstance(texts, list) or not 1 <= len(texts) <= MAX_BATCH_ITEMS
            or any(not isinstance(text, str) or not text.strip() for text in texts)
            or not valid_deadline
            or cancelled is not None and not callable(getattr(cancelled, 'is_set', None))):
        raise ValueError('embedding_batch_input_invalid')
    _check_embedding_execution(deadline, cancelled)
    if sum(map(len, texts)) > MAX_EMBEDDING_REQUEST_BYTES:
        raise ValueError('embedding_batch_input_too_large')
    try:
        body = json.dumps({'model': client.model, 'input': texts, 'input_type': 'document',
                           'encoding_format': 'float'}, ensure_ascii=False).encode('utf-8')
    except UnicodeEncodeError:
        raise ValueError('embedding_batch_input_invalid') from None
    if len(body) > MAX_EMBEDDING_REQUEST_BYTES:
        raise ValueError('embedding_batch_input_too_large')

    transport, stop = _StreamTransport(), Event()
    expires = monotonic() + client.timeout
    if deadline is not None:
        expires = min(deadline, expires)

    def watch():
        while not stop.wait(0.05):
            if monotonic() >= expires or cancelled is not None and cancelled.is_set():
                transport.close()
                return

    watcher = Thread(target=watch, name='mra-embedding-transport', daemon=True)
    response = None
    watcher.start()
    try:
        remaining = expires - monotonic()
        if remaining <= 0:
            raise TimeoutError('embedding_deadline')
        headers = {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + client.token}
        response = transport.open(client._url('embeddings/batch', api=True), body, headers, remaining,
            response_socket=lambda sock: _EmbeddingResponseSocket(sock, expires, cancelled))
        raw = response.read(_MAX_RESPONSE_BYTES + 1)
        _check_embedding_execution(deadline, cancelled)
        if len(raw) > _MAX_RESPONSE_BYTES or transport.closed.is_set() or monotonic() >= expires:
            raise RuntimeError('embedding_upstream_unavailable')
    except TimeoutError:
        raise
    except (http.client.HTTPException, OSError, RuntimeError, ValueError):
        _check_embedding_execution(deadline, cancelled)
        raise RuntimeError('embedding_upstream_unavailable') from None
    finally:
        stop.set()
        transport.close()
        if response is not None:
            response.close()
        watcher.join(timeout=2)

    try:
        payload = json.loads(raw, object_pairs_hook=_embedding_json_object)
        if (not isinstance(payload, dict)
                or set(payload) != {'object', 'model', 'input_type', 'contract_sha256', 'data', 'usage'}
                or payload['object'] != 'list' or payload['model'] != client.model
                or payload['contract_sha256'] != client.contract_sha256 or payload['input_type'] != 'document'
                or not isinstance(payload['data'], list) or len(payload['data']) != len(texts)):
            raise ValueError
        vectors = []
        for index, row in enumerate(payload['data']):
            if (not isinstance(row, dict) or set(row) != {'object', 'index', 'embedding'}
                    or row['object'] != 'embedding' or type(row['index']) is not int or row['index'] != index):
                raise ValueError
            vector = row['embedding']
            if (not isinstance(vector, list) or len(vector) != EMBEDDING_GEMMA_DIMENSION
                    or any(type(value) not in (int, float) or not math.isfinite(value) for value in vector)
                    or abs(math.hypot(*vector) - 1) > 1e-3):
                raise ValueError
            vectors.append([float(value) for value in vector])
        usage = payload['usage']
        if (not isinstance(usage, dict) or set(usage) != {'prompt_tokens', 'total_tokens'}
                or type(usage['prompt_tokens']) is not int
                or not len(texts) <= usage['prompt_tokens'] <= len(texts) * _MAX_INPUT_TOKENS
                or type(usage['total_tokens']) is not int or usage['total_tokens'] != usage['prompt_tokens']):
            raise ValueError
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise RuntimeError('embedding_invalid_batch_response') from None
    _check_embedding_execution(deadline, cancelled)
    return vectors
