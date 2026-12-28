"""Network boundary for public evidence. Only the host can resolve a page reference."""
from __future__ import annotations

import io
import ipaddress
import logging
import re
import socket
import ssl
import zlib
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPException, HTTPResponse, HTTPSConnection
from importlib import import_module
from queue import SimpleQueue
from threading import Event
from time import monotonic
from typing import Any
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

from .gateway import _Reader
from .web_sources import preferred_domains

_log = logging.getLogger(__name__)
_BYTES = 4 * 1024 * 1024
_PRIVATE_SUFFIX = (".localhost", ".local", ".localdomain", ".internal", ".home", ".lan", ".onion",
                   ".test", ".invalid", ".example", ".arpa", ".svc", ".corp")
_SENSITIVE = re.compile(r"(?:^|[?&;/])[^?&;/=]*(?:token|secret|passw(?:or)?d|auth|session|sign(?:ature)?"
                        r"|(?:api[-_]?)?key|credential|ticket|nonce|cookie|code|sid|sig)=", re.IGNORECASE)
_Address = ipaddress.IPv4Address | ipaddress.IPv6Address
# Transitional IPv6 addresses can reach a non-public IPv4 destination.
_TRANSITION = tuple(map(ipaddress.ip_network, ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32")))
Guard = Callable[[], None]
LinkMatch = Callable[[str], bool]
SHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class PageError(Exception):
    """Stable reason only. Do not place upstream content, URLs or credentials in logs."""


class _DownloadTimeout(TimeoutError):
    """Only the transport's own deadline can yield a partial navigation page."""


@dataclass(frozen=True, slots=True)
class Page:
    url: str
    title: str
    blocks: tuple[str, ...]
    links: tuple[tuple[str, str], ...] = ()
    headings: tuple[int, ...] = ()


def read_batch(urls: tuple[str, ...], *, fetch: Callable[..., Page], guard: Guard,
               server: str = "", source: str = "",
               index_links: Mapping[str, LinkMatch] | None = None) -> tuple[Page | PageError, ...]:
    """Overlap only selected independent GETs. Run every permission check on the caller."""
    if not 1 <= len(urls) <= 2 or len(set(urls)) != len(urls):
        raise ValueError("Invalid page batch")

    start = monotonic()

    def one(url: str, check: Guard) -> Page | PageError:
        try:
            if index_links and url in index_links:
                return fetch(url, guard=check, server=server, source=source, index_match=index_links[url])
            return fetch(url, guard=check, server=server, source=source)
        except PageError as exc:
            _log.info("web_page.unavailable reason=%s", exc)
            return PageError(str(exc))

    def finish(pages: tuple[Page | PageError, ...]) -> tuple[Page | PageError, ...]:
        guard()
        _log.info("web_page.batch size=%d bodies=%d elapsed_ms=%d", len(pages),
                  sum(isinstance(p, Page) and bool(p.blocks) for p in pages), round(1000 * (monotonic() - start)))
        return pages

    guard()
    if len(urls) == 1:
        return finish((one(urls[0], guard),))

    # Django connections and the SDK's request context belong to the owner.
    # Workers wait for its decision before DNS, connect, GET and every redirect.
    pending: SimpleQueue[Event | None] = SimpleQueue()
    stopped = Event()

    def checkpoint() -> None:
        ticket = Event()
        pending.put(ticket)
        while not stopped.is_set():
            if ticket.wait(0.05):
                return
        raise PermissionError("Page batch cancelled")

    def worker(url: str) -> Page | PageError:
        try:
            return one(url, checkpoint)
        finally:
            pending.put(None)

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="mra-page") as pool:
        try:
            futures = [pool.submit(worker, url) for url in urls]
            remaining = len(futures)
            while remaining:
                ticket = pending.get()
                if ticket is None:
                    remaining -= 1
                else:
                    guard()
                    ticket.set()
            return finish(tuple(f.result() for f in futures))
        finally:
            stopped.set()


def _decode(data: bytes, encoding: str) -> bytes:
    if encoding == "identity":
        return data
    try:
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        body = decoder.decompress(data, _BYTES + 1)
    except zlib.error:
        raise PageError("encoding") from None
    if not body or len(body) > _BYTES:
        raise PageError("size")
    if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
        raise PageError("encoding")
    return body


def _receive(response: HTTPResponse, mime: str, encoding: str, guard: Guard,
             index_probe: Callable[[bytes, str], bool] | None = None) -> tuple[str, str, bytes]:
    """Only complete transfers can supply evidence. A slow HTML index may still supply links."""
    size = response.length
    if size is not None and size > _BYTES:
        raise PageError("size")
    charset = response.headers.get_content_charset() or ""
    data = bytearray()
    plain_html = mime == "text/html" and encoding == "identity"
    probe_at = 32768
    try:
        while len(data) <= _BYTES:
            chunk = response.read1(min(65536, _BYTES + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            # Only a selected directory can finish early. Use the document
            # parser and admitted links, not a substring of raw markup. Space
            # probes geometrically and prefer a full response if already done.
            if (index_probe and plain_html and probe_at <= len(data) < min(size or _BYTES, _BYTES)
                    and probe_at <= 524288):
                probe_at *= 2
                end = data.lower().rfind(b"</a>")
                if end >= 0 and index_probe(prefix := bytes(data[:end + 4]), charset):
                    guard()
                    return "navigation", charset, prefix
    except _DownloadTimeout:
        guard()
        # The suffix may end in the middle of a URL or an encoded character.
        # Keep complete anchors only. A compressed stream must pass all integrity
        # checks, and a truncated response is never a source of facts.
        if plain_html and len(data) <= _BYTES:
            end = data.lower().rfind(b"</a>")
            if end >= 0:
                return "navigation", charset, bytes(data[:end + 4])
        raise
    if not data or len(data) > _BYTES or size is not None and size != len(data):
        raise PageError("size")
    return mime, charset, _decode(bytes(data), encoding)


def public_url(value: str, *, parent: str = "") -> str:
    """Only HTTPS on a public DNS name. Relative links stay on the exact same host."""
    if (not isinstance(value, str) or not value or len(value) > 2000 or not value.isprintable()
            or "\\" in value or "\ufffd" in value or value != value.strip() or value.startswith("#")):
        return ""
    try:
        parsed = urlsplit(urljoin(parent, value) if parent else value)
        host = parsed.hostname or ""
        if (parsed.scheme not in ("http", "https") or not host or parsed.username is not None
                or parsed.netloc.endswith(":") or parsed.port not in (None, 443 if parsed.scheme == "https" else 80)
                or (parent and urlsplit(parent).hostname != host)):
            return ""
        host = preferred_domains((host,))[0]
        if (host.endswith(_PRIVATE_SUFFIX) or not host.split(".")[-1].isalpha()
                or len(host.split(".")[-1]) < 2):
            return ""
        resource = unquote(parsed.path + "?" + parsed.query, errors="strict")
        if (not resource.isprintable() or "\\" in resource or "\ufffd" in resource or _SENSITIVE.search(resource)
                or "://" in resource or re.search(r"%[0-9a-fA-F]{2}", resource)):
            return ""
        path = quote(parsed.path or "/", safe="/%:@!$&'()*+,;=-._~")
        query = quote(parsed.query, safe="?/%:@!$&'()*+,;=-._~")
        url = urlunsplit(("https", host, path, query, ""))
        return url if len(url) <= 2000 else ""
    except ValueError:
        return ""


def _addresses(host: str, server: str, source: str, left: Callable[[], float]) -> tuple[_Address, ...]:
    if server:
        try:
            dns = import_module("dns.resolver").Resolver(configure=False)
            dns.nameservers = [server]
            # An explicitly chosen DNS server is useful on hosts with split DNS.
            # Never switch resolvers on failure or accept synthetic proxy addresses.
            records = dns.resolve(host + ".", "A", source=source or None, search=False, lifetime=left())
            ips = {ipaddress.ip_address(item.address) for item in records}
        except (ImportError, OSError, ValueError):
            raise PageError("dns") from None
        except Exception as exc:
            if type(exc).__module__.startswith("dns."):
                raise PageError("dns") from None
            raise
    else:
        try:
            ips = {ipaddress.ip_address(str(answer[4][0]))
                   for answer in socket.getaddrinfo(host + ".", 443, type=socket.SOCK_STREAM)}
        except (OSError, ValueError):
            raise PageError("dns") from None
    if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback
                      or ip.is_link_local or ip.is_unspecified or ip.is_private
                      or isinstance(ip, ipaddress.IPv6Address) and (
                          ip.ipv4_mapped or ip.is_site_local or ip.scope_id
                          or any(ip in net for net in _TRANSITION)) for ip in ips):
        raise PageError("blocked_address")
    return tuple(sorted(ips, key=lambda item: (item.version, int(item))))


def _fetch(url: str, server: str, source: str, guard: Guard,
           left: Callable[[], float], index_match: LinkMatch | None = None) -> tuple[str, str, bytes]:
    target = urlsplit(url)
    host = target.hostname or ""
    addresses = _addresses(host, server, source, left)
    context = ssl.create_default_context()
    body_end = idle_end = 0.0
    next_check = monotonic() + 1.0

    def probe(prefix: bytes, charset: str) -> bool:
        from .web_document import extract_page

        if index_match is None:
            return False
        try:
            index = extract_page(url, "text/html", charset, prefix)
        except PageError:
            return False
        return any(index_match(label) for _, label in index.links)

    def remaining() -> float:
        nonlocal next_check
        if monotonic() >= next_check:
            guard()
            next_check = monotonic() + 1.0
        if not body_end:
            return left()
        seconds = min(body_end, idle_end) - monotonic()
        if seconds <= 0:
            raise _DownloadTimeout
        return seconds

    class Response(HTTPResponse):
        def __init__(self, sock: socket.socket, **options: Any):
            super().__init__(sock, **options)
            previous = self.fp
            self.fp = io.BufferedReader(_Reader(sock, remaining))
            previous.close()

        def read1(self, n: int = -1) -> bytes:
            nonlocal idle_end
            chunk = super().read1(n)
            if chunk:
                idle_end = monotonic() + 6.0
            return chunk

    for address in addresses:
        guard()
        family = socket.AF_INET if address.version == 4 else socket.AF_INET6
        with socket.socket(family, socket.SOCK_STREAM) as raw:
            raw.settimeout(min(3.0, left()))
            try:
                raw.connect((str(address), 443))
            except OSError:
                continue
            if ipaddress.ip_address(raw.getpeername()[0]) != address:
                raise PageError("peer")
            raw.settimeout(left())
            with context.wrap_socket(raw, server_hostname=host) as sock, closing(
                HTTPSConnection(host, timeout=left(), context=context)
            ) as conn:
                # No second DNS lookup, ambient proxy, referrer, cookies or application headers.
                conn.sock = sock
                conn.response_class = Response
                guard()
                conn.request("GET", target.path + ("?" + target.query if target.query else ""), headers={
                    # Some sites return a compact Markdown view with no navigation for */*.
                    "User-Agent": "MCP-RAG-PageReader/1.0", "Accept": "text/html",
                    "Accept-Encoding": "gzip", "Connection": "close",
                })
                with conn.getresponse() as response:
                    if response.status in {301, 302, 303, 307, 308}:
                        return "redirect", response.getheader("Location") or "", b""
                    if response.status != 200:
                        raise PageError("http_" + str(response.status))
                    mime = response.headers.get_content_type()
                    encoding = response.getheader("Content-Encoding", "identity").lower()
                    if (not response.headers.get("Content-Type") or mime not in
                            {"text/html", "text/plain", "text/markdown", "application/xhtml+xml", "application/pdf", SHEET}
                            or encoding not in ("identity", "gzip")):
                        raise PageError("unsupported_type")
                    # Do not consume the entire transfer window in DNS/TLS. Bound
                    # both wire and inflated bytes, stalls and slow-drip responses.
                    body_end = monotonic() + 18.0
                    idle_end = monotonic() + 6.0
                    return _receive(response, mime, encoding, guard, probe if index_match else None)
    raise PageError("connect")


def read_page(value: str, *, guard: Guard, server: str = "", source: str = "",
              index_match: LinkMatch | None = None) -> Page:
    """One public document, with a separate download budget from model generation."""
    from .web_document import extract_page

    end = monotonic() + 10.0

    def left() -> float:
        seconds = end - monotonic()
        if seconds <= 0:
            raise TimeoutError
        return seconds

    seen: set[str] = set()
    url = public_url(value)
    try:
        for _ in range(4):
            if not url or url in seen:
                raise PageError("blocked_url")
            seen.add(url)
            guard()
            mime, info, data = _fetch(url, server, source, guard, left, index_match)
            guard()
            if mime == "navigation":
                page = extract_page(url, "text/html", info, data)
                if not page.links:
                    raise PageError("transport")
                _log.info("web_page.navigation_only links=%d", len(page.links))
                return Page(url, "", (), page.links)
            if mime != "redirect":
                return extract_page(url, mime, info, data)
            url = public_url(info, parent=url)
            index_match = None
        raise PageError("redirects")
    except (TimeoutError, ssl.SSLError, HTTPException, OSError, UnicodeError, ValueError, RecursionError) as exc:
        # PermissionError is also an OSError. Never turn revocation into a failed page.
        if isinstance(exc, PermissionError):
            raise
        _log.info("web_page.transport_error type=%s", type(exc).__name__)
        raise PageError("transport") from None
    finally:
        guard()
