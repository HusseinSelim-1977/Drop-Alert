"""Polling session monitor with change-only events and adaptive backoff."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import math
import time
from collections.abc import Awaitable, Callable
from typing import Any

from fiction.models.events import Event
from fiction.models.sessions import SessionState

from .state_detector import DetectionSignals, classify


async def _publish(bus: Any, event: Event) -> None:
    """Publish through the runtime bus, tolerating either common method name."""

    publisher = getattr(bus, "publish", None) or getattr(bus, "emit", None)
    if publisher is None:
        return
    result = publisher(event)
    if inspect.isawaitable(result):
        await result


class SessionMonitor:
    """Watch a single application session.

    ``probe`` is called on every check and must return
    :class:`DetectionSignals`.  The monitor owns no I/O itself, which keeps the
    state machine deterministic and easy to test.
    """

    def __init__(
        self,
        bus: Any,
        session_id: str,
        application: str,
        probe: Callable[[], Awaitable[DetectionSignals]],
        poll_interval: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
        max_backoff: float = 60.0,
    ) -> None:
        if not math.isfinite(poll_interval) or poll_interval <= 0:
            raise ValueError("poll_interval must be a positive finite number")
        if not math.isfinite(max_backoff):
            raise ValueError("max_backoff must be finite")

        self.bus = bus
        self.session_id = session_id
        self.application = application
        self.probe = probe
        self.poll_interval = float(poll_interval)
        self.clock = clock
        # Never let a caller-provided ceiling sit below the base interval.
        self.max_backoff = max(float(max_backoff), self.poll_interval)

        # Public, inspectable monitor state.
        self.state: SessionState = SessionState.UNKNOWN
        self.interval = self.poll_interval
        self.last_checked: float | None = None
        self.checks = 0

        self._lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        """Start background polling.  Calling ``start`` twice is a no-op."""

        if self.running:
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(
            self._run(), name=f"fiction-session-monitor:{self.session_id}"
        )

    async def stop(self) -> None:
        """Stop polling and await the background task."""

        self._stop_event.set()
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    async def check_once(self) -> SessionState:
        """Run one probe and publish an event only when the state changed."""

        async with self._lock:
            try:
                signals = await self.probe()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - probes are untrusted boundaries
                # A broken/offline probe tells us nothing about the login state.
                signals = DetectionSignals(network_error=True)

            if not isinstance(signals, DetectionSignals):
                signals = DetectionSignals(network_error=True)

            old_state = self.state
            new_state = classify(signals)
            self.state = new_state
            self.checks += 1
            self.last_checked = self.clock()
            self._adapt_interval(new_state)

            if new_state != old_state:
                payload = {
                    "old": old_state,
                    "new": new_state,
                    "session_id": self.session_id,
                    "application": self.application,
                    "requires_user_action": new_state is SessionState.AUTHENTICATION_REQUIRED,
                }
                await _publish(self.bus, Event("session.state_changed", payload))
            return new_state

    def _adapt_interval(self, state: SessionState) -> None:
        if state is SessionState.ACTIVE:
            self.interval = self.poll_interval
        elif state in (SessionState.UNKNOWN, SessionState.FAILED):
            self.interval = min(max(self.interval * 2.0, self.poll_interval), self.max_backoff)

    async def _run(self) -> None:
        while not self._stop_event.is_set():
            await self.check_once()
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval)
            except TimeoutError:
                continue


__all__ = ["SessionMonitor"]
