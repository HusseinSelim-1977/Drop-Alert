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
        self._activation_order: list[str] = []

    def register(self, plugin: Plugin) -> PluginManifest:
        """Validate and record a plugin without running it."""
        if not isinstance(plugin, Plugin):
            raise PluginError(f"object {plugin!r} is not a Plugin")
        manifest = plugin.manifest
        if manifest is None:
            raise PluginError(f"plugin {plugin.__class__.__name__!r} has no manifest")
        if not isinstance(manifest, PluginManifest):
            raise PluginError(f"plugin {plugin.__class__.__name__!r} has invalid manifest")
        if manifest.id in self._records:
            raise PluginError(f"plugin already registered: {manifest.id!r}")
        if not manifest.supports_platform(self.platform):
            raise PluginError(
                f"plugin {manifest.id!r} does not support platform {self.platform!r}"
            )
        self._records[manifest.id] = PluginRecord(plugin)
        return manifest

    def _context(self) -> PluginContext:
        return PluginContext(drivers=self.drivers, config=dict(self.config))

    async def activate(self, plugin_id: str) -> bool:
        """Initialize one plugin. Failures are recorded, never raised."""
        record = self._records[plugin_id]
        if record.state is PluginState.ACTIVE:
            return True
        try:
            manifest = record.plugin.manifest
            if manifest is None:
                raise PluginError(f"plugin {plugin_id!r} has no manifest")
            for dep in manifest.dependencies:
                dep_record = self._records.get(dep)
                if dep_record is None or dep_record.state is not PluginState.ACTIVE:
                    raise PluginError(
                        f"plugin {plugin_id!r} requires active dependency {dep!r}"
                    )
            await record.plugin.initialize(self._context())
            driver = record.plugin.driver
            if driver is not None:
                if not isinstance(driver, Driver):
                    raise PluginError(
                        f"plugin {plugin_id!r} exposed invalid driver: {driver!r}"
                    )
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
        if plugin_id not in self._activation_order:
            self._activation_order.append(plugin_id)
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
        try:
            await record.plugin.shutdown()
        finally:
            if plugin_id in self.drivers:
                self.drivers.unregister(plugin_id)
            record.state = PluginState.STOPPED
            if plugin_id in self._activation_order:
                self._activation_order.remove(plugin_id)
        return True

    async def shutdown(self, force: bool = False) -> None:
        """Stop every active plugin in reverse activation order."""
        order = list(reversed(self._activation_order))
        seen = set(order)
        for plugin_id in reversed(list(self._records)):
            if plugin_id not in seen:
                order.append(plugin_id)
        for plugin_id in order:
            try:
                await self.deactivate(plugin_id, force=force)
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
        registered: list[PluginManifest] = []
        for plugin in result.plugins:
            try:
                manifest = self.register(plugin)
            except PluginError as exc:
                raw_manifest = getattr(plugin, "manifest", None)
                plugin_id = raw_manifest.id if isinstance(raw_manifest, PluginManifest) else "unknown"
                report.failed[plugin_id] = str(exc)
                continue
            registered.append(manifest)

        # Activate in dependency order while preserving discovery order for peers.
        pending = list(registered)
        ordered: list[str] = []
        satisfied = {
            pid for pid, rec in self._records.items() if rec.state is PluginState.ACTIVE
        }
        while pending:
            progressed = False
            remaining: list[PluginManifest] = []
            for manifest in pending:
                if all(dep in satisfied for dep in manifest.dependencies):
                    ordered.append(manifest.id)
                    satisfied.add(manifest.id)
                    progressed = True
                else:
                    remaining.append(manifest)
            if not progressed:
                ordered.extend(m.id for m in remaining)
                break
            pending = remaining

        for plugin_id in ordered:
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
