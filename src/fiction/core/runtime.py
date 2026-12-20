"""Top-level runtime wiring config, event bus, tasks, and lifecycle."""

from __future__ import annotations

import asyncio
import platform
from collections.abc import Mapping
from typing import Any

from fiction.core.config import FictionConfig
from fiction.core.event_bus import EventBus
from fiction.core.lifecycle import Lifecycle
from fiction.core.registry import Registry
from fiction.core.task_manager import TaskManager
from fiction.models.events import Event


class Runtime:
    """Own the core services and their startup/shutdown ordering."""

    def __init__(self, config: FictionConfig | Mapping[str, Any] | None = None) -> None:
        if config is None:
            config = FictionConfig.load()
        elif isinstance(config, Mapping):
            config = FictionConfig.from_dict(config)
        elif not isinstance(config, FictionConfig):
            raise TypeError("config must be a FictionConfig, mapping, or None")

        self.config = config
        self.bus = EventBus(
            maxsize=int(config.get("runtime.event_queue_size", 1024)),
            dedup_window=float(config.get("runtime.event_dedup_window", 0.5)),
            drop_policy=str(config.get("runtime.event_drop_policy", "oldest")),
        )
        self.tasks = TaskManager()
        self.lifecycle = Lifecycle()
        self.registry: Registry[Any] = Registry()
        self.healthy = False
        self._started = False
        self._lock = asyncio.Lock()
        # Auto-detect platform and wire up the driver
        self._platform = platform.system().lower()
        self._driver = None

    async def start(self) -> Runtime:
        """Start all services once and announce ``runtime.started``."""
        async with self._lock:
            if self._started:
                return self
            await self.bus.start()
            await self.lifecycle.start()
            self._started = True
            self.healthy = True
            await self.bus.publish(Event.create("runtime.started"))
            return self

    def _select_driver(self) -> None:
        """Auto-select the platform-specific driver based on OS detection."""
        from fiction.platforms.android.driver import AndroidDriver
        from fiction.platforms.ios.driver import IOSDriver
        from fiction.platforms.linux.driver import LinuxDriver
        from fiction.platforms.macos.driver import MacOSDriver
        from fiction.platforms.windows.driver import WindowsDriver

        platform_map: dict[str, type] = {
            "linux": LinuxDriver,
            "windows": WindowsDriver,
            "darwin": MacOSDriver,  # macOS reports as "darwin"
            "ios": IOSDriver,
            "android": AndroidDriver,
        }

        driver_class = platform_map.get(self._platform)
        if driver_class:
            self._driver = driver_class()

    async def stop(self) -> None:
        """Stop all services cleanly and announce ``runtime.stopped``."""
        async with self._lock:
            if not self._started:
                self.healthy = False
                return
            self._started = False
            await self.lifecycle.stop()
            await self.tasks.cancel_all()
            await self.bus.publish(Event.create("runtime.stopped"))
            await self.bus.flush()
            await self.bus.stop()
            self.healthy = False

    def register_task(self, name: str, coro: Any) -> asyncio.Task[Any]:
        """Track a background task owned by this runtime."""
        return self.tasks.create(name, coro)
