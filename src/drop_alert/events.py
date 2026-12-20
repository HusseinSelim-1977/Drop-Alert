"""Bounded asyncio event bus used by the SDK and service extensions."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable
from dataclasses import dataclass, field
from typing import Any, Callable

LOG = logging.getLogger(__name__)

Handler = Callable[["Event"], Awaitable[None]]


@dataclass(frozen=True)
class Event:
    name: str
    payload: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(cls, name: str, **payload: Any) -> Event:
        return cls(name, payload)


class EventBus:
    def __init__(self, maxsize: int = 512, dedup_window: int = 256) -> None:
        self._queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=maxsize)
        self._handlers: dict[str, list[Handler]] = {}
        self._dedup_window = dedup_window
        self._recent: list[tuple[str, str]] = []
        self._task: asyncio.Task[None] | None = None
        self._running = False

    def subscribe(self, name: str, handler: Handler) -> Callable[[], None]:
        self._handlers.setdefault(name, []).append(handler)

        def unsubscribe() -> None:
            handlers = self._handlers.get(name, [])
            if handler in handlers:
                handlers.remove(handler)

        return unsubscribe

    def _duplicate(self, event: Event) -> bool:
        if self._dedup_window <= 0:
            return False
        key = (event.name, repr(sorted(event.payload.items())))
        if key in self._recent:
            return True
        self._recent.append(key)
        if len(self._recent) > self._dedup_window:
            del self._recent[: len(self._recent) - self._dedup_window]
        return False

    async def publish(self, event: Event) -> int:
        if self._duplicate(event):
            return 0
        await self._queue.put(event)
        return 1

    def publish_nowait(self, event: Event) -> bool:
        """Best-effort enqueue from synchronous code; drops on a full queue."""
        if self._duplicate(event):
            return False
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            LOG.warning("event queue full; dropping %s", event.name)
            return False
        return True

    async def dispatch(self, event: Event) -> int:
        delivered = 0
        for handler in list(self._handlers.get(event.name, [])) + list(self._handlers.get("*", [])):
            try:
                await handler(event)
                delivered += 1
            except Exception:  # noqa: BLE001
                LOG.exception("event handler failed for %s", event.name)
        return delivered

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run(), name="drop-alert-events")

    async def _run(self) -> None:
        while self._running:
            event = await self._queue.get()
            try:
                await self.dispatch(event)
            finally:
                self._queue.task_done()

    async def stop(self) -> None:
        self._running = False
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None

    async def flush(self) -> None:
        await self._queue.join()

    @property
    def pending(self) -> int:
        return self._queue.qsize()


class DropAlertSDK:
    """Small embedding surface for code that wants events, not the daemon."""

    def __init__(self, service: Any = None, bus: EventBus | None = None) -> None:
        self.service = service
        self.bus = bus or EventBus()

    async def emit(self, name: str, **payload: Any) -> int:
        return await self.bus.publish(Event.create(name, **payload))

    async def start(self) -> None:
        await self.bus.start()
        if self.service is not None:
            await self.service.start()

    async def stop(self) -> None:
        if self.service is not None:
            await self.service.stop()
        await self.bus.stop()
