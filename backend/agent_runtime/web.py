"""Optional SearXNG client. The host must approve the public query before calling search.

Only the query crosses this boundary. Optional page reads use a separate
public-only transport with no access to the private search endpoint.
"""
import io
import ipaddress
import logging
import re
import socket
from contextlib import closing
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection
from threading import TIMEOUT_MAX
from time import monotonic
from typing import Any
from urllib.parse import urlencode

from .capabilities import QUERY_LIMIT, public_query_parts, validate_web_endpoint
from .execution import DEFAULT_EXECUTION_TIMEOUT_SECONDS
from .gateway import GatewayError, _address, _read_json, _Reader
from .web_sources import SNIPPET_LIMIT, clean_text, preferred_domains, rank_web_results

__all__ = ("QUERY_LIMIT", "SNIPPET_LIMIT", "WebSearchAgent", "WebSearchError", "public_query_parts")
_MAX_BYTES = 2_000_000
_MAX_CANDIDATES = 100
_log = logging.getLogger(__name__)


class WebSearchError(RuntimeError):
    """No query, upstream body or endpoint in the stable error message."""


@dataclass(frozen=True, slots=True)
class WebSearchAgent:
    endpoint: str
    max_results: int = 5
    timeout: float = DEFAULT_EXECUTION_TIMEOUT_SECONDS
    engines: str = field(default="", kw_only=True)
    preferred_sites: tuple[str, ...] = field(default=(), kw_only=True)
    read_pages: bool = field(default=False, kw_only=True)
    dns_server: str = field(default="", kw_only=True)
    dns_source: str = field(default="", kw_only=True)

    def __post_init__(self) -> None:
        validate_web_endpoint(self.endpoint)
        object.__setattr__(self, "preferred_sites", preferred_domains(self.preferred_sites))
        if (type(self.max_results) is not int or not 1 <= self.max_results <= 20
                or type(self.timeout) not in (int, float) or not 0 < self.timeout <= TIMEOUT_MAX
                or type(self.engines) is not str or len(self.engines) > 1024
                or self.engines and not re.fullmatch(r"[\w.-][\w .-]*(?:, *[\w.-][\w .-]*)*", self.engines)
                or type(self.read_pages) is not bool or type(self.dns_server) is not str
                or type(self.dns_source) is not str or self.dns_source and not self.dns_server):
            raise ValueError("Invalid SearXNG settings")
        for ip in (self.dns_server, self.dns_source):
            if ip and (not self.read_pages or ipaddress.ip_address(ip).is_multicast or "%" in ip):
                raise ValueError("Invalid page DNS settings")

    def search(self, query: str) -> list[dict[str, str]]:
        """Search the already-approved public span; an empty list means a valid no-hit response."""
        text = clean_text(query, QUERY_LIMIT)
        if not text:
            raise ValueError("Expected a public query")
        args = {"q": text, "format": "json", "language": "zh-CN", "safesearch": "1"}
        if self.engines:
            args["engines"] = self.engines
        host, port, tls = _address(self.endpoint, "/search")
        end = monotonic() + self.timeout

        def remaining() -> float:
            left = end - monotonic()
            if left <= 0:
                raise TimeoutError
            return left

        class Response(HTTPResponse):
            def __init__(self, sock: socket.socket, **options: Any):
                super().__init__(sock, **options)
                previous = self.fp
                self.fp = io.BufferedReader(_Reader(sock, remaining))
                previous.close()

        # Direct connections do not discover HTTP proxies or follow redirects.
        connection = HTTPSConnection if tls else HTTPConnection
        try:
            with closing(connection(host, port, timeout=remaining())) as conn:
                conn.response_class = Response
                conn.request("GET", "/search?" + urlencode(args), headers={"Accept": "application/json"})
                with conn.getresponse() as response:
                    if response.status != 200:
                        raise WebSearchError("web_search_failed")
                    payload = _read_json(response, _MAX_BYTES)
                    rows = payload.get("results")
                    if type(rows) is not list:
                        raise WebSearchError("web_search_failed")
                    failures = payload.get("unresponsive_engines")
                    if isinstance(failures, list) and failures:
                        _log.info("web_search.engine_failures count=%d results=%d", len(failures), len(rows))
                        if not rows:
                            raise WebSearchError("web_search_unavailable")
                    remaining()
        except (OSError, HTTPException, GatewayError, ValueError, RecursionError):
            raise WebSearchError("web_search_failed") from None
        # Rank a bounded pool before truncating. Even a small JSON response can
        # contain many thousands of URLs. Preferences never enter the request.
        projected = ({"title": row.get("title"), "url": row.get("url"), "snippet": row.get("content")}
                     for row in rows[:_MAX_CANDIDATES] if type(row) is dict)
        return rank_web_results(projected, query=text, preferred_sites=self.preferred_sites,
                                max_results=20 if self.read_pages else self.max_results)
