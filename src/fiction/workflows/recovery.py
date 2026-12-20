"""Retry policy shared by recovery workflows."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from fiction.models.events import Event

from .engine import BusProtocol, _publish


class RecoveryPolicy:
    """Exponential backoff with a hard attempt ceiling.

    ``delay(attempt)`` waits ``backoff * 2 ** (attempt - 1)`` seconds, capped
    at ``max_delay``.  Both decisions can be observed through the
    ``workflow.recovery`` event.
    """

    def __init__(
        self,
        bus: BusProtocol | None = None,
        max_attempts: int = 3,
        backoff: float = 1.0,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        workflow_id: str = "",
        max_delay: float = 60.0,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if backoff < 0:
            raise ValueError("backoff must not be negative")
        if max_delay < 0:
            raise ValueError("max_delay must not be negative")

        self.bus = bus
        self.max_attempts = int(max_attempts)
        self.backoff = float(backoff)
        self.sleep = sleep or asyncio.sleep
        self.workflow_id = workflow_id
        self.max_delay = float(max_delay)

    async def should_retry(self, attempt: int) -> bool:
        """Return ``True`` while another attempt is permitted.

        ``attempt`` is the **most recent** attempt number.
        ``should_retry(1)`` means "should we retry after attempt 1?"
        """

        allowed = attempt < self.max_attempts
        await self._emit(
            {
                "workflow_id": self.workflow_id,
                "attempt": attempt,
                "max_attempts": self.max_attempts,
                "will_retry": allowed,
            }
        )
        return allowed

    async def delay(self, attempt: int) -> float:
        """Sleep for the exponential delay for ``attempt`` and return it."""

        exponent = max(0, attempt - 1)
        if self.backoff == 0 or self.max_delay == 0:
            seconds = 0.0
        elif exponent >= 1024:
            seconds = self.max_delay
        else:
            seconds = min(self.backoff * (2.0**exponent), self.max_delay)
        await self._emit(
            {
                "workflow_id": self.workflow_id,
                "attempt": attempt,
                "delay": seconds,
                "will_retry": True,
            }
        )
        await self.sleep(seconds)
        return seconds

    async def _emit(self, payload: dict[str, Any]) -> None:
        await _publish(self.bus, Event("workflow.recovery", payload))


__all__ = ["RecoveryPolicy"]
