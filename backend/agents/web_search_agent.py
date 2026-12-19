"""Independent public search graph. Only the admitted public span crosses to SearXNG."""
from typing import Callable, TypedDict

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from retrieval.web_search import WebSearchError, search_web, web_search_enabled


class _PublicSearchState(TypedDict, total=False):
    public_query: str
    running: Callable[[], bool]
    search: Callable[[str], list[dict]]
    enabled: Callable[[], bool]
    status: str
    data: list[dict]


def _search(state):
    running = state['running']
    if not running():
        return {'status': 'cancelled'}
    if not state['enabled']():
        return {'status': 'unavailable'}
    if not state['public_query']:
        return {'status': 'invalid'}
    try:
        rows = state['search'](state['public_query'])
    except WebSearchError:
        rows = None
    if not running():
        return {'status': 'cancelled'}
    if rows is None or not state['enabled']():
        return {'status': 'unavailable'}
    return {'status': 'ok', 'data': rows} if rows else {'status': 'not_found'}


_builder = StateGraph(_PublicSearchState)
_builder.add_node('search_public_sources', _search)
_builder.add_edge(START, 'search_public_sources')
_builder.add_edge('search_public_sources', END)
_graph = _builder.compile()


def run_web_search(public_query: str, *, running: Callable[[], bool], search=None, enabled=None):
    """Run the public-only graph and project a receipt for the caller."""
    with tracing_context(enabled=False):
        result = _graph.invoke({'public_query': public_query, 'running': running,
                                'search': search or search_web, 'enabled': enabled or web_search_enabled})
    return {key: result[key] for key in ('status', 'data') if key in result}
