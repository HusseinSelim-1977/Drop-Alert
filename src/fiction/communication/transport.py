from __future__ import annotations

import contextlib
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Any


class Transport(ABC):
    @abstractmethod
    async def send(self, payload: dict[str, Any]) -> bool:
        """Send a payload and return True on success."""

    @abstractmethod
    async def close(self) -> None:
        """Close underlying resources."""


class RetryPolicy:
    def __init__(
        self,
        max_attempts: int = 3,
        base_delay: float = 1.0,
        max_delay: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if base_delay < 0:
            raise ValueError("base_delay must be >= 0")
        if max_delay < 0:
            raise ValueError("max_delay must be >= 0")
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._sleep = sleep

    def delay_for(self, attempt: int) -> float:
        """Deterministic exponential backoff for a 1-based attempt number."""
        if self.base_delay == 0 or self.max_delay == 0:
            return 0.0
        try:
            delay = self.base_delay * (2 ** max(0, attempt - 1))
        except OverflowError:
            return float(self.max_delay)
        return float(min(self.max_delay, delay))

    async def sleep_before_retry(self, attempt: int) -> None:
        delay = self.delay_for(attempt)
        if self._sleep is not None:
            await self._sleep(delay)
            return
        import asyncio

        await asyncio.sleep(delay)


async def send_with_retry(
    transport: Transport,
    payload: dict[str, Any],
    policy: RetryPolicy,
) -> bool:
    for attempt in range(1, policy.max_attempts + 1):
        with contextlib.suppress(Exception):
            if await transport.send(payload):
                return True
        if attempt < policy.max_attempts:
            await policy.sleep_before_retry(attempt)
    return False
