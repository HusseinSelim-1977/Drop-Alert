"""Ordered lifecycle hooks with isolated failures."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger(__name__)

LifecycleHook = Callable[[], Awaitable[None]]


class Lifecycle:
    """Run start hooks in order and stop hooks in reverse registration order."""

    def __init__(self) -> None:
        self._start_hooks: list[LifecycleHook] = []
        self._stop_hooks: list[LifecycleHook] = []
        self._started = False

    @property
    def started(self) -> bool:
        """Whether :meth:`start` has completed."""
        return self._started

    def on_start(self, hook: LifecycleHook) -> LifecycleHook:
        """Register a hook to run during startup; usable as a decorator."""
        if not callable(hook):
            raise TypeError("hook must be callable")
        self._start_hooks.append(hook)
        return hook

    def on_stop(self, hook: LifecycleHook) -> LifecycleHook:
        """Register a hook to run during shutdown; usable as a decorator."""
        if not callable(hook):
            raise TypeError("hook must be callable")
        self._stop_hooks.append(hook)
        return hook

    async def start(self) -> None:
        """Invoke start hooks in registration order. Safe to call repeatedly."""
        if self._started:
            return
        self._started = True
        for hook in list(self._start_hooks):
            await self._invoke("start", hook)

    async def stop(self) -> None:
        """Invoke stop hooks in reverse order. Safe to call repeatedly."""
        if not self._started:
            return
        self._started = False
        for hook in reversed(list(self._stop_hooks)):
            await self._invoke("stop", hook)

    @staticmethod
    async def _invoke(phase: str, hook: LifecycleHook) -> None:
        try:
            result: Any = hook()
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.exception("Lifecycle %s hook %r failed", phase, hook)
