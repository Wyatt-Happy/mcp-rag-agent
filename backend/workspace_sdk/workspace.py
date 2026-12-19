"""Host-only Django binding, created once per selected running turn.

Run the SDK callbacks with asgiref.sync.sync_to_async as the application's
runner to keep database bindings in the request's thread-sensitive context.
"""
from collections.abc import Callable

from agent_runtime import Evidence, Resource, Subject

from .knowledge import _bind_context


class WorkspaceBinding:
    """Allow one host-selected agent to search the current authorized workspace."""

    def __init__(self, actor, run_id: int, execution_generation: int, *,
                 application: str, agent_name: str):
        self._checks: list[tuple[str, tuple[Evidence, ...], Callable[[], tuple[Evidence, ...]]]] = []
        self._context, self._current = _bind_context(
            actor, run_id, execution_generation, observe=self._observe)
        self._subject = Subject(application, str(self._context.identity.user_id))
        self._agent = Resource(application, 'agents', agent_name)
        self._knowledge = Resource(application, 'knowledge', 'search')

    def _observe(self, query: str, hits: tuple[Evidence, ...],
                 check: Callable[[], tuple[Evidence, ...]]) -> None:
        self._checks.append((query, hits, check))

    def identity(self) -> Subject:
        return self._subject

    def search(self, query: str) -> tuple[Evidence, ...]:
        return self._context.knowledge.search(query)

    def authorize(self, subject: Subject, resource: Resource, action: str,
                  arguments: object, data: object) -> bool:
        if subject != self._subject:
            return False
        try:
            if resource == self._agent and action == 'invoke' and arguments is None and data is None:
                self._current()
                return True
            if (resource != self._knowledge or action != 'search' or type(arguments) is not dict
                    or set(arguments) != {'query'} or type(arguments['query']) is not str
                    or not arguments['query'].strip()):
                return False
            if data is None:
                self._current()
                return True
            checks = [check for query, hits, check in self._checks
                      if query == arguments['query'] and data == hits]
            return bool(checks) and all(check() == data for check in checks)
        except PermissionError:
            return False
