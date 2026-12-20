from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Mapping

from fiction.core.exceptions import UnsupportedCapability
from fiction.models.applications import AccessibilityNode, ActionResult, Application, Element
from fiction.platforms.base.capabilities import CapabilitySet, DriverCapability
from fiction.platforms.base.driver import Driver


class IOSDriver(Driver):
    id = "ios"
    name = "iOS Driver"
    capabilities = CapabilitySet(frozenset())

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self._env = env
        self._which = which
        self._connected = False
        self._apps: dict[str, Application] = {}
        self._accessibility = None
        self._input = None
        self._screen = None
        self.capabilities = self._compute_capabilities()

    def _compute_capabilities(self) -> CapabilitySet:
        caps: set[DriverCapability] = {
            DriverCapability.APPLICATION_DISCOVERY,
            DriverCapability.SESSION_STATE,
        }
        if self._accessibility is not None:
            caps.add(DriverCapability.ACCESSIBILITY)
        if self._input is not None and self._has_input_tool():
            caps.add(DriverCapability.INPUT)
        if self._screen is not None and self._has_screen_tool():
            caps.add(DriverCapability.SCREEN_CAPTURE)
        return CapabilitySet(frozenset(caps))

    def _has_input_tool(self) -> bool:
        return any(self._which(cmd) for cmd in ("uiautomator2", "appium", "mobile", "touch"))

    def _has_screen_tool(self) -> bool:
        return any(self._which(cmd) for cmd in ("uiautomator2", "mobile", "snapshot", "screenshot"))

    async def connect(self) -> None:
        self._connected = True

    async def disconnect(self) -> None:
        self._connected = False

    async def health(self) -> bool:
        return self._connected

    async def discover_applications(self) -> tuple[Application, ...]:
        self._require(DriverCapability.APPLICATION_DISCOVERY)
        apps = self._discover_ios_apps()
        self._apps = {app.id: app for app in apps}
        return apps

    def _discover_ios_apps(self) -> tuple[Application, ...]:
        """Discover applications on iOS using heuristics."""
        from fiction.models.applications import Application

        apps: list[Application] = []

        # Common iOS application patterns
        common_apps = [
            ("settings", "Settings", "Settings"),
            ("safari", "Safari", "Safari"),
            ("mail", "Mail", "Mail"),
            ("calendar", "Calendar", "Calendar"),
            ("photos", "Photos", "Photos"),
            ("camera", "Camera", "Camera"),
            ("clock", "Clock", "Clock"),
            ("maps", "Maps", "Maps"),
            ("music", "Music", "Music"),
            ("notes", "Notes", "Notes"),
        ]

        for app_id, name, exe in common_apps:
            apps.append(Application(id=app_id, name=name, executable=exe))

        return tuple(apps)

    async def open_application(self, app_id: str) -> bool:
        self._require(DriverCapability.APPLICATION_DISCOVERY)
        app = self._apps.get(app_id)
        if app is None:
            await self.discover_applications()
            app = self._apps.get(app_id)
        if app is None:
            return False
        if not app.executable:
            return False
        tap = self._which("tap")
        cmd = [tap, app.executable] if tap else [app.executable]
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return False
        return True

    async def find_element(self, locator: dict) -> Element | None:
        self._require(DriverCapability.ACCESSIBILITY)
        if self._accessibility is None:
            raise UnsupportedCapability(f"{self.id} accessibility backend not initialized")
        return self._accessibility.find(locator)

    async def click(self, element: Element) -> ActionResult:
        self._require(DriverCapability.INPUT)
        if self._input is None:
            raise UnsupportedCapability(f"{self.id} input backend not initialized")
        return self._input.click(element)

    async def type_text(self, element: Element | None, text: str) -> ActionResult:
        self._require(DriverCapability.INPUT)
        if self._input is None:
            raise UnsupportedCapability(f"{self.id} input backend not initialized")
        return self._input.type_text(element, text)

    async def scroll(self, amount: int) -> ActionResult:
        self._require(DriverCapability.INPUT)
        if self._input is None:
            raise UnsupportedCapability(f"{self.id} input backend not initialized")
        return self._input.scroll(amount)

    async def inspect_accessibility_tree(self) -> AccessibilityNode | None:
        self._require(DriverCapability.ACCESSIBILITY)
        if self._accessibility is None:
            raise UnsupportedCapability(f"{self.id} accessibility backend not initialized")
        return self._accessibility.tree()

    async def get_session_state(self, app_id: str) -> str:
        self._require(DriverCapability.SESSION_STATE)
        app = self._apps.get(app_id)
        if app is None:
            await self.discover_applications()
            app = self._apps.get(app_id)
        if app is None:
            return "unknown"
        return "running" if app.running else "not-running"

    async def inspect_screen(self) -> dict:
        self._require(DriverCapability.SCREEN_CAPTURE)
        if self._screen is None:
            raise UnsupportedCapability(f"{self.id} screen backend not initialized")
        return self._screen.capture()
