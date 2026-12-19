from dataclasses import dataclass
import re


_SCOPE = re.compile(r'^kb:([1-9][0-9]*)$')


@dataclass(frozen=True)
class AgentCheckpoint:
    run_id: str
    user_id: int
    scope: frozenset[str]
    step: int
    calls: int
    status: str = 'paused'

    def __post_init__(self):
        if (not isinstance(self.run_id, str) or not self.run_id.strip()
                or type(self.user_id) is not int or self.user_id < 1
                or type(self.scope) is not frozenset or not self.scope
                or any(not isinstance(item, str) or _SCOPE.fullmatch(item) is None
                       for item in self.scope)
                or type(self.step) is not int or self.step < 0
                or type(self.calls) is not int or self.calls < 0
                or not isinstance(self.status, str)
                or self.status not in {'paused', 'running', 'cancelled', 'completed', 'failed'}):
            raise ValueError('Invalid agent checkpoint')
