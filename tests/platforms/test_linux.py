from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from fiction.api.automation import AutomationAPI
from fiction.core.exceptions import UnsupportedCapability
from fiction.models.applications import AccessibilityNode, ActionResult, Application, Element
from fiction.platforms.base.capabilities import CapabilitySet, DriverCapability
from fiction.platforms.base.driver import Driver
from fiction.platforms.linux.applications import discover_applications, is_running
from fiction.platforms.linux.driver import LinuxDriver
from fiction.platforms.linux.environment import detect_distro, detect_environment


def test_detect_environment_wayland_from_env() -> None:
    env = {
        "XDG_SESSION_TYPE": "wayland",
        "XDG_CURRENT_DESKTOP": "Hyprland",
        "WAYLAND_DISPLAY": "wayland-1",
    }
    info = detect_environment(env=env, which=lambda _: None)
    assert info.protocol == "wayland"
    assert info.desktop == "Hyprland"
    assert info.session_type == "wayland"


def test_detect_environment_x11_from_env() -> None:
    env = {
        "XDG_SESSION_TYPE": "x11",
        "XDG_CURRENT_DESKTOP": "KDE",
        "DISPLAY": ":0",
    }
    info = detect_environment(env=env, which=lambda _: None)
    assert info.protocol == "x11"
    assert info.desktop == "KDE"
    assert info.session_type == "x11"


def test_detect_environment_infers_from_display_vars() -> None:
    env = {"WAYLAND_DISPLAY": "wayland-0", "XDG_CURRENT_DESKTOP": "sway"}
    info = detect_environment(env=env, which=lambda _: None)
    assert info.protocol == "wayland"


def test_detect_distro_parses_tmp_os_release(tmp_path: Path) -> None:
    os_release = tmp_path / "os-release"
    os_release.write_text(
        'NAME="Arch Linux"\nID=arch\nPRETTY_NAME="Arch Linux"\n# comment\nINVALID\n',
        encoding="utf-8",
    )
    data = detect_distro(os_release)
    assert data["NAME"] == "Arch Linux"
    assert data["ID"] == "arch"
    assert data["PRETTY_NAME"] == "Arch Linux"
    assert "INVALID" not in data


def test_desktop_parsing_and_edge_cases(tmp_path: Path) -> None:
    apps_dir = tmp_path / "applications"
    apps_dir.mkdir()
    (apps_dir / "good.desktop").write_text(
        "[Desktop Entry]\nName=Good App\nExec=/usr/bin/good --flag %U\nType=Application\n",
        encoding="utf-8",
    )
    (apps_dir / "nodisplay.desktop").write_text(
        "[Desktop Entry]\nName=Hidden\nExec=/usr/bin/hidden\nNoDisplay=true\n",
        encoding="utf-8",
    )
    (apps_dir / "noname.desktop").write_text(
        "[Desktop Entry]\nExec=/usr/bin/noname\n",
        encoding="utf-8",
    )
    (apps_dir / "broken.desktop").write_text(
        "not a desktop entry",
        encoding="utf-8",
    )
    proc_root = tmp_path / "proc"
    (proc_root / "123").mkdir(parents=True)
    (proc_root / "123" / "comm").write_text("good\n", encoding="utf-8")
    (proc_root / "123" / "cmdline").write_bytes(b"/usr/bin/good\x00--flag\x00")

    apps = discover_applications(dirs=(apps_dir,), proc_root=proc_root)
    assert len(apps) == 1
    app = apps[0]
    assert isinstance(app, Application)
    assert app.id == "good"
    assert app.name == "Good App"
    assert app.executable == "/usr/bin/good"
    assert app.desktop_file.endswith("good.desktop")
    assert app.running is True

    # NoDisplay, missing Name, broken files are skipped
    ids = {a.id for a in apps}
    assert "nodisplay" not in ids
    assert "noname" not in ids
    assert "broken" not in ids


