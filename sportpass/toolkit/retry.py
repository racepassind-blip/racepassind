"""Bounded retry and timeout-budget primitives."""

from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Callable, TypeVar


T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class BackoffPolicy:
    max_attempts: int = 3
    base_seconds: float = 0.25
    max_seconds: float = 5.0
    jitter_ratio: float = 0.2

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        if self.base_seconds < 0 or self.max_seconds < self.base_seconds:
            raise ValueError("backoff bounds are invalid")
        if not 0 <= self.jitter_ratio <= 1:
            raise ValueError("jitter_ratio must be between zero and one")

    def delay(self, attempt: int, *, random_value: float | None = None) -> float:
        if attempt < 1:
            raise ValueError("attempt must be one-based")
        raw = min(self.max_seconds, self.base_seconds * (2 ** (attempt - 1)))
        if self.jitter_ratio == 0:
            return raw
        sample = random.random() if random_value is None else random_value
        return max(0.0, raw * (1 - self.jitter_ratio + (2 * self.jitter_ratio * sample)))


def retry_call(
    operation: Callable[[], T],
    *,
    policy: BackoffPolicy | None = None,
    retryable: Callable[[Exception], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    selected = policy or BackoffPolicy()
    last_error: Exception | None = None
    for attempt in range(1, selected.max_attempts + 1):
        try:
            return operation()
        except Exception as error:  # noqa: BLE001 - the caller controls retryability.
            last_error = error
            if attempt == selected.max_attempts or (retryable and not retryable(error)):
                raise
            sleep(selected.delay(attempt))
    raise RuntimeError("retry loop exited without a result") from last_error
