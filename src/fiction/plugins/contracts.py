"""Plugin lifecycle contract shared by every driver plugin."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from fiction.core.registry import Registry
from fiction.platforms.base.driver import Driver
from fiction.plugins.manifest import PluginManifest


@dataclass(slots=True)
class PluginContext:
    """Services handed to a plugin during initialization."""

    drivers: Registry[Driver]
    config: dict[str, Any] = field(default_factory=dict)


class Plugin(ABC):
    """A loadable unit.

    Plugins may expose a :class:`Driver`; plugins without a driver are still
    valid (for example a notification adapter). The manager never assumes one.
    """

    manifest: PluginManifest | None = None

    @property
    def driver(self) -> Driver | None:
        """Return the driver this plugin provides, if any."""
        return None

    @property
    def in_use(self) -> bool:
        """Return True while work is active and unloading would be unsafe."""
        return False

    @abstractmethod
    async def initialize(self, context: PluginContext) -> None:
        """Prepare the plugin; raise on failure so it is isolated."""

    @abstractmethod
    async def shutdown(self) -> None:
        """Release resources. Must be safe to call after a failed init."""

    async def health(self) -> bool:
        """Report readiness; plugins without probes are considered healthy."""
        return True