def test_is_running_scans_proc_cmdline(tmp_path: Path) -> None:
    proc_root = tmp_path / "proc"
    (proc_root / "42").mkdir(parents=True)
    (proc_root / "42" / "comm").write_text("python\n", encoding="utf-8")
    (proc_root / "42" / "cmdline").write_bytes(b"/usr/bin/myapp\x00--serve\x00")
    assert is_running("/usr/bin/myapp", proc_root=proc_root) is True
    assert is_running("/usr/bin/other", proc_root=proc_root) is False


def test_linux_driver_capability_honesty_without_tools(tmp_path: Path) -> None:
    env = {
        "XDG_SESSION_TYPE": "wayland",
        "XDG_CURRENT_DESKTOP": "Hyprland",
        "WAYLAND_DISPLAY": "wayland-1",
    }
    driver = LinuxDriver(env=env, which=lambda _: None, desktop_dirs=(tmp_path,), proc_root=tmp_path)
    caps = set(driver.capabilities.as_list())
    assert "INPUT" not in caps
    assert "SCREEN_CAPTURE" not in caps
    assert "APPLICATION_DISCOVERY" in caps
    assert "SESSION_STATE" in caps
    # honesty: no browser/window management advertised
    assert "BROWSER" not in caps
    assert "WINDOW_MANAGEMENT" not in caps


def test_linux_driver_unsupported_ops_raise(tmp_path: Path) -> None:
    env = {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-1"}
    driver = LinuxDriver(env=env, which=lambda _: None, desktop_dirs=(tmp_path,), proc_root=tmp_path)

    async def run() -> None:
        await driver.connect()
        with pytest.raises(UnsupportedCapability):
            await driver.click(Element(id="e1"))
        with pytest.raises(UnsupportedCapability):
            await driver.inspect_screen()
        with pytest.raises(UnsupportedCapability):
            await driver.inspect_accessibility_tree()

    asyncio.run(run())


class FakeDriver(Driver):
    id = "fake"
    name = "Fake"
    capabilities = CapabilitySet(
        frozenset(
            {
                DriverCapability.APPLICATION_DISCOVERY,
                DriverCapability.SESSION_STATE,
                DriverCapability.INPUT,
            }
        )
    )

    def __init__(self) -> None:
        self.connected = False
        self.clicked: list[Element] = []

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    async def health(self) -> bool:
        return self.connected

    async def discover_applications(self) -> tuple[Application, ...]:
        return (Application(id="app1", name="App One", executable="app1"),)

    async def open_application(self, app_id: str) -> bool:
        return app_id == "app1"

    async def find_element(self, locator: dict) -> Element | None:
        return None

    async def click(self, element: Element) -> ActionResult:
        self.clicked.append(element)
        return ActionResult(ok=True, action="click", detail=element.id)

    async def type_text(self, element: Element | None, text: str) -> ActionResult:
        return ActionResult(ok=True, action="type_text", detail=text)

    async def scroll(self, amount: int) -> ActionResult:
        return ActionResult(ok=True, action="scroll", detail=str(amount))

    async def inspect_accessibility_tree(self) -> AccessibilityNode | None:
        return None

    async def get_session_state(self, app_id: str) -> str:
        return "running" if app_id == "app1" else "unknown"

    async def inspect_screen(self) -> dict:
        return {}


def test_api_raises_without_driver() -> None:
    api = AutomationAPI()
    with pytest.raises(UnsupportedCapability):
        api.capabilities()

    async def run() -> None:
        with pytest.raises(UnsupportedCapability):
            await api.connect()
        with pytest.raises(UnsupportedCapability):
            await api.discover_applications()

    asyncio.run(run())


def test_api_delegates_to_driver() -> None:
    driver = FakeDriver()
    api = AutomationAPI(driver)

    async def run() -> None:
        await api.connect()
        assert driver.connected is True
        caps = api.capabilities()
        assert "INPUT" in caps
        apps = await api.discover_applications()
        assert apps[0].id == "app1"
        assert await api.open_application("app1") is True
        res = await api.click(Element(id="btn1"))
        assert res.ok is True
        assert driver.clicked[0].id == "btn1"
        assert await api.get_session_state("app1") == "running"
        with pytest.raises(UnsupportedCapability):
            await api.inspect_screen()  # not in fake capabilities
        await api.disconnect()
        assert driver.connected is False

    asyncio.run(run())
