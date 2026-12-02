"""Asynchronous, bounded event bus with duplicate suppression."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import time
from collections.abc import Awaitable, Callable

from fiction.models.events import Event

logger = logging.getLogger(__name__)

EventHandler = Callable[[Event], Awaitable[None]]
Unsubscribe = Callable[[], None]


class EventBus:
    """Fan-out events to subscribers through a bounded queue.

    Handlers are invoked sequentially by a dedicated worker task, so delivery
    order is preserved. A handler failure is logged and never interrupts the
    worker or other handlers.
    """

    WILDCARD = "*"

    def __init__(
        self,
        maxsize: int = 1024,
        dedup_window: float = 0.5,
        *,
        drop_policy: str = "oldest",
        clock: Callable[[], float] | None = None,
    ) -> None:
        if maxsize <= 0:
            raise ValueError("maxsize must be greater than zero")
        if dedup_window < 0:
            raise ValueError("dedup_window must not be negative")
        if drop_policy not in ("oldest", "newest"):
            raise ValueError("drop_policy must be 'oldest' or 'newest'")
        self.maxsize = maxsize
        self.dedup_window = dedup_window
        self.drop_policy = drop_policy
        self._clock = clock or time.monotonic
        self._queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=maxsize)
        self._subscribers: dict[str, list[EventHandler]] = {}
        self._dedup: dict[tuple[str, str], float] = {}
        self._worker: asyncio.Task[None] | None = None
        self._dropped = 0

    @property
    def dropped(self) -> int:
        """Number of events discarded because the queue was full."""
        return self._dropped

    @property
    def pending(self) -> int:
        """Number of events currently waiting in the queue."""
        return self._queue.qsize()

    @property
    def running(self) -> bool:
        """Whether the dispatch worker is active."""
        return self._worker is not None and not self._worker.done()

    def subscribe(self, name: str, handler: EventHandler) -> Unsubscribe:
        """Subscribe ``handler`` to ``name``; ``*`` matches every event."""
        if not isinstance(name, str) or not name:
            raise ValueError("subscription name must be a non-empty string")
        if not callable(handler):
            raise TypeError("handler must be callable")
        handlers = self._subscribers.setdefault(name, [])
        handlers.append(handler)

        def unsubscribe() -> None:
            current = self._subscribers.get(name)
            if current is None:
                return
            with contextlib.suppress(ValueError):
                current.remove(handler)
            if not current:
                self._subscribers.pop(name, None)

        return unsubscribe

    async def publish(self, event: Event) -> int:
        """Queue ``event`` and return the number of matching handlers."""
        if not isinstance(event, Event):
            raise TypeError("event must be an Event instance")
        now = self._clock()
        self._prune_dedup(now)
        key = (event.name, repr(sorted(event.payload.items())))
        last_seen = self._dedup.get(key)
        if last_seen is not None and now - last_seen < self.dedup_window:
            return 0

        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            if self.drop_policy == "newest":
                self._dropped += 1
                logger.warning(
                    "Event queue full (%s); dropping newest event %r", self.maxsize, event.name
                )
                return 0
            try:
                dropped_event = self._queue.get_nowait()
            except asyncio.QueueEmpty:  # pragma: no cover - defensive
                dropped_event = None
            else:
                self._queue.task_done()
            self._dropped += 1
            logger.warning(
                "Event queue full (%s); dropping oldest event %r",
                self.maxsize,
                dropped_event.name if dropped_event is not None else None,
            )
            self._queue.put_nowait(event)

        self._dedup[key] = now
        return len(self._handlers_for(event.name))

    async def start(self) -> EventBus:
        """Start the dispatch worker. Safe to call repeatedly."""
        if self.running:
            return self
        self._worker = asyncio.create_task(self._run(), name="fiction-event-bus")
        return self

    async def stop(self) -> None:
        """Stop the dispatch worker and await its termination."""
        worker = self._worker
        self._worker = None
        if worker is None:
            return
        worker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await worker

    async def flush(self) -> None:
        """Wait until every queued event has been dispatched."""
        if not self.running:
            while True:
                try:
                    event = self._queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                try:
                    await self._dispatch(event)
                finally:
                    self._queue.task_done()
        await self._queue.join()

    async def _run(self) -> None:
        while True:
            event = await self._queue.get()
            try:
                await self._dispatch(event)
            finally:
                self._queue.task_done()

    async def _dispatch(self, event: Event) -> None:
        for handler in self._handlers_for(event.name):
            try:
                result = handler(event)
                if inspect.isawaitable(result):
                    await result
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Event handler %r failed for event %r", handler, event.name
                )

    def _handlers_for(self, name: str) -> list[EventHandler]:
        handlers = list(self._subscribers.get(name, ()))
        if name != self.WILDCARD:
            handlers.extend(self._subscribers.get(self.WILDCARD, ()))
        return handlers

    def _prune_dedup(self, now: float) -> None:
        if self.dedup_window <= 0:
            self._dedup.clear()
            return
        cutoff = now - self.dedup_window
        stale: list[tuple[str, str]] = [
            key for key, seen in self._dedup.items() if seen <= cutoff
        ]
        for key in stale:
            self._dedup.pop(key, None)
