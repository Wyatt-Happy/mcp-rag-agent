"""Optional SearXNG client. The host must approve the public query before calling search.

Only the query crosses this boundary. The adapter never opens a result URL or
receives conversation history, user credentials, tools or document content.
"""
import io
import socket
from contextlib import closing
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection
from threading import TIMEOUT_MAX
from time import monotonic
from typing import Any
from urllib.parse import urlencode, urlsplit

from .capabilities import QUERY_LIMIT, public_query_parts, validate_web_endpoint
from .execution import DEFAULT_EXECUTION_TIMEOUT_SECONDS
from .gateway import GatewayError, _address, _read_json, _Reader

__all__ = ("QUERY_LIMIT", "SNIPPET_LIMIT", "WebSearchAgent", "WebSearchError", "public_query_parts")
SNIPPET_LIMIT = 500
_MAX_BYTES = 2_000_000


class WebSearchError(RuntimeError):
    """No query, upstream body or endpoint in the stable error message."""


def _clean(value: object, limit: int) -> str:
    if type(value) is not str:
        return ""
    text = " ".join(value.split())[:limit]
    return text if text.isprintable() else ""


def _result(row: Any) -> dict[str, str] | None:
    url = row.get("url") if type(row) is dict else None
    if (type(url) is not str or not url.isprintable() or len(url) > 2_000
            or " " in url or "\\" in url):
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.port == 0):
            return None
    except ValueError:
        return None
    return {"title": _clean(row.get("title"), 200) or parts.hostname[:200], "url": url,
            "snippet": _clean(row.get("content"), SNIPPET_LIMIT)}


@dataclass(frozen=True, slots=True)
class WebSearchAgent:
    endpoint: str
    max_results: int = 5
    timeout: float = DEFAULT_EXECUTION_TIMEOUT_SECONDS
    engines: str = field(default="", kw_only=True)

    def __post_init__(self) -> None:
        validate_web_endpoint(self.endpoint)
        if (type(self.max_results) is not int or not 1 <= self.max_results <= 20
                or type(self.timeout) not in (int, float) or not 0 < self.timeout <= TIMEOUT_MAX
                or type(self.engines) is not str or len(self.engines) > 1024 or not self.engines.isprintable()):
            raise ValueError("Invalid SearXNG settings")

    def search(self, query: str) -> list[dict[str, str]]:
        """Search the already-approved public span; an empty list means a valid no-hit response."""
        text = _clean(query, QUERY_LIMIT)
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
                    rows = _read_json(response, _MAX_BYTES).get("results")
                    if type(rows) is not list:
                        raise WebSearchError("web_search_failed")
                    remaining()
        except (OSError, HTTPException, GatewayError, ValueError, RecursionError):
            raise WebSearchError("web_search_failed") from None
        found: dict[str, dict[str, str]] = {}
        for row in rows:
            item = _result(row)
            if item is not None:
                found.setdefault(item["url"], item)
                if len(found) == self.max_results:
                    break
        return list(found.values())
