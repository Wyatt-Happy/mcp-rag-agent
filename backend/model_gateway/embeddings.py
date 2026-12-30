"""Bounded private embeddings bound to an immutable provider and model profile."""
import hashlib
import http.client
import io
import json
import math
import re
import socket
from threading import Event, Thread
from time import monotonic

from django.views.decorators.debug import sensitive_variables

from .configuration import (EMBEDDING_GEMMA_DIMENSION, EMBEDDING_GEMMA_FIELDS,
                            EMBEDDING_GEMMA_POLICY, FIELDS,
                            _is_embedding_write_profile, client_from_configuration, validate_configuration)
from .dependencies import EMBEDDING_WRITE_PURPOSE, SNAPSHOT_FIELDS, snapshot_is_current
from .gateway import _PrivateModelEndpoint, _StreamTransport
from .models import ModelConfiguration


MAX_EMBEDDING_REQUEST_BYTES = 1024 * 1024
MAX_EMBEDDING_RESPONSE_BYTES = 256 * 1024
MAX_EMBEDDING_DIMENSIONS = 4096
EMBEDDING_PROBE_TEXT = 'mcp-rag internal embedding connectivity probe.'


def _embedding_profile(snapshot):
    public_fields = FIELDS - {'secret_ref'}
    if isinstance(snapshot, dict) and snapshot.get('provider') == 'sentence_transformers':
        public_fields = public_fields | EMBEDDING_GEMMA_FIELDS
    if (not isinstance(snapshot, dict) or set(snapshot) not in (
            public_fields | {'profile_id', 'binding_revision'},
            public_fields | {'profile_id', 'binding_revision'} | SNAPSHOT_FIELDS)
            or snapshot.get('purpose') != 'embedding'
            or snapshot.get('provider') not in ('vllm', 'sentence_transformers')
            or type(snapshot.get('profile_id')) is not int or not 0 < snapshot['profile_id'] < 2**63
            or type(snapshot.get('binding_revision')) is not int or not 0 <= snapshot['binding_revision'] < 2**63):
        raise ValueError('embedding_configuration_invalid')
    try:
        profile = ModelConfiguration.objects.get(pk=snapshot['profile_id'], purpose='embedding')
        values = validate_configuration(profile.configuration)
        if any(type(snapshot[key]) is not type(values[key]) or snapshot[key] != values[key]
               for key in public_fields):
            raise ValueError
        writer_profile = _is_embedding_write_profile(profile)
        if snapshot.get('selection_mode') == EMBEDDING_WRITE_PURPOSE:
            if not writer_profile or not snapshot_is_current(snapshot, 'embedding'):
                raise ValueError
        elif writer_profile and (SNAPSHOT_FIELDS & snapshot.keys() or snapshot['binding_revision'] != 0):
            # A bare writer profile exists only long enough to run the binding's synthetic probe.
            raise ValueError
    except (ModelConfiguration.DoesNotExist, ValueError, TypeError, KeyError):
        raise ValueError('embedding_configuration_invalid') from None
    return profile


