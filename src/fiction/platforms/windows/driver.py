from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Mapping

from fiction.models.applications import AccessibilityNode, ActionResult, Application, Element
from fiction.platforms.base.capabilities import CapabilitySet, DriverCapability
from fiction.platforms.base.driver import Driver


class WindowsDriver(Driver):
    id = "windows"
    name = "Windows Driver"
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
        self._accessibility = None  # Auto-initialized based on available tools
        self._input = None
        self._screen = None
        self.capabilities = self._compute_capabilities()

    def _compute_capabilities(self) -> CapabilitySet:
        caps: set[DriverCapability] = {
            DriverCapability.APPLICATION_DISCOVERY,
            DriverCapability.SESSION_STATE,
        }
        if self._has_input_tool():
            caps.add(DriverCapability.INPUT)
        if self._has_screen_tool():
            caps.add(DriverCapability.SCREEN_CAPTURE)
        return CapabilitySet(frozenset(caps))

    def _has_input_tool(self) -> bool:
        return any(
            self._which(cmd)
            for cmd in ("autohotkey", "pyautogui", "pynput", "win32gui")
        )

    def _has_screen_tool(self) -> bool:
        return any(
            self._which(cmd)
            for cmd in ("powershell", "wmic", "pywin32", "win32ui")
        )

    async def connect(self) -> None:
        self._connected = True

    async def disconnect(self) -> None:
        self._connected = False

    async def health(self) -> bool:
        return self._connected

    async def discover_applications(self) -> tuple[Application, ...]:
        self._require(DriverCapability.APPLICATION_DISCOVERY)
        # Windows-specific discovery via WindowsDriver
        apps = self._discover_windows_apps()
        self._apps = {app.id: app for app in apps}
        return apps

    def _discover_windows_apps(self) -> tuple[Application, ...]:
        """Discover applications using Windows-specific heuristics."""
        from fiction.platforms.windows.applications import discover_applications as win_discover
        return win_discover()

    async def open_application(self, app_id: str) -> bool:
        self._require(DriverCapability.APPLICATION_DISCOVERY)
        app = self._apps.get(app_id)
        if app is None:
            await self.discover_applications()
            app = self._apps.get(app_id)
        if app is None:
            return False
        # Launch via taskbar or direct executable
        if app.executable:
            cmd = [self._which("start"), app.executable] if self._which("start") else [app.executable]
            try:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # type: ignore
            except OSError:
                return False
        return True

    async def find_element(self, locator: dict) -> Element | None:
        self._require(DriverCapability.ACCESSIBILITY)
        return self._accessibility.find(locator)  # type: ignore

    async def click(self, element: Element) -> ActionResult:
        self._require(DriverCapability.INPUT)
        return self._input.click(element)  # type: ignore

    async def type_text(self, element: Element | None, text: str) -> ActionResult:
        self._require(DriverCapability.INPUT)
        return self._input.type_text(element, text)  # type: ignore

    async def scroll(self, amount: int) -> ActionResult:
        self._require(DriverCapability.INPUT)
        return self._input.scroll(amount)  # type: ignore

    async def inspect_accessibility_tree(self) -> AccessibilityNode | None:
        self._require(DriverCapability.ACCESSIBILITY)
        return self._accessibility.tree()  # type: ignore

    async def get_session_state(self, app_id: str) -> str:
        self._require(DriverCapability.SESSION_STATE)
        app = self._apps.get(app_id)
        if app is None:
            await self.discover_applications()
            app = self._apps.get(app_id)
        if app is None:
            return "unknown"
        return "running" if app.is_visible else "minimized"  # type: ignore[attr-defined]

    async def inspect_screen(self) -> dict:
        self._require(DriverCapability.SCREEN_CAPTURE)
        return self._screen.capture()  # type: ignore
