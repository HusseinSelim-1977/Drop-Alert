"""Ownership and orderly cancellation of background asyncio tasks."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)


class TaskManager:
    """Create named tasks and cancel them without leaking warnings."""

    def __init__(self) -> None:
        self._tasks: dict[str, asyncio.Task[Any]] = {}

    @property
    def tasks(self) -> dict[str, asyncio.Task[Any]]:
        """A snapshot of the currently tracked tasks."""
        return dict(self._tasks)

    def create(self, name: str, coro: Any) -> asyncio.Task[Any]:
        """Schedule ``coro`` under ``name``, replacing an active task of the same name."""
        if not isinstance(name, str) or not name:
            if asyncio.iscoroutine(coro):
                coro.close()
            raise ValueError("task name must be a non-empty string")
        if not asyncio.iscoroutine(coro):
            raise TypeError("coro must be a coroutine object")
        existing = self._tasks.get(name)
        if existing is not None and not existing.done():
            existing.cancel()
        task = asyncio.create_task(coro, name=f"fiction:{name}")
        self._tasks[name] = task
        task.add_done_callback(lambda finished: self._on_done(name, finished))
        return task

    async def cancel(self, name: str) -> bool:
        """Cancel and await one task. Return whether it was tracked."""
        task = self._tasks.pop(name, None)
        if task is None:
            return False
        await self._cancel_task(task)
        return True

    async def cancel_all(self) -> None:
        """Cancel and await every tracked task."""
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            await self._cancel_task(task)

    def _on_done(self, name: str, task: asyncio.Task[Any]) -> None:
        if self._tasks.get(name) is task:
            self._tasks.pop(name, None)
        if task.cancelled():
            return
        exception = task.exception()
        if exception is not None:
            logger.error("Task %r failed: %r", name, exception)

    @staticmethod
    async def _cancel_task(task: asyncio.Task[Any]) -> None:
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Task %r raised during cancellation", task.get_name())
