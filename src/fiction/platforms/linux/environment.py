from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Mapping
from pathlib import Path

from fiction.models.applications import DisplayInfo


def _env_map(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if env is None else env


def command_available(cmd: str, which: Callable[[str], str | None] = shutil.which) -> bool:
    return bool(which(cmd))


def detect_environment(
    env: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> DisplayInfo:
    e = _env_map(env)
    session_type = e.get("XDG_SESSION_TYPE", "").strip().lower()
    desktop = e.get("XDG_CURRENT_DESKTOP", "").strip()
    wayland_display = e.get("WAYLAND_DISPLAY", "").strip()
    x11_display = e.get("DISPLAY", "").strip()

    if session_type == "wayland" or (not session_type and wayland_display):
        protocol = "wayland"
    elif session_type == "x11" or (not session_type and x11_display):
        protocol = "x11"
    else:
        protocol = session_type or "unknown"

    if not session_type:
        session_type = protocol

    return DisplayInfo(protocol=protocol, desktop=desktop, session_type=session_type)


def detect_distro(os_release_path: str | os.PathLike[str] = "/etc/os-release") -> dict[str, str]:
    path = Path(os_release_path)
    data: dict[str, str] = {}
    if not path.exists():
        return data
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return data
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            data[key] = value
    return data


def detect_accessibility(
    env: Mapping[str, str] | None = None,
    run_user_base: str | os.PathLike[str] = "/run/user",
    uid: int | None = None,
) -> dict[str, object]:
    e = _env_map(env)
    bus_address = e.get("AT_SPI_BUS_ADDRESS", "").strip()
    resolved_uid = getattr(os, "getuid", lambda: 0)() if uid is None else uid
    socket_path = Path(run_user_base) / str(resolved_uid) / "at-spi" / "bus_0"
    socket_present = socket_path.exists()
    available = bool(bus_address) or socket_present
    return {
        "available": available,
        "bus_address": bus_address,
        "socket_path": str(socket_path),
        "socket_present": socket_present,
    }