def embedding_configuration_fingerprint(snapshot):
    """Bind model, endpoint, profile and binding revision without any credential."""
    profile = _embedding_profile(snapshot)
    if _is_embedding_write_profile(profile) and snapshot.get('selection_mode') != EMBEDDING_WRITE_PURPOSE:
        raise ValueError('embedding_configuration_invalid')
    return hashlib.sha256(json.dumps(snapshot, ensure_ascii=True, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()


@sensitive_variables('configured')
def embedding_client_from_configuration(snapshot):
    profile = _embedding_profile(snapshot)
    try:
        configured = client_from_configuration({**profile.configuration,
            'profile_id': profile.pk, 'binding_revision': snapshot['binding_revision']})
        if snapshot['provider'] == 'sentence_transformers':
            client = configured
        else:
            client = HTTPEmbeddingClient(configured.endpoint, model=configured.model,
                token=configured.token, timeout=configured.timeout)
    except (ValueError, TypeError, AttributeError):
        raise ValueError('embedding_configuration_invalid') from None
    client.configuration = dict(snapshot)
    return client


def _check_embedding_execution(deadline, cancelled):
    if cancelled is not None and cancelled.is_set():
        raise TimeoutError('embedding_cancelled') from None
    if deadline is not None and monotonic() >= deadline:
        raise TimeoutError('embedding_deadline') from None


def _embedding_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('embedding_invalid_response')
        result[key] = value
    return result


class _EmbeddingSocketReader(io.RawIOBase):
    """Retry short socket waits before the HTTP buffered reader sees a timeout."""

    def __init__(self, stream_socket, expires, cancelled):
        super().__init__()
        self.stream_socket = stream_socket
        self.socket_file = None
        # Keep makefile's ownership reference: HTTP/1.0 can detach/close the
        # connection immediately after headers while the body still streams.
        self.socket_file = stream_socket.makefile('rb', buffering=0)
        self.expires = expires
        self.cancelled = cancelled

    def readable(self):
        return True

    def readinto(self, buffer):
        while True:
            _check_embedding_execution(self.expires, self.cancelled)
            try:
                return self.stream_socket.recv_into(buffer)
            except socket.timeout:
                # Catch inside RawIO so BufferedReader's state remains usable;
                # retrying socket.makefile().read() after timeout is invalid.
                continue

    def close(self):
        try:
            if self.socket_file is not None:
                self.socket_file.close()
        finally:
            super().close()


class _EmbeddingResponseSocket:
    def __init__(self, stream_socket, expires, cancelled):
        self.stream_socket = stream_socket
        self.expires = expires
        self.cancelled = cancelled

    def makefile(self, mode):
        if mode != 'rb':
            raise ValueError('embedding_upstream_unavailable')
        self.stream_socket.settimeout(min(0.1, max(0.001, self.expires - monotonic())))
        return io.BufferedReader(_EmbeddingSocketReader(
            self.stream_socket, self.expires, self.cancelled))


class HTTPEmbeddingClient(_PrivateModelEndpoint):
    """One fixed embeddings route; direct transport ignores proxy environment."""

    def __init__(self, endpoint, *, model, token='', timeout=60,
                 provider='vllm', embedding_policy=None, contract_sha256=None):
        if not isinstance(provider, str) or provider not in {'vllm', 'sentence_transformers'}:
            raise ValueError('embedding_configuration_invalid')
        super().__init__(endpoint, provider=provider, model=model, token=token, timeout=timeout)
        if not model.strip() or len(model) > 128 or any(ord(character) < 32 for character in model):
            raise ValueError('embedding_configuration_invalid')
        if (not isinstance(token, str) or len(token) > 4096
                or any(ord(character) < 32 for character in token)):
            raise ValueError('embedding_configuration_invalid')
        if provider == 'sentence_transformers':
            if (embedding_policy != EMBEDDING_GEMMA_POLICY
                    or not isinstance(contract_sha256, str)
                    or not re.fullmatch(r'[0-9a-f]{64}', contract_sha256)
                    or model != 'eg2-' + contract_sha256 or not token.strip()):
                raise ValueError('embedding_configuration_invalid')
        elif embedding_policy is not None or contract_sha256 is not None:
            raise ValueError('embedding_configuration_invalid')
        self.embedding_policy = embedding_policy
        self.contract_sha256 = contract_sha256

    @sensitive_variables('text', 'title', 'body', 'headers', 'raw', 'payload')
    def __call__(self, text, *, input_type=None, title=None, deadline=None, cancelled=None):
        try:
            valid_deadline = deadline is None or type(deadline) in (int, float) and math.isfinite(deadline)
        except OverflowError:
            valid_deadline = False
        if (not isinstance(text, str) or not text.strip() or len(text) > MAX_EMBEDDING_REQUEST_BYTES
                or not valid_deadline
                or cancelled is not None and not callable(getattr(cancelled, 'is_set', None))):
            raise ValueError('embedding_input_invalid')
        if self.provider == 'sentence_transformers':
            if (input_type not in ('query', 'document')
                    or input_type == 'query' and title is not None
                    or title is not None and (not isinstance(title, str) or not title.strip())):
                raise ValueError('embedding_input_invalid')
        elif input_type is not None or title is not None:
            raise ValueError('embedding_input_invalid')
        _check_embedding_execution(deadline, cancelled)
        try:
            payload = {'model': self.model, 'input': text, 'encoding_format': 'float'}
            if self.provider == 'sentence_transformers':
                payload['input_type'] = input_type
                if title is not None:
                    payload['title'] = title
            body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        except (ValueError, UnicodeEncodeError):
            raise ValueError('embedding_input_invalid') from None
        if len(body) > MAX_EMBEDDING_REQUEST_BYTES:
            raise ValueError('embedding_input_invalid')
        headers = {'Content-Type': 'application/json',
                   **({'Authorization': 'Bearer ' + self.token} if self.token else {})}
        transport = _StreamTransport()
        stop = Event()
        expires = min(deadline, monotonic() + self.timeout) if deadline is not None else monotonic() + self.timeout

        def watch_execution():
            while not stop.wait(0.05):
                if monotonic() >= expires or cancelled is not None and cancelled.is_set():
                    transport.close()
                    return

        watcher = Thread(target=watch_execution, name='mra-embedding-transport', daemon=True)
        response = None
        watcher.start()
        try:
            remaining = expires - monotonic()
            if remaining <= 0:
                _check_embedding_execution(deadline, cancelled)
                raise RuntimeError('embedding_upstream_unavailable')
            response = transport.open(self._url('embeddings', api=True), body, headers, remaining,
                response_socket=lambda sock: _EmbeddingResponseSocket(sock, expires, cancelled))
            raw = response.read(MAX_EMBEDDING_RESPONSE_BYTES + 1)
            _check_embedding_execution(deadline, cancelled)
            if transport.closed.is_set() or monotonic() >= expires:
                raise RuntimeError('embedding_upstream_unavailable')
            if len(raw) > MAX_EMBEDDING_RESPONSE_BYTES:
                raise RuntimeError('embedding_response_too_large')
            response.close()
            transport.release(response)
            response = None
        except (http.client.HTTPException, OSError, ValueError):
            _check_embedding_execution(deadline, cancelled)
            raise RuntimeError('embedding_upstream_unavailable') from None
        except RuntimeError as error:
            _check_embedding_execution(deadline, cancelled)
            code = ('embedding_response_too_large' if str(error) == 'embedding_response_too_large'
                    else 'embedding_upstream_unavailable')
            raise RuntimeError(code) from None
        finally:
            stop.set()
            transport.close()
            if response is not None:
                response.close()
            watcher.join(timeout=2)
        try:
            payload = json.loads(raw, object_pairs_hook=_embedding_json_object)
            rows = payload.get('data') if isinstance(payload, dict) else None
            if (not isinstance(payload, dict) or 'error' in payload or payload.get('model') != self.model
                    or not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
                    or type(rows[0].get('index')) is not int or rows[0]['index'] != 0):
                raise ValueError
            values = rows[0].get('embedding')
            if (not isinstance(values, list) or not 1 <= len(values) <= MAX_EMBEDDING_DIMENSIONS
                    or any(type(value) not in (int, float) or not math.isfinite(value) for value in values)
                    or not any(values)):
                raise ValueError
            vector = [float(value) for value in values]
            if self.provider == 'sentence_transformers':
                usage = payload.get('usage')
                if (set(payload) != {'object', 'model', 'input_type', 'contract_sha256', 'data', 'usage'}
                        or payload['object'] != 'list' or payload['input_type'] != input_type
                        or payload['contract_sha256'] != self.contract_sha256
                        or set(rows[0]) != {'object', 'index', 'embedding'}
                        or rows[0]['object'] != 'embedding'
                        or len(vector) != EMBEDDING_GEMMA_DIMENSION
                        or abs(math.hypot(*vector) - 1) > 1e-3
                        or not isinstance(usage, dict) or set(usage) != {'prompt_tokens', 'total_tokens'}
                        or type(usage['prompt_tokens']) is not int
                        or not 1 <= usage['prompt_tokens'] <= 8192
                        or type(usage['total_tokens']) is not int
                        or usage['total_tokens'] != usage['prompt_tokens']):
                    raise ValueError
        except (ValueError, TypeError, OverflowError, RecursionError):
            raise RuntimeError('embedding_invalid_response') from None
        _check_embedding_execution(deadline, cancelled)
        return vector
