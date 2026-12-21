"""Trusted project settings shared across execution boundaries."""
from __future__ import annotations

from dataclasses import dataclass
from threading import TIMEOUT_MAX

DEFAULT_EXECUTION_TIMEOUT_SECONDS = 36_000


@dataclass(frozen=True, slots=True)
class ExecutionSettings:
    timeout_seconds: float | None = None
    max_concurrency: int = 1

    def __post_init__(self) -> None:
        timeout = self.timeout_seconds
        if (timeout is not None and (type(timeout) not in (int, float) or not 0 < timeout <= TIMEOUT_MAX)
                or type(self.max_concurrency) is not int or not 1 <= self.max_concurrency <= 8):
            raise ValueError("Invalid execution timeout or concurrency")

    @property
    def operation_timeout_seconds(self) -> float:
        """Keep bounded non-generative operations independent of the optional turn deadline."""
        return DEFAULT_EXECUTION_TIMEOUT_SECONDS if self.timeout_seconds is None else self.timeout_seconds

    @classmethod
    def parse(cls, value: object) -> ExecutionSettings:
        if (type(value) is not dict or not value.keys() <= {"timeout_seconds", "max_concurrency"}
                or "timeout_seconds" in value and value["timeout_seconds"] is None):
            raise ValueError("Expected execution settings")
        return cls(**value)
