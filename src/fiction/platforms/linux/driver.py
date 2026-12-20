from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path

from fiction.models.applications import AccessibilityNode, ActionResult, Application, Element
from fiction.platforms.base.capabilities import CapabilitySet, DriverCapability
from fiction.platforms.base.driver import Driver
from fiction.platforms.linux.accessibility import LinuxAccessibilityBackend
from fiction.platforms.linux.applications import discover_applications, is_running
from fiction.platforms.linux.environment import (
    command_available,
    detect_environment,
)
from fiction.platforms.linux.input import LinuxInputBackend
from fiction.platforms.linux.screen import LinuxScreenBackend


class LinuxDriver(Driver):
    id = "linux"
    name = "Linux Driver"
    capabilities = CapabilitySet(frozenset())

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        which: Callable[[str], str | None] = shutil.which,
        desktop_dirs: tuple[Path, ...] | list[Path] | None = None,
        proc_root: str | Path = "/proc",
    ) -> None:
        self._env = env
        self._which = which
        self._desktop_dirs = tuple(desktop_dirs) if desktop_dirs is not None else None
        self._proc_root = proc_root
        self._connected = False
        self._apps: dict[str, Application] = {}
        self._accessibility = LinuxAccessibilityBackend(env=env, which=which)
        self._input = LinuxInputBackend(env=env, which=which)
        self._screen = LinuxScreenBackend(env=env, which=which)
        self.capabilities = self._compute_capabilities()

    def _compute_capabilities(self) -> CapabilitySet:
        caps: set[DriverCapability] = {
            DriverCapability.APPLICATION_DISCOVERY,
            DriverCapability.SESSION_STATE,
        }
        # No concrete AT-SPI inspection backend is implemented in stdlib-only mode.
        # Keep capability honest: do not advertise ACCESSIBILITY.
        if self._has_input_tool():
            caps.add(DriverCapability.INPUT)
        if self._has_screen_tool():
            caps.add(DriverCapability.SCREEN_CAPTURE)
        # WINDOW_MANAGEMENT and BROWSER not implemented honestly.
        return CapabilitySet(frozenset(caps))

    def _has_input_tool(self) -> bool:
        return any(command_available(cmd, which=self._which) for cmd in ("ydotool", "wtype", "xdotool"))

    def _has_screen_tool(self) -> bool:
        display = detect_environment(env=self._env, which=self._which)
        if display.protocol == "wayland":
            return command_available("grim", which=self._which)
        return any(command_available(cmd, which=self._which) for cmd in ("scrot", "import", "grim"))

    async def connect(self) -> None:
        self._connected = True

    async def disconnect(self) -> None:
        self._connected = False

    async def health(self) -> bool:
        return self._connected

    async def discover_applications(self) -> tuple[Application, ...]:
        self._require(DriverCapability.APPLICATION_DISCOVERY)
        apps = discover_applications(dirs=self._desktop_dirs, proc_root=self._proc_root)
        self._apps = {app.id: app for app in apps}
        return apps

    async def open_application(self, app_id: str) -> bool:
        self._require(DriverCapability.APPLICATION_DISCOVERY)
        app = self._apps.get(app_id)
        if app is None:
            # refresh once
            await self.discover_applications()
            app = self._apps.get(app_id)
        if app is None:
            return False
        cmd: list[str] | None = None
        if app.desktop_file and Path(app.desktop_file).exists():
            if command_available("gtk-launch", which=self._which):
                cmd = ["gtk-launch", Path(app.desktop_file).stem]
            elif command_available("xdg-open", which=self._which):
                cmd = ["xdg-open", app.desktop_file]
        if cmd is None and app.executable:
            exe = app.executable
            if command_available(exe, which=self._which) or Path(exe).exists():
                cmd = [exe]
            elif command_available("xdg-open", which=self._which) and app.desktop_file:
                cmd = ["xdg-open", app.desktop_file]
        if cmd is None:
            return False
        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return False
        return True

    async def find_element(self, locator: dict) -> Element | None:
        self._require(DriverCapability.ACCESSIBILITY)
        return await self._accessibility.find(locator)

    async def click(self, element: Element) -> ActionResult:
        self._require(DriverCapability.INPUT)
        return await self._input.click(element)

    async def type_text(self, element: Element | None, text: str) -> ActionResult:
        self._require(DriverCapability.INPUT)
        return await self._input.type_text(element, text)

    async def scroll(self, amount: int) -> ActionResult:
        self._require(DriverCapability.INPUT)
        return await self._input.scroll(amount)

    async def inspect_accessibility_tree(self) -> AccessibilityNode | None:
        self._require(DriverCapability.ACCESSIBILITY)
        return await self._accessibility.tree()

    async def get_session_state(self, app_id: str) -> str:
        self._require(DriverCapability.SESSION_STATE)
        app = self._apps.get(app_id)
        if app is None:
            await self.discover_applications()
            app = self._apps.get(app_id)
        if app is None:
            return "unknown"
        running = is_running(app.executable, proc_root=self._proc_root)
        return "running" if running else "not-running"

    async def inspect_screen(self) -> dict:
        self._require(DriverCapability.SCREEN_CAPTURE)
        return await self._screen.capture()
