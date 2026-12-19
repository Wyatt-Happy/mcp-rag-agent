"""Trusted project settings shared across execution boundaries."""
from __future__ import annotations

from dataclasses import dataclass
from threading import TIMEOUT_MAX

DEFAULT_EXECUTION_TIMEOUT_SECONDS = 36_000


@dataclass(frozen=True, slots=True)
class ExecutionSettings:
    timeout_seconds: float = DEFAULT_EXECUTION_TIMEOUT_SECONDS
    max_concurrency: int = 1

    def __post_init__(self) -> None:
        if (type(self.timeout_seconds) not in (int, float) or not 0 < self.timeout_seconds <= TIMEOUT_MAX
                or type(self.max_concurrency) is not int or not 1 <= self.max_concurrency <= 8):
            raise ValueError("Invalid execution timeout or concurrency")

    @classmethod
    def parse(cls, value: object) -> ExecutionSettings:
        if type(value) is not dict or not value.keys() <= {"timeout_seconds", "max_concurrency"}:
            raise ValueError("Expected execution settings")
        return cls(**value)
