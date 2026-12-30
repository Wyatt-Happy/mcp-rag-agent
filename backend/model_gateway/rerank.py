"""Bounded cross-encoder rerank calls on the same private/approved transport as chat."""
import json
import math
import http.client
from threading import Event, Thread
from time import monotonic

from django.views.decorators.debug import sensitive_variables

from .gateway import HTTPModelClient, _StreamTransport

MAX_RERANK_RESPONSE_BYTES = 256 * 1024
RERANK_PROBE_QUERY = 'mcp-rag rerank connectivity probe'
RERANK_PROBE_DOCUMENTS = ['mcp-rag rerank probe document']
RERANK_ERROR_CODES = frozenset({
    'rerank_upstream_unavailable', 'rerank_deadline', 'rerank_cancelled',
    'rerank_configuration_changed', 'rerank_response_invalid',
    'rerank_source_changed',
})


class HTTPRerankClient(HTTPModelClient):
    """POST {base}/v1/rerank; scores come back aligned with the input order."""

    @sensitive_variables('query', 'documents', 'body', 'raw')
    def rerank(self, query, documents, *, timeout=None, cancelled=None):
        if (not isinstance(query, str) or not query.strip() or not isinstance(documents, list)
                or not documents or any(not isinstance(item, str) or not item.strip() for item in documents)
                or timeout is not None and (type(timeout) not in (int, float)
                    or not math.isfinite(timeout) or timeout <= 0)
                or cancelled is not None and not callable(getattr(cancelled, 'is_set', None))):
            raise ValueError('rerank_input_invalid')
        body = json.dumps({'model': self.model, 'query': query, 'documents': documents,
                           'top_n': len(documents)}, ensure_ascii=False).encode('utf-8')
        headers = {'Content-Type': 'application/json',
                   **({'Authorization': 'Bearer ' + self.token} if self.token else {})}
        transport, stop = _StreamTransport(), Event()
        expires = monotonic() + min(self.timeout, timeout if timeout is not None else self.timeout)

        def interruption():
            if cancelled is not None and cancelled.is_set():
                return 'rerank_cancelled'
            if monotonic() >= expires:
                return 'rerank_deadline'
            return None

        def watch_execution():
            while not stop.wait(.05):
                if interruption():
                    transport.close()
                    return

        watcher = Thread(target=watch_execution, name='mra-rerank-transport', daemon=True)
        watcher.start()
        response = None
        try:
            if cancelled is not None and cancelled.is_set():
                raise RuntimeError('rerank_cancelled')
            response = transport.open(self._url('rerank', api=True), body, headers,
                                      max(.001, expires - monotonic()))
            raw = response.read(MAX_RERANK_RESPONSE_BYTES + 1)
            if interruption():
                raise RuntimeError(interruption())
            response.close()
            transport.release(response)
            response = None
        except (http.client.HTTPException, OSError, ValueError):
            raise RuntimeError(interruption() or 'rerank_upstream_unavailable') from None
        except RuntimeError as error:
            code = interruption() or (str(error) if str(error) in (
                'rerank_cancelled', 'rerank_deadline') else 'rerank_upstream_unavailable')
            raise RuntimeError(code) from None
        finally:
            stop.set()
            if response is not None:
                response.close()
            transport.close()
            watcher.join(timeout=.2)
        try:
            if len(raw) > MAX_RERANK_RESPONSE_BYTES:
                raise ValueError
            rows = json.loads(raw).get('results')
            scores = [None] * len(documents)
            for row in rows:
                index, score = row['index'], row['relevance_score']
                if (type(index) is not int or not 0 <= index < len(documents) or scores[index] is not None
                        or type(score) not in (int, float) or not math.isfinite(score)):
                    raise ValueError
                scores[index] = float(score)
            if None in scores:
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError):
            raise RuntimeError('rerank_response_invalid') from None
        return scores
