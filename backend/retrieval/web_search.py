"""Django policy for the optional self-hosted SearXNG transport."""
from urllib.parse import urlsplit

from agent_runtime.capabilities import validate_web_endpoint
from agent_runtime.execution import DEFAULT_EXECUTION_TIMEOUT_SECONDS
from agent_runtime.web import QUERY_LIMIT, SNIPPET_LIMIT, WebSearchAgent, WebSearchError
from django.conf import settings

__all__ = ('QUERY_LIMIT', 'SNIPPET_LIMIT', 'TIMEOUT_SECONDS', 'WebSearchError', 'search_web',
           'web_search_configured', 'web_search_enabled')
TIMEOUT_SECONDS = DEFAULT_EXECUTION_TIMEOUT_SECONDS


def _service_url():
    value = getattr(settings, 'MCP_RAG_WEB_SEARCH_URL', '')
    url = value.strip() if isinstance(value, str) else ''
    try:
        validate_web_endpoint(url)
        if urlsplit(url).scheme != 'http':
            raise ValueError
    except ValueError:
        raise WebSearchError('web_search_unconfigured') from None
    return url.rstrip('/')


def web_search_configured():
    try:
        _service_url()
    except WebSearchError:
        return False
    return True


def web_search_enabled():
    from .models import WebSearchPolicy
    policy = WebSearchPolicy.objects.filter(pk=1).first()
    return bool(policy and policy.enabled) and web_search_configured()


def search_web(query, *, limit=5):
    """Recheck the admin switch at dispatch, including for direct callers."""
    if not web_search_enabled():
        raise WebSearchError('web_search_unconfigured')
    try:
        client = WebSearchAgent(_service_url(), max_results=limit, timeout=TIMEOUT_SECONDS,
                                engines=settings.MCP_RAG_WEB_SEARCH_ENGINES, read_pages=settings.MCP_RAG_WEB_READ_PAGES,
                                dns_server=settings.MCP_RAG_WEB_DNS_SERVER if settings.MCP_RAG_WEB_READ_PAGES else '',
                                dns_source=settings.MCP_RAG_WEB_DNS_SOURCE if settings.MCP_RAG_WEB_READ_PAGES else '')
        return client.search(query)
    except ValueError:
        raise WebSearchError('web_search_failed') from None
