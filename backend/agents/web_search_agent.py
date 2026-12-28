"""Independent public search graph. Only the admitted public span crosses to SearXNG."""
import json
from typing import Callable, TypedDict

from django.conf import settings
from django.utils import timezone
from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context

from agent_runtime.web_pages import read_batch, read_page
from agent_runtime.web_research import Decision, Lookup, research
from agent_runtime.web_sources import (SEARCH_REVIEW, needs_fallback_search, public_alternative, rank_web_results,
                                search_approved)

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


def read_public_sources(question, query, first, *, running, decide, allow_supplement, full_question,
                        alternative='', parts=(), search=None, enabled=None):
    """Bridge the shared read/verify loop to Django's cancellable control stream."""
    if first['status'] not in {'ok', 'not_found'}:
        return first

    def allowed():
        # A host-supplied check may narrow, but cannot replace, the installation policy.
        return (settings.MCP_RAG_WEB_READ_PAGES and web_search_enabled()
                and (enabled is None or enabled is web_search_enabled or enabled()))

    def guard():
        if not running() or not allowed():
            raise PermissionError('web_search_revoked')

    flow = research(question, query, first.get('data', []), allow_supplement=allow_supplement,
                    alternative=alternative or '', full_question=full_question, today=timezone.localdate(), parts=parts)
    value = None
    try:
        while True:
            guard()
            try:
                action = flow.send(value)
            except StopIteration as done:
                guard()
                result = done.value
                if result['status'] == 'ok':
                    return {'status': 'ok', 'data': result['web']}
                if result['status'] in ('insufficient_body', 'page_unavailable'):
                    return {'status': result['status']}
                return {'status': 'not_found' if result['status'] == 'no_record' else 'unavailable'}
            if isinstance(action, Decision):
                prompt = action.instruction + '\n' + json.dumps(
                    {'question': question, **action.data}, ensure_ascii=False)
                value = yield from decide(prompt, action.schema)
            elif isinstance(action, Lookup):
                extra = run_web_search(action.query, running=running, search=search, enabled=allowed)
                if extra['status'] == 'cancelled':
                    return extra
                value = extra.get('data', []) if extra['status'] in {'ok', 'not_found'} else None
            else:
                value = read_batch(action.urls, fetch=read_page, guard=guard, index_links=action.index_links,
                                   server=settings.MCP_RAG_WEB_DNS_SERVER, source=settings.MCP_RAG_WEB_DNS_SOURCE)
    except PermissionError:
        return {'status': 'cancelled'}


def review_public_followup(question, query, candidate, first):
    """Only authorized current-turn words and no provider text enter the control prompt."""
    if first.get('status') not in {'ok', 'not_found'}:
        return None
    alternative = public_alternative(candidate, question)
    if not alternative or not needs_fallback_search(first.get('data', ()), query=query, alternative=alternative):
        return None
    return SEARCH_REVIEW + '\n' + json.dumps(
        {'question': question, 'previous_query': query, 'candidate': alternative}, ensure_ascii=False)


def complete_public_followup(question, query, candidate, first, decision, *, running):
    """Never let the reviewer write search words. A denial or an outage must not retry."""
    if not running():
        return {'status': 'cancelled'}
    if not web_search_enabled():
        return {'status': 'unavailable'}
    if not isinstance(decision, str) or not review_public_followup(question, query, candidate, first):
        return first
    if not search_approved(decision):
        return first
    second = run_web_search(candidate, running=running)
    if second['status'] == 'cancelled' or not running():
        return {'status': 'cancelled'}
    if not web_search_enabled():
        return {'status': 'unavailable'}
    if second['status'] != 'ok':
        return first if first['status'] == 'ok' else second
    rows = rank_web_results([*first.get('data', ()), *second['data']], query=query, alternative=candidate)
    return {'status': 'ok', 'data': rows} if rows else {'status': 'not_found'}
