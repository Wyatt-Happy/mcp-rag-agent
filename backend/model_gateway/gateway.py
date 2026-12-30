"""受控模型网关：支持本地 Ollama 和 OpenAI 兼容的 vLLM。"""
from __future__ import annotations

import json
import ipaddress
import http.client
import io
import errno
import select
import socket
import ssl
import urllib.error
import urllib.request
from collections import deque
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from itertools import chain
from queue import Empty, Queue
from threading import BoundedSemaphore, Event, Lock, Thread
from time import monotonic
from typing import Iterator, Literal, Protocol
from urllib.parse import urlparse

from django.conf import settings

MAX_RESPONSE_BYTES = 1024 * 1024
MAX_STREAM_LINE_BYTES = 64 * 1024
MAX_HEALTH_RESPONSE_BYTES = 64 * 1024
_PRIVATE_HOST_SUFFIXES = ('.internal', '.intranet', '.lan', '.local', '.svc', '.cluster.local')
_MODEL_DNS_SLOTS = BoundedSemaphore(4)
_CONNECT_PENDING = {errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EALREADY,
                    10035, 10036, 10037}


class _RejectRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _private_peer_address(host):
    """Only RFC1918, loopback and IPv6 ULA; metadata/link-local stay blocked."""
    if not isinstance(host, str) or '%' in host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if address.is_loopback:
        return True
    if address.version == 4:
        return any(address in ipaddress.ip_network(network) for network in (
            '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
    return address in ipaddress.ip_network('fc00::/7')


def _private_endpoint_host(host):
    """Internal names are permitted only when every resolved peer is private."""
    if not isinstance(host, str) or not host:
        return False
    normalized = host.rstrip('.').lower()
    try:
        address = ipaddress.ip_address(normalized)
    except ValueError:
        return (normalized == 'localhost' or '.' not in normalized
                or normalized.endswith(_PRIVATE_HOST_SUFFIXES))
    return _private_peer_address(str(address))


def _public_model_origin_allowed(host, port):
    # Only origins the deployment lists exactly; DNS, peer and TLS checks still apply.
    if not isinstance(host, str) or type(port) is not int:
        return False
    origins = getattr(settings, 'MCP_RAG_MODEL_ALLOWED_PUBLIC_ORIGINS', ())
    return (isinstance(origins, (tuple, list))
            and f'https://{host.lower()}:{port}' in origins)


def _public_model_peer_address(host):
    if not isinstance(host, str) or '%' in host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (address.is_global and not address.is_multicast and not address.is_reserved
            and not (address.version == 6 and address.ipv4_mapped is not None))


def _check_connection_execution(expires, cancelled):
    if ((expires is not None and monotonic() >= expires)
            or (cancelled is not None and cancelled.is_set())):
        raise OSError('model_upstream_unavailable') from None


def _resolve_private_addresses(host, port, expires, cancelled, *, allow_public=False):
    """Resolve once before opening a socket; resolver workers receive no body/key."""
    _check_connection_execution(expires, cancelled)
    public = allow_public and _public_model_origin_allowed(host, port)
    if not _private_endpoint_host(host) and not public:
        raise OSError('model_upstream_unavailable')
    allowed_address = _public_model_peer_address if public else _private_peer_address
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not _MODEL_DNS_SLOTS.acquire(blocking=False):
            raise OSError('model_upstream_unavailable')
        results = Queue(maxsize=1)

        def resolve():
            try:
                results.put((True, socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
            except Exception:
                results.put((False, None))
            finally:
                _MODEL_DNS_SLOTS.release()

        # OS DNS cannot be force-killed. Four slots bound lingering workers;
        # cancellation returns without connecting or passing enterprise data.
        worker = Thread(target=resolve, name='mra-model-dns', daemon=True)
        try:
            worker.start()
        except BaseException:
            _MODEL_DNS_SLOTS.release()
            raise
        while True:
            _check_connection_execution(expires, cancelled)
            try:
                succeeded, rows = results.get(timeout=min(0.05, max(0.001, expires - monotonic())))
                break
            except Empty:
                continue
        if not succeeded:
            raise OSError('model_upstream_unavailable') from None
    else:
        family = socket.AF_INET if address.version == 4 else socket.AF_INET6
        peer = (str(address), port) if family == socket.AF_INET else (str(address), port, 0, 0)
        rows = [(family, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', peer)]
    _check_connection_execution(expires, cancelled)
    peers = []
    if not isinstance(rows, list) or not rows or len(rows) > 64:
        raise OSError('model_upstream_unavailable')
    for row in rows:
        if (not isinstance(row, tuple) or len(row) != 5
                or row[0] not in (socket.AF_INET, socket.AF_INET6)
                or row[1] != socket.SOCK_STREAM or row[2] not in (0, socket.IPPROTO_TCP)
                or not isinstance(row[4], tuple) or len(row[4]) not in (2, 4)
                or not allowed_address(row[4][0]) or row[4][1] != port):
            raise OSError('model_upstream_unavailable')
        if (row[0], row[4]) not in peers:
            peers.append((row[0], row[4]))
    return peers


def _wait_private_socket(stream_socket, expires, cancelled, *, reading=False):
    _check_connection_execution(expires, cancelled)
    readable, writable, failed = select.select(
        [stream_socket] if reading else [], [] if reading else [stream_socket],
        [stream_socket], min(0.05, max(0.001, expires - monotonic())))
    _check_connection_execution(expires, cancelled)
    if failed:
        raise OSError('model_upstream_unavailable')
    return bool(readable or writable)


def _connect_private_socket(host, port, expires, cancelled, *, allow_public=False):
    peers = _resolve_private_addresses(host, port, expires, cancelled,
                                       allow_public=allow_public)
    for family, peer in peers:
        _check_connection_execution(expires, cancelled)
        stream_socket = socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        try:
            stream_socket.setblocking(False)
            status = stream_socket.connect_ex(peer)
            while status in _CONNECT_PENDING:
                if _wait_private_socket(stream_socket, expires, cancelled):
                    status = stream_socket.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            actual_peer = stream_socket.getpeername()
            if (status != 0 or len(actual_peer) < 2
                    or ipaddress.ip_address(actual_peer[0]) != ipaddress.ip_address(peer[0])
                    or actual_peer[1] != peer[1]):
                raise OSError('model_upstream_unavailable')
            _check_connection_execution(expires, cancelled)
            stream_socket.settimeout(expires - monotonic())
            return stream_socket
        except (OSError, ValueError, TypeError):
            stream_socket.close()
    raise OSError('model_upstream_unavailable') from None


class _PrivateHTTPConnection(http.client.HTTPConnection):
    cancelled = None

    def connect(self):
        if self._tunnel_host is not None:
            raise OSError('model_upstream_unavailable')
        self.sock = _connect_private_socket(
            self.host, self.port, monotonic() + self.timeout, self.cancelled)


class _PrivateHTTPSConnection(http.client.HTTPSConnection):
    cancelled = None

    def connect(self):
        if self._tunnel_host is not None:
            raise OSError('model_upstream_unavailable')
        if _public_model_origin_allowed(self.host, self.port) and (
                self._context.verify_mode != ssl.CERT_REQUIRED or not self._context.check_hostname):
            raise OSError('model_upstream_unavailable')
        expires = monotonic() + self.timeout
        stream_socket = _connect_private_socket(self.host, self.port, expires, self.cancelled,
                                                allow_public=True)
        try:
            stream_socket.setblocking(False)
            # Connect to the validated IP, but authenticate the configured name.
            stream_socket = self._context.wrap_socket(
                stream_socket, server_hostname=self.host, do_handshake_on_connect=False)
            while True:
                _check_connection_execution(expires, self.cancelled)
                try:
                    stream_socket.do_handshake()
                    break
                except ssl.SSLWantReadError:
                    _wait_private_socket(stream_socket, expires, self.cancelled, reading=True)
                except ssl.SSLWantWriteError:
                    _wait_private_socket(stream_socket, expires, self.cancelled)
            _check_connection_execution(expires, self.cancelled)
            stream_socket.settimeout(expires - monotonic())
            self.sock = stream_socket
        except BaseException:
            stream_socket.close()
            raise


class _PrivateHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_PrivateHTTPConnection, req)


class _PrivateHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_PrivateHTTPSConnection, req, context=self._context)


def _private_model_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _RejectRedirect(),
        _PrivateHTTPHandler(), _PrivateHTTPSHandler())


class ModelClient(Protocol):
    def generate(self, prompt: str, *, max_tokens: int | None) -> str: ...


class StreamingModelClient(ModelClient, Protocol):
    def stream(self, prompt: str, *, max_tokens: int | None) -> Iterator[str]: ...


@dataclass(frozen=True)
class GenerationRequest:
    prompt: str
    max_tokens: int | None = None
    enable_thinking: bool = False
    json_schema: dict | None = None

    def __post_init__(self):
        if (not isinstance(self.prompt, str) or not self.prompt.strip()
                or type(self.enable_thinking) is not bool
                or self.json_schema is not None and not isinstance(self.json_schema, dict)
                or self.max_tokens is not None and (type(self.max_tokens) is not int or self.max_tokens <= 0)):
            raise ValueError('Invalid generation request')


@dataclass(frozen=True)
class ModelStreamChunk:
    kind: Literal['reasoning', 'content']
    text: str


def _model_text(*values):
    for value in values:
        if value is None or value == '':
            continue
        if not isinstance(value, str):
            raise RuntimeError('model_invalid_response')
        try:
            # JSON can still contain an isolated surrogate through a \u escape.
            value.encode('utf-8')
        except UnicodeEncodeError:
            raise RuntimeError('model_invalid_response') from None
        return value
    return ''


class _ThinkTagSplitter:
    """Separate only the provider's leading, explicitly tagged reasoning."""

    def __init__(self):
        self.kind: Literal['reasoning', 'content'] | None = None
        self.pending = ''

    def feed(self, value):
        opening, closing = '<think>', '</think>'
        value = self.pending + value
        self.pending = ''
        if self.kind is None:
            if value.startswith(opening):
                self.kind = 'reasoning'
                value = value[len(opening):]
            elif opening.startswith(value):
                self.pending = value
                return
            else:
                self.kind = 'content'
        if self.kind == 'reasoning':
            before, matched, after = value.partition(closing)
            if matched:
                if before:
                    yield ModelStreamChunk('reasoning', before)
                self.kind = 'content'
                value = after
            else:
                for size in range(min(len(value), len(closing) - 1), 0, -1):
                    if value.endswith(closing[:size]):
                        self.pending = value[-size:]
                        value = value[:-size]
                        break
        if value:
            yield ModelStreamChunk(self.kind, value)

    def finish(self):
        if self.pending:
            yield ModelStreamChunk(self.kind or 'content', self.pending)
            self.pending = ''


def _visible_content(text):
    splitter = _ThinkTagSplitter()
    return ''.join(part.text for part in chain(splitter.feed(text), splitter.finish())
                   if part.kind == 'content')


class _StreamSocketReader(io.RawIOBase):
    """Check cancellation inside RawIO, before a timeout poisons BufferedReader."""

    def __init__(self, stream_socket, timeout, cancelled):
        super().__init__()
        self.stream_socket = stream_socket
        self.socket_file = None
        # HTTP/1.0 may close HTTPConnection after headers. Keep its socket alive
        # until this response reader closes, including for TLS sockets.
        self.socket_file = stream_socket.makefile('rb', buffering=0)
        self.timeout = timeout
        self.cancelled = cancelled

    def readable(self):
        return True

    def readinto(self, buffer):
        expires = None if self.timeout is None else monotonic() + self.timeout
        while True:
            _check_connection_execution(expires, self.cancelled)
            try:
                return self.stream_socket.recv_into(buffer)
            except socket.timeout:
                continue

    def close(self):
        try:
            if self.socket_file is not None:
                self.socket_file.close()
        finally:
            super().close()



class _StreamResponseSocket:
    def __init__(self, stream_socket, timeout, cancelled):
        self.stream_socket = stream_socket
        self.timeout = timeout
        self.cancelled = cancelled

    def makefile(self, mode):
        if mode != 'rb':
            raise ValueError('model_upstream_unavailable')
        # The short socket timeout wakes the cancellation check, including
        # while waiting for the first response header. It does not end generation.
        self.stream_socket.settimeout(0.1 if self.timeout is None else min(0.1, self.timeout))
        return io.BufferedReader(_StreamSocketReader(
            self.stream_socket, self.timeout, self.cancelled))



def _stream_error(code, *, retryable, requires_progress=False):
    error = RuntimeError(code)
    error.retryable = retryable
    error.requires_progress = requires_progress
    return error


_KEEP_ALIVE_POOL_MAX_PER_KEY = 4
_KEEP_ALIVE_POOL_IDLE_TTL = 15.0
_KEEP_ALIVE_POOL_LOCK = Lock()
_KEEP_ALIVE_POOL: dict[tuple[str, str, int | None], deque[tuple[float, http.client.HTTPConnection]]] = {}


def _acquire_pooled_connection(key):
    now = monotonic()
    with _KEEP_ALIVE_POOL_LOCK:
        bucket = _KEEP_ALIVE_POOL.get(key)
        while bucket:
            expires_at, conn = bucket.pop()
            if (expires_at > now and conn.sock is not None
                    and getattr(conn, '_HTTPConnection__state', None) == http.client._CS_IDLE):
                return conn
            try:
                conn.close()
            except OSError:
                pass
    return None


def _release_pooled_connection(key, conn):
    now = monotonic()
    evicted = None
    with _KEEP_ALIVE_POOL_LOCK:
        bucket = _KEEP_ALIVE_POOL.setdefault(key, deque())
        while bucket and bucket[0][0] <= now:
            _, stale = bucket.popleft()
            try:
                stale.close()
            except OSError:
                pass
        if len(bucket) >= _KEEP_ALIVE_POOL_MAX_PER_KEY:
            _, evicted = bucket.popleft()
        bucket.append((now + _KEEP_ALIVE_POOL_IDLE_TTL, conn))
    if evicted is not None:
        try:
            evicted.close()
        except OSError:
            pass


def _clear_connection_pool():
    with _KEEP_ALIVE_POOL_LOCK:
        buckets = list(_KEEP_ALIVE_POOL.values())
        _KEEP_ALIVE_POOL.clear()
    for bucket in buckets:
        while bucket:
            _, conn = bucket.popleft()
            try:
                conn.close()
            except OSError:
                pass


class _StreamTransport:
    """Own the socket even while headers/body are blocked, so close wakes I/O."""

    def __init__(self, *, native_generation=False):
        self.native_generation = native_generation
        self.closed = Event()
        self.lock = Lock()
        self.connection = None
        self.socket = None
        self._pool_key = None

    def open(self, url, payload, headers, timeout, *, response_socket=None):
        parsed = urlparse(url)
        connection_type = (_PrivateHTTPSConnection if parsed.scheme == 'https'
                           else _PrivateHTTPConnection)
        is_public = (parsed.scheme == 'https'
                     and _public_model_origin_allowed(
                         parsed.hostname, 443 if parsed.port is None else parsed.port))
        connect_timeout = timeout if is_public else min(1, timeout)
        pool_key = (parsed.scheme, parsed.hostname, parsed.port)
        if response_socket is None:
            read_timeout = None if self.native_generation else timeout
            response_socket = lambda sock: _StreamResponseSocket(sock, read_timeout, self.closed)
        response_factory = lambda sock, **options: http.client.HTTPResponse(
            response_socket(sock), **options)

        for attempt in range(2):
            pooled = _acquire_pooled_connection(pool_key) if attempt == 0 else None
            reused = pooled is not None
            connection = pooled if reused else connection_type(
                parsed.hostname, parsed.port, timeout=connect_timeout)
            connection.cancelled = self.closed
            connection.response_class = response_factory
            with self.lock:
                if self.closed.is_set():
                    if reused:
                        connection.close()
                    raise RuntimeError('model_stream_cancelled')
                self.connection = connection
                self.socket = connection.sock if reused else None
                self._pool_key = pool_key
            try:
                if not reused:
                    connection.connect()
                with self.lock:
                    self.socket = connection.sock
                    if self.closed.is_set():
                        raise RuntimeError('model_stream_cancelled')
                    self.socket.settimeout(timeout)
                connection.request('POST', parsed.path or '/', body=payload,
                                   headers=headers)
                response = connection.getresponse()
                if not 200 <= response.status < 300:
                    temporary = response.status in {408, 425, 429, 500, 502, 503, 504}
                    failure = _stream_error('model_upstream_unavailable', retryable=temporary)
                    failure.status_code = response.status
                    response.close()
                    raise failure
                return response
            except (http.client.RemoteDisconnected, http.client.BadStatusLine,
                    BrokenPipeError, ConnectionResetError):
                with self.lock:
                    self.connection = None
                    self.socket = None
                try:
                    connection.close()
                except OSError:
                    pass
                if reused and attempt == 0 and not self.closed.is_set():
                    continue
                raise _stream_error('model_upstream_unavailable', retryable=not self.closed.is_set()) from None
            except (http.client.HTTPException, OSError) as error:
                raise _stream_error('model_upstream_unavailable', retryable=(
                    not self.closed.is_set() and not isinstance(error, ssl.SSLCertVerificationError))) from error
            except BaseException:
                self.close()
                raise

    def release(self, response):
        """Return a cleanly drained, uncancelled keep-alive socket to the pool."""
        if (response is None or self.closed.is_set() or response.will_close
                or not response.isclosed()):
            return False
        with self.lock:
            if self.closed.is_set() or self.connection is None or self._pool_key is None:
                return False
            conn = self.connection
            if (conn.sock is None
                    or getattr(conn, '_HTTPConnection__state', None) != http.client._CS_IDLE):
                return False
            pool_key = self._pool_key
            self.connection = None
            self.socket = None
            self._pool_key = None
        conn.cancelled = None
        _release_pooled_connection(pool_key, conn)
        return True

    def close(self):
        self.closed.set()
        with self.lock:
            stream_socket = self.socket
            connection = self.connection
        if stream_socket is not None:
            try:
                stream_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if connection is not None:
            connection.close()


_generation_stop = ContextVar('generation_stop', default=None)


class GenerationStop(Event):
    """Interrupt only native HTTP calls explicitly bound to this owner's lifetime."""

    def __init__(self):
        super().__init__()
        self._guard = Lock()
        self._active = set()

    @contextmanager
    def bind(self):
        token = _generation_stop.set(self)
        try:
            yield
        finally:
            _generation_stop.reset(token)

    @contextmanager
    def transport(self):
        with closing(_StreamTransport(native_generation=True)) as transport:
            with self._guard:
                if self.is_set():
                    raise RuntimeError('model_stream_cancelled')
                self._active.add(transport)
            try:
                yield transport
            finally:
                with self._guard:
                    self._active.remove(transport)

    def set(self):
        with self._guard:
            super().set()
            active = tuple(self._active)
        for transport in active:
            transport.close()


class _HTTPModelStream:
    """Demand-driven reader: poll permits auth checks during a silent upstream."""

    def __init__(self, client, request, *, parts_factory=None):
        self.transport = _StreamTransport(native_generation=request.max_tokens is None)
        self.parts = (parts_factory or client._stream_parts)(request, self.transport)
        self.results = Queue(maxsize=1)
        self.demand = Event()
        self.stopped = Event()
        self.inflight = False
        self.worker = None

    def __iter__(self):
        return self

    def __next__(self):
        while True:
            part = self.poll(timeout=1)
            if part is not None:
                return part

    def _read(self):
        from django.db import connections
        try:
            while not self.stopped.is_set():
                self.demand.wait()
                self.demand.clear()
                if self.stopped.is_set():
                    return
                try:
                    result = ('part', next(self.parts))
                except StopIteration:
                    result = ('done', None)
                except Exception as error:
                    result = ('error', error)
                if not self.stopped.is_set():
                    self.results.put_nowait(result)
                if result[0] != 'part':
                    return
        finally:
            try:
                self.parts.close()
            finally:
                try:
                    self.transport.close()
                finally:
                    # Django's connections are thread-local. Only this reader
                    # owns these sessions; never close them from caller.close().
                    connections.close_all()

    def poll(self, *, timeout):
        if self.stopped.is_set():
            raise StopIteration
        if self.worker is None:
            self.worker = Thread(target=self._read, name='mra-model-stream', daemon=True)
            self.worker.start()
        if not self.inflight:
            self.inflight = True
            self.demand.set()
        try:
            kind, value = self.results.get(timeout=timeout)
        except Empty:
            return None
        self.inflight = False
        if kind != 'part':
            self.close()
            if kind == 'error':
                raise value
            raise StopIteration
        return value

    def close(self):
        self.stopped.set()
        self.transport.close()
        self.demand.set()
        if self.worker is not None:
            self.worker.join(timeout=2)
            if self.worker.is_alive():
                raise RuntimeError('model_stream_close_timeout')
        else:
            self.parts.close()


class _PrivateModelEndpoint:
    """Shared private endpoint and fixed routes, without inference capabilities."""

    def __init__(self, endpoint, *, provider='vllm', model='', token='', timeout=60,
                 _allow_public=False):
        parsed = urlparse(endpoint) if isinstance(endpoint, str) else None
        if (not isinstance(endpoint, str) or not endpoint
                or parsed is None or parsed.scheme not in {'http', 'https'}
                or not (_private_endpoint_host(parsed.hostname)
                        or _allow_public and parsed.scheme == 'https'
                        and _public_model_origin_allowed(parsed.hostname,
                            443 if parsed.port is None else parsed.port))
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query or parsed.fragment
                or not isinstance(provider, str) or provider not in {'vllm', 'ollama', 'sentence_transformers'}
                or provider == 'sentence_transformers' and parsed.path.rstrip('/') not in {'', '/v1'}
                or not isinstance(model, str) or not model
                or type(timeout) is not int or not (1 <= timeout <= 300
                    or timeout == settings.MCP_RAG_EXECUTION_TIMEOUT_SECONDS)):
            raise ValueError('Invalid model endpoint configuration')
        self.endpoint = endpoint.rstrip('/')
        self.provider = provider
        self.model = model
        self.token = token if isinstance(token, str) else ''
        self.timeout = timeout

    def _url(self, route, *, api=False):
        """Build a fixed route from the operator supplied service base URL.

        vLLM accepts either its service root (``http://host``) or an OpenAI
        base (``http://host/v1``).  Treating both forms identically avoids the
        ``/v1/v1`` mistake during the Ollama to vLLM cutover.  The route is a
        constant selected by this client; prompt data never participates in
        URL construction.
        """
        parsed = urlparse(self.endpoint)
        base = parsed.path.rstrip('/')
        if self.provider in {'vllm', 'sentence_transformers'}:
            if base.endswith('/v1'):
                service_root, api_root = base[:-3].rstrip('/'), base
            else:
                service_root, api_root = base, base + '/v1'
        else:
            service_root = base[:-4].rstrip('/') if base.endswith('/api') else base
            api_root = base if base.endswith('/api') else base + '/api'
        root = api_root if api else service_root
        path = root + '/' + route.lstrip('/')
        return parsed._replace(path=path or '/', params='', query='', fragment='').geturl()


def _require_text_completion(reason, *, continuation=False):
    # Older text endpoints omit the reason; a declared failure is never success.
    if reason not in (None, 'stop'):
        resumable = continuation and reason == 'length'
        raise _stream_error('model_incomplete_response', retryable=resumable, requires_progress=resumable)


class HTTPModelClient(_PrivateModelEndpoint):
    """仅使用部署配置创建客户端；用户输入不能改变目标地址。"""

    def __init__(self, endpoint, *, provider='vllm', model='', token='', timeout=60):
        if not isinstance(provider, str) or provider not in {'vllm', 'ollama'}:
            raise ValueError('Invalid model endpoint configuration')
        super().__init__(endpoint, provider=provider, model=model, token=token, timeout=timeout,
                         _allow_public=True)

    def _request(self, payload, *, stream=False, transport=None, chat=False):
        if self.provider == 'vllm':
            url = self._url('chat/completions', api=True)
        else:
            url = self._url('chat' if chat else 'generate', api=True)
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers = {'Content-Type': 'application/json',
                   **({'Authorization': 'Bearer ' + self.token} if self.token else {})}
        if stream or transport is not None:
            return transport.open(url, body, headers, self.timeout)
        request = urllib.request.Request(url, data=body, headers=headers, method='POST')
        try:
            # Do not honor HTTP(S)_PROXY: a proxy could turn a private model
            # endpoint into an unapproved public-model request path.
            return _private_model_opener().open(
                request, timeout=self.timeout)
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            if isinstance(error, urllib.error.HTTPError):
                error.close()
            raise RuntimeError('model_upstream_unavailable') from error

    def _read_generation(self, payload, *, max_tokens, chat=False):
        """Use the same protected connection and read policy for non-stream JSON."""
        try:
            if max_tokens is None:
                # urllib applies its connect timeout to headers and body as well.
                stop = _generation_stop.get()
                scope = stop.transport() if stop is not None else closing(_StreamTransport(native_generation=True))
                with scope as transport:
                    with self._request(payload, transport=transport, chat=chat) as response:
                        data = response.read()
                    transport.release(response)
                    return data
            with self._request(payload, chat=chat) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise RuntimeError('model_response_too_large')
                return raw
        except (http.client.HTTPException, urllib.error.URLError, OSError) as error:
            raise RuntimeError('model_upstream_unavailable') from error

    def check_ready(self):
        """Return readiness without exposing response content or exceptions.

        This is an explicit model-service probe for operations/smoke checks;
        the public application health endpoint remains database-only.  The
        response body is bounded because a health route is still an untrusted
        HTTP peer.
        """
        request = urllib.request.Request(
            self._url('health' if self.provider == 'vllm' else 'tags',
                      api=self.provider == 'ollama'),
            headers=({'Authorization': 'Bearer ' + self.token}
                      if self.token else {}), method='GET')
        response = None
        try:
            response = _private_model_opener().open(
                request, timeout=self.timeout)
            status = getattr(response, 'status', getattr(response, 'code', None))
            if not isinstance(status, int) or not 200 <= status < 300:
                return False
            body = response.read(MAX_HEALTH_RESPONSE_BYTES + 1)
            return isinstance(body, (bytes, bytearray)) and len(body) <= MAX_HEALTH_RESPONSE_BYTES
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
            if isinstance(error, urllib.error.HTTPError):
                error.close()
            return False
        finally:
            if response is not None:
                response.close()

    def check_model_available(self):
        """读取有大小限制的模型目录，确认模型 ID 存在，不发送文档内容。"""
        request = urllib.request.Request(
            self._url('models' if self.provider == 'vllm' else 'tags', api=True),
            headers=({'Authorization': 'Bearer ' + self.token} if self.token else {}))
        try:
            with _private_model_opener().open(
                    request, timeout=min(self.timeout, 10)) as response:
                body = response.read(MAX_HEALTH_RESPONSE_BYTES + 1)
                if len(body) > MAX_HEALTH_RESPONSE_BYTES:
                    return False
                payload = json.loads(body)
                rows = payload.get('data' if self.provider == 'vllm' else 'models', [])
                return isinstance(rows, list) and any(isinstance(row, dict) and
                    row.get('id' if self.provider == 'vllm' else 'name') == self.model for row in rows)
        except (urllib.error.URLError, OSError, ValueError, TypeError, AttributeError) as error:
            if isinstance(error, urllib.error.HTTPError):
                error.close()
            return False

    def _payload(self, prompt, max_tokens, stream, *, enable_thinking=False, json_schema=None):
        if self.provider == 'vllm':
            payload = {'model': self.model,
                       'messages': [{'role': 'user', 'content': prompt}],
                       'chat_template_kwargs': {'enable_thinking': enable_thinking},
                       **({'max_tokens': max_tokens} if max_tokens is not None else {}), 'stream': stream}
            if json_schema is not None:
                payload['temperature'] = 0
                payload['response_format'] = {'type': 'json_schema', 'json_schema': {
                    'name': 'mra_plan', 'schema': json_schema, 'strict': True}}
            return payload
        payload = {'model': self.model, 'prompt': prompt, 'think': enable_thinking,
                   **({'options': {'num_predict': max_tokens}} if max_tokens is not None else {}), 'stream': stream}
        if json_schema is not None:
            payload['format'] = json_schema
            payload.setdefault('options', {})['temperature'] = 0
        return payload

    def generate(self, prompt: str, *, max_tokens: int | None = None,
                 enable_thinking: bool = False, json_schema: dict | None = None) -> str:
        from operations.resource_pressure import require_resource_capacity
        require_resource_capacity('generate')
        request = GenerationRequest(prompt, max_tokens, enable_thinking, json_schema)
        payload = self._payload(request.prompt, request.max_tokens, False,
                                enable_thinking=request.enable_thinking, json_schema=request.json_schema)
        raw = self._read_generation(payload, max_tokens=request.max_tokens)
        try:
            body = json.loads(raw.decode('utf-8'))
        except (ValueError, RecursionError) as error:
            raise RuntimeError('model_invalid_response') from error
        if not isinstance(body, dict) or 'error' in body:
            raise RuntimeError('model_invalid_response')
        try:
            if self.provider == 'vllm':
                choice = (body.get('choices') or [{}])[0]
                _require_text_completion(choice.get('finish_reason'))
                value = (choice.get('message') or {}).get('content')
            else:
                if body.get('done') is not True:
                    raise RuntimeError('model_incomplete_response')
                _require_text_completion(body.get('done_reason'))
                value = body.get('response')
        except (AttributeError, TypeError, IndexError, KeyError) as error:
            raise RuntimeError('model_invalid_response') from error
        if value is None:
            raise RuntimeError('model_invalid_response')
        value = _model_text(value)
        if request.enable_thinking or request.json_schema is not None:
            return _visible_content(value)
        return value

    def stream(self, prompt: str, *, max_tokens: int | None = None,
               enable_thinking: bool = False, json_schema: dict | None = None):
        return _HTTPModelStream(self, GenerationRequest(prompt, max_tokens, enable_thinking, json_schema))

    def stream_events(self, prompt: str, *, max_tokens: int | None = None,
                      enable_thinking: bool = False, json_schema: dict | None = None) -> _HTTPModelStream:
        return _HTTPModelStream(
            self, GenerationRequest(prompt, max_tokens, enable_thinking, json_schema),
            parts_factory=lambda request, transport: self._stream_parts(
                request, transport, typed=True),
        )

    def _stream_parts(self, request, transport, *, typed=False):
        from operations.resource_pressure import require_resource_capacity
        require_resource_capacity('generate')
        # Keep explicitly tagged thoughts out of structured control results even
        # when an upstream template ignores the request to disable thinking.
        splitter = _ThinkTagSplitter() if request.enable_thinking or request.json_schema is not None else None
        show_reasoning = typed and request.enable_thinking

        def project(parts):
            for part in parts:
                if part.kind == 'content' or show_reasoning:
                    yield part if typed else part.text

        payload = self._payload(request.prompt, request.max_tokens, True,
                                enable_thinking=request.enable_thinking, json_schema=request.json_schema)
        try:
            response = self._request(payload, stream=True, transport=transport)
        except RuntimeError as error:
            # A validation failure is a signal to the planner, never a transport retry.
            if request.json_schema is not None and getattr(error, 'status_code', None) in {400, 422}:
                error.json_schema_rejected = True
            raise
        completed = False
        continuation = typed and request.max_tokens is None
        wire_bytes = 0
        line_size = -1 if request.max_tokens is None else MAX_STREAM_LINE_BYTES + 1
        try:
            while True:
                line = response.readline(line_size)
                if not line:
                    break
                if request.max_tokens is not None:
                    wire_bytes += len(line)
                    if wire_bytes > MAX_RESPONSE_BYTES or len(line) > MAX_STREAM_LINE_BYTES:
                        raise RuntimeError('model_response_too_large')
                line = line.decode('utf-8').strip()
                if not line:
                    continue
                if self.provider == 'vllm':
                    if line.startswith((':', 'event:', 'id:', 'retry:')):
                        continue
                    if not line.startswith('data:'):
                        raise RuntimeError('model_invalid_response')
                    line = line[5:].strip()
                    if line == '[DONE]':
                        completed = True
                        break
                try:
                    body = json.loads(line)
                except (ValueError, RecursionError) as error:
                    raise RuntimeError('model_invalid_response') from error
                if not isinstance(body, dict) or 'error' in body:
                    raise RuntimeError('model_invalid_response')
                reasoning = ''
                if self.provider == 'vllm':
                    try:
                        choice = (body.get('choices') or [{}])[0]
                        _require_text_completion(choice.get('finish_reason'), continuation=continuation)
                        delta = choice.get('delta') or {}
                        value = _model_text(delta.get('content'))
                        if show_reasoning:
                            reasoning = _model_text(delta.get('reasoning_content'),
                                                    delta.get('reasoning'))
                    except (AttributeError, TypeError, IndexError, KeyError) as error:
                        raise RuntimeError('model_invalid_response') from error
                else:
                    _require_text_completion(body.get('done_reason'), continuation=continuation)
                    value = body.get('response')
                    if splitter:
                        message = body.get('message')
                        if not isinstance(message, dict):
                            message = {}
                        if show_reasoning:
                            reasoning = _model_text(message.get('thinking'), body.get('thinking'))
                        value = _model_text(message.get('content'), value)
                    else:
                        value = _model_text(value)
                if show_reasoning and reasoning:
                    yield ModelStreamChunk('reasoning', reasoning)
                if value:
                    if splitter:
                        yield from project(splitter.feed(value))
                    else:
                        yield ModelStreamChunk('content', value) if typed else value
                if self.provider == 'ollama' and body.get('done') is True:
                    completed = True
                    break
            if not completed:
                raise _stream_error('model_incomplete_response', retryable=not transport.closed.is_set())
            if splitter:
                yield from project(splitter.finish())
        except (UnicodeDecodeError, http.client.HTTPException, OSError) as error:
            raise _stream_error('model_upstream_unavailable', retryable=(
                not transport.closed.is_set() and not isinstance(error, UnicodeDecodeError))) from error
        finally:
            if completed and not transport.closed.is_set() and not response.will_close:
                try:
                    # Drain any trailing chunked terminator (0\r\n\r\n) so the socket returns to IDLE.
                    if not response.isclosed():
                        response.read(256)
                except (OSError, http.client.HTTPException):
                    pass
            response.close()
            if completed:
                transport.release(response)


def default_client():
    from django.apps import apps
    from django.db import DatabaseError
    if apps.ready:
        from .configuration import client_from_configuration, current_configuration
        try:
            return client_from_configuration(current_configuration(), timeout=settings.MCP_RAG_EXECUTION_TIMEOUT_SECONDS)
        except (DatabaseError, ValueError, TypeError):
            return None
    endpoint = getattr(settings, 'MCP_RAG_MODEL_ENDPOINT', '') or ''
    if not endpoint:
        return None
    try:
        return HTTPModelClient(
            endpoint,
            provider=getattr(settings, 'MCP_RAG_MODEL_PROVIDER', 'vllm'),
            model=getattr(settings, 'MCP_RAG_MODEL_NAME', ''),
            token=getattr(settings, 'MCP_RAG_MODEL_TOKEN', ''),
            timeout=settings.MCP_RAG_EXECUTION_TIMEOUT_SECONDS,
        )
    except (TypeError, ValueError):
        # A malformed deployment configuration must fail closed at the model
        # boundary, without exposing endpoint/token details to a user.
        return None


def _generation_options(method, request, *, typed=False):
    # Resolve optional arguments before dispatch. Retrying on TypeError could
    # send the same request twice to a provider or a legacy adapter.
    from inspect import signature
    options = {'enable_thinking': request.enable_thinking} if typed else {}
    if request.json_schema is not None or (request.enable_thinking and not typed):
        parameters = signature(method).parameters
        if request.enable_thinking and 'enable_thinking' in parameters:
            options['enable_thinking'] = True
        if request.json_schema is not None and 'json_schema' in parameters:
            options['json_schema'] = request.json_schema
    return options


def generate(client: ModelClient, request: GenerationRequest) -> str:
    if client is None or not hasattr(client, 'generate'):
        raise RuntimeError('Model client is unavailable')
    options = _generation_options(client.generate, request) if isinstance(client, HTTPModelClient) else {}
    result = client.generate(request.prompt, max_tokens=request.max_tokens, **options)
    if not isinstance(result, str):
        raise RuntimeError('Model returned invalid text')
    return result


def stream_generate(client: ModelClient, request: GenerationRequest):
    if client is None:
        raise RuntimeError('Model client is unavailable')
    if isinstance(client, HTTPModelClient):
        return client.stream(request.prompt, max_tokens=request.max_tokens,
                             **_generation_options(client.stream, request))

    def validated_parts():
        if not hasattr(client, 'stream'):
            yield generate(client, request)
            return
        parts = client.stream(request.prompt, max_tokens=request.max_tokens)
        try:
            for part in parts:
                if not isinstance(part, str):
                    raise RuntimeError('Model returned invalid stream chunk')
                if part:
                    yield part
        finally:
            if hasattr(parts, 'close'):
                parts.close()
    return validated_parts()


def stream_generate_events(client: ModelClient, request: GenerationRequest):
    if isinstance(client, HTTPModelClient):
        return client.stream_events(request.prompt, max_tokens=request.max_tokens,
                                    **_generation_options(client.stream_events, request, typed=True))
    parts = stream_generate(client, request)

    def content_parts():
        try:
            for part in parts:
                if part:
                    yield ModelStreamChunk('content', part)
        finally:
            parts.close()

    return content_parts()
