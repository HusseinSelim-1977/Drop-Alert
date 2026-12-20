from __future__ import annotations

import os
import shlex
from pathlib import Path

from fiction.models.applications import Application

DEFAULT_DESKTOP_DIRS = (
    Path.home() / ".local/share/applications",
    Path("/usr/share/applications"),
)


def _parse_desktop_file(path: Path) -> dict[str, str] | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    in_entry = False
    data: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            if in_entry:
                break
            in_entry = section == "Desktop Entry"
            continue
        if not in_entry or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if "[" in key:
            base_key = key.split("[", 1)[0]
            data.setdefault(base_key, value.strip())
            continue
        data[key] = value.strip()
    if not data:
        return None
    return data


def _exec_to_executable(exec_value: str) -> str:
    if not exec_value:
        return ""
    try:
        parts = shlex.split(exec_value)
    except ValueError:
        parts = exec_value.split()
    for part in parts:
        if part.startswith("%"):
            continue
        return part
    return ""


def is_running(executable: str, proc_root: str | os.PathLike[str] = "/proc") -> bool:
    if not executable:
        return False
    target = Path(executable).name
    if not target:
        return False
    proc = Path(proc_root)
    try:
        entries = list(proc.iterdir())
    except OSError:
        return False
    for entry in entries:
        if not entry.name.isdigit():
            continue
        for name_file in ("comm", "cmdline"):
            p = entry / name_file
            try:
                raw = p.read_bytes()
            except OSError:
                continue
            if not raw:
                continue
            if name_file == "comm":
                text = raw.decode("utf-8", errors="replace").strip()
                if Path(text).name == target:
                    return True
            else:
                parts = [part for part in raw.split(b"\x00") if part]
                for part in parts:
                    text = part.decode("utf-8", errors="replace").strip()
                    if not text:
                        continue
                    if Path(text).name == target:
                        return True
    return False


def discover_applications(
    dirs: tuple[Path, ...] | list[Path] | None = None,
    proc_root: str | os.PathLike[str] = "/proc",
    limit: int = 500,
) -> tuple[Application, ...]:
    if limit <= 0:
        return ()
    search_dirs = tuple(dirs) if dirs is not None else DEFAULT_DESKTOP_DIRS
    apps: list[Application] = []
    seen: set[str] = set()
    for directory in search_dirs:
        try:
            if not directory.exists() or not directory.is_dir():
                continue
            paths = sorted(directory.glob("*.desktop"))
        except OSError:
            continue
        for path in paths:
            data = _parse_desktop_file(path)
            if not data:
                continue
            if data.get("NoDisplay", "").lower() == "true":
                continue
            name = data.get("Name", "").strip()
            if not name:
                continue
            exec_value = data.get("Exec", "").strip()
            executable = _exec_to_executable(exec_value)
            app_id = path.stem
            if app_id in seen:
                continue
            seen.add(app_id)
            apps.append(
                Application(
                    id=app_id,
                    name=name,
                    executable=executable,
                    desktop_file=str(path),
                    running=is_running(executable, proc_root=proc_root),
                )
            )
            if len(apps) >= limit:
                return tuple(apps)
    return tuple(apps)
