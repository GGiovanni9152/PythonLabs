from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from school.jobs.failures import FailureKind, classify, error_code


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay: float = 0.1
    multiplier: float = 2.0
    max_delay: float = 5.0
    jitter: str = "full" 

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts >= 1")
        if self.base_delay < 0 or self.multiplier < 1 or self.max_delay < self.base_delay:
            raise ValueError("bad backoff parameters")
        if self.jitter not in ("none", "full", "equal"):
            raise ValueError("jitter must be none|full|equal")

    def delay(self, attempt: int, rng: random.Random) -> float:
        raw = min(self.base_delay * (self.multiplier ** (attempt - 1)), self.max_delay)
        if self.jitter == "none":
            return raw
        if self.jitter == "full":
            return rng.uniform(0.0, raw)
        return raw / 2 + rng.uniform(0.0, raw / 2)

@dataclass(frozen=True, slots=True)
class RetryAttempt:
    attempt: int
    error_code: str
    kind: FailureKind
    delay: float
    duration_ms: float = 0.0


async def run_with_retry(
        fn: Callable[[int], Awaitable[Any]],
        policy: RetryPolicy,
        *,
        record: list[RetryAttempt],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
    ) -> Any:
    rng = rng if rng is not None else random.Random(0)
    for attempt in range(1, policy.max_attempts + 1):
        t0 = time.perf_counter()
        try:
            return await fn(attempt)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            spent = (time.perf_counter() - t0) * 1000
            kind = classify(exc)
            code = error_code(exc)
            if kind is FailureKind.PERMANENT or attempt == policy.max_attempts:
                record.append(RetryAttempt(attempt, code, kind, 0.0, spent))
                raise
            delay = policy.delay(attempt, rng)
            record.append(RetryAttempt(attempt, code, kind, delay, spent))
            await sleep(delay)