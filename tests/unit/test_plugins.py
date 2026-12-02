"""Plugin registry: validation, capability wiring, isolation and safe unload."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from fiction.core.exceptions import PluginError, UnsupportedCapability
from fiction.models.applications import AccessibilityNode, ActionResult, Application, Element
from fiction.platforms.base.capabilities import CapabilitySet, DriverCapability
from fiction.platforms.base.driver import Driver
from fiction.plugins import (
    DiscoveryResult,
    Plugin,
    PluginContext,
    PluginManager,
    PluginManifest,
    PluginState,
)


class DummyDriver(Driver):
    def __init__(self, capabilities: frozenset[DriverCapability]) -> None:
        self.id = "dummy"
        self.name = "Dummy"
        self.capabilities = CapabilitySet(capabilities)
        self.connected = False

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    async def health(self) -> bool:
        return self.connected

    async def discover_applications(self) -> tuple[Application, ...]:
        raise UnsupportedCapability("not implemented")

    async def open_application(self, app_id: str) -> bool:
        raise UnsupportedCapability("not implemented")

    async def find_element(self, locator: dict) -> Element | None:
        raise UnsupportedCapability("not implemented")

    async def click(self, element: Element) -> ActionResult:
        raise UnsupportedCapability("not implemented")

    async def type_text(self, element: Element | None, text: str) -> ActionResult:
        raise UnsupportedCapability("not implemented")

    async def scroll(self, amount: int) -> ActionResult:
        raise UnsupportedCapability("not implemented")

    async def inspect_accessibility_tree(self) -> AccessibilityNode | None:
        raise UnsupportedCapability("not implemented")

    async def get_session_state(self, app_id: str) -> str:
        raise UnsupportedCapability("not implemented")

    async def inspect_screen(self) -> dict:
        raise UnsupportedCapability("not implemented")


class FakePlugin(Plugin):
    def __init__(self, plugin_id: str, caps: frozenset[DriverCapability] = frozenset()) -> None:
        self.manifest = PluginManifest(
            id=plugin_id,
            name=plugin_id,
            version="1.0.0",
            platforms=("linux",),
            capabilities=caps,
        )
        self._driver = DummyDriver(caps) if caps else None
        self.initialized = False
        self.shut_down = False
        self.busy = False

    @property
    def driver(self) -> Driver | None:
        return self._driver

    @property
    def in_use(self) -> bool:
        return self.busy

    async def initialize(self, context: PluginContext) -> None:
        self.initialized = True

    async def shutdown(self) -> None:
        self.shut_down = True


class BrokenPlugin(FakePlugin):
    async def initialize(self, context: PluginContext) -> None:
        raise RuntimeError("boom")


def test_manifest_rejects_invalid_ids_and_unknown_fields() -> None:
    with pytest.raises(PluginError):
        PluginManifest(id="Bad ID", name="x", version="1")
    with pytest.raises(PluginError):
        PluginManifest.from_dict({"id": "ok", "name": "x", "version": "1", "bogus": 1})


def test_register_rejects_platform_mismatch_and_duplicates() -> None:
    manager = PluginManager(platform="linux")
    manager.register(FakePlugin("one"))
    with pytest.raises(PluginError):
        manager.register(FakePlugin("one"))
    manager.platform = "windows"
    with pytest.raises(PluginError):
        manager.register(FakePlugin("three"))


def test_activation_registers_driver_and_refuses_unsafe_unload() -> None:
    manager = PluginManager(platform="linux")
    plugin = FakePlugin(
        "driver-plugin", frozenset({DriverCapability.SESSION_STATE})
    )
    manager.register(plugin)

    assert asyncio.run(manager.activate("driver-plugin")) is True
    assert manager.states()["driver-plugin"] is PluginState.ACTIVE
    assert "driver-plugin" in manager.drivers
    assert manager.drivers.get("driver-plugin").capabilities.supports(
        DriverCapability.SESSION_STATE
    )

    plugin.busy = True
    with pytest.raises(PluginError):
        asyncio.run(manager.deactivate("driver-plugin"))
    assert asyncio.run(manager.deactivate("driver-plugin", force=True)) is True
    assert "driver-plugin" not in manager.drivers
    assert plugin.shut_down is True


def test_capability_mismatch_fails_closed() -> None:
    manager = PluginManager(platform="linux")
    plugin = FakePlugin("liar", frozenset())
    plugin._driver = DummyDriver(frozenset({DriverCapability.INPUT}))
    manager.register(plugin)

    assert asyncio.run(manager.activate("liar")) is False
    assert manager.states()["liar"] is PluginState.FAILED
    assert "liar" not in manager.drivers
    assert "capability mismatch" in manager.errors()["liar"]


def test_failures_are_isolated_per_plugin() -> None:
    manager = PluginManager(platform="linux")
    result = DiscoveryResult(
        plugins=(FakePlugin("good"), BrokenPlugin("bad")),
        errors=("missing.module: ModuleNotFoundError: absent",),
    )
    report = asyncio.run(manager.load_discovered(result))

    assert report.activated == ["good"]
    assert "bad" in report.failed
    assert report.errors == ["missing.module: ModuleNotFoundError: absent"]
    assert manager.states()["good"] is PluginState.ACTIVE
    assert manager.states()["bad"] is PluginState.FAILED
    assert asyncio.run(manager.health()) == {"good": True}


def test_shutdown_stops_active_plugins() -> None:
    manager = PluginManager(platform="linux")
    plugin = FakePlugin("temp")
    manager.register(plugin)
    asyncio.run(manager.activate("temp"))
    asyncio.run(manager.shutdown())

    assert plugin.shut_down is True
    assert manager.states()["temp"] is PluginState.STOPPED
