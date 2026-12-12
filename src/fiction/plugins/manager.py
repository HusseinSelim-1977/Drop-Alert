"""Plugin manager: registration, capability wiring, isolation, safe unload."""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from fiction.core.exceptions import PluginError
from fiction.core.registry import Registry
from fiction.platforms.base.driver import Driver
from fiction.plugins.contracts import Plugin, PluginContext
from fiction.plugins.loader import DiscoveryResult, discover_entry_points, discover_modules
from fiction.plugins.manifest import PluginManifest

LOGGER = logging.getLogger(__name__)


class PluginState(StrEnum):
    DISCOVERED = "DISCOVERED"
    ACTIVE = "ACTIVE"
    FAILED = "FAILED"
    STOPPED = "STOPPED"


@dataclass(slots=True)
class PluginRecord:
    plugin: Plugin
    state: PluginState = PluginState.DISCOVERED
    error: str = ""


@dataclass(slots=True)
class LoadReport:
    activated: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


class PluginManager:
    """Owns plugin lifecycle without letting one plugin break the runtime."""

    def __init__(
        self,
        platform: str | None = None,
        config: dict[str, Any] | None = None,
        drivers: Registry[Driver] | None = None,
    ) -> None:
        self.platform = platform or sys.platform
        self.config = config or {}
        self.drivers: Registry[Driver] = drivers if drivers is not None else Registry()
        self._records: dict[str, PluginRecord] = {}

    def register(self, plugin: Plugin) -> PluginManifest:
        """Validate and record a plugin without running it."""
        manifest = plugin.manifest
        if manifest is None:
            raise PluginError(f"plugin {plugin.__class__.__name__!r} has no manifest")
        if manifest.id in self._records:
            raise PluginError(f"plugin already registered: {manifest.id!r}")
        if not manifest.supports_platform(self.platform):
            raise PluginError(
                f"plugin {manifest.id!r} does not support platform {self.platform!r}"
            )
        self._records[manifest.id] = PluginRecord(plugin)
        return manifest

    def _context(self) -> PluginContext:
        return PluginContext(drivers=self.drivers, config=self.config)

    async def activate(self, plugin_id: str) -> bool:
        """Initialize one plugin. Failures are recorded, never raised."""
        record = self._records[plugin_id]
        if record.state is PluginState.ACTIVE:
            return True
        try:
            await record.plugin.initialize(self._context())
            driver = record.plugin.driver
            if driver is not None:
                manifest = record.plugin.manifest
                assert manifest is not None
                declared = manifest.capabilities
                actual = driver.capabilities.items
                if actual != declared:
                    raise PluginError(
                        f"plugin {plugin_id!r} capability mismatch: "
                        f"declared {sorted(c.value for c in declared)}, "
                        f"driver {sorted(c.value for c in actual)}"
                    )
                self.drivers.register(manifest.id, driver)
        except Exception as exc:  # isolation boundary: a plugin must not crash the core
            record.state = PluginState.FAILED
            record.error = f"{type(exc).__name__}: {exc}"
            LOGGER.warning("plugin %s failed to activate: %s", plugin_id, record.error)
            await self._safe_shutdown(record.plugin)
            return False
        record.state = PluginState.ACTIVE
        record.error = ""
        LOGGER.info("plugin %s activated", plugin_id)
        return True

    async def deactivate(self, plugin_id: str, force: bool = False) -> bool:
        """Stop a plugin and unregister its driver.

        Refuses while the plugin reports work in flight unless ``force`` is set.
        """
        record = self._records[plugin_id]
        if record.state is not PluginState.ACTIVE:
            return False
        if record.plugin.in_use and not force:
            raise PluginError(f"plugin {plugin_id!r} is in use; deactivate with force=True")
        await record.plugin.shutdown()
        if plugin_id in self.drivers:
            self.drivers.unregister(plugin_id)
        record.state = PluginState.STOPPED
        return True

    async def shutdown(self) -> None:
        """Stop every active plugin in reverse activation order."""
        for plugin_id in reversed(list(self._records)):
            try:
                await self.deactivate(plugin_id)
            except Exception as exc:  # isolation boundary: keep stopping the rest
                LOGGER.warning("plugin %s failed to stop: %s", plugin_id, exc)

    async def health(self) -> dict[str, bool]:
        """Return health per active plugin; failures report unhealthy."""
        result: dict[str, bool] = {}
        for plugin_id, record in self._records.items():
            if record.state is not PluginState.ACTIVE:
                continue
            try:
                result[plugin_id] = await record.plugin.health()
            except Exception:  # isolation boundary: health probes are untrusted
                result[plugin_id] = False
        return result

    def states(self) -> dict[str, PluginState]:
        """Return a copy of plugin states."""
        return {pid: record.state for pid, record in self._records.items()}

    def errors(self) -> dict[str, str]:
        """Return recorded activation errors."""
        return {pid: r.error for pid, r in self._records.items() if r.error}

    async def load_discovered(self, result: DiscoveryResult) -> LoadReport:
        """Register and activate a discovery result, isolating bad plugins."""
        report = LoadReport(errors=list(result.errors))
        for plugin in result.plugins:
            try:
                manifest = self.register(plugin)
            except PluginError as exc:
                report.failed[plugin.manifest.id if plugin.manifest else "unknown"] = str(exc)
                continue
            plugin_id = manifest.id
            if await self.activate(plugin_id):
                report.activated.append(plugin_id)
            else:
                report.failed[plugin_id] = self._records[plugin_id].error
        return report

    async def load_modules(self, module_names: tuple[str, ...]) -> LoadReport:
        """Discover plugins from explicit module paths and activate them."""
        return await self.load_discovered(discover_modules(module_names))

    async def load_entry_points(self) -> LoadReport:
        """Discover installed ``fiction.plugins`` entry points and activate them."""
        return await self.load_discovered(discover_entry_points())

    @staticmethod
    async def _safe_shutdown(plugin: Plugin) -> None:
        try:
            await plugin.shutdown()
        except Exception as exc:  # isolation boundary: cleanup must not mask the cause
            LOGGER.warning("plugin %s shutdown error: %s", plugin.manifest.id if plugin.manifest else "unknown", exc)
