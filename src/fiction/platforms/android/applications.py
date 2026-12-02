from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass


def discover_applications() -> tuple:
    """Discover applications on Android using heuristics."""
    from fiction.models.applications import Application

    apps: list[Application] = []

    # Common Android application patterns
    common_apps = [
        ("settings", "Settings", "Settings"),
        ("safari", "Safari", "Chrome"),
        ("mail", "Gmail", "Gmail"),
        ("calendar", "Calendar", "Calendar"),
        ("photos", "Photos", "Gallery"),
        ("camera", "Camera", "Camera"),
        ("clock", "Clock", "Clock"),
        ("maps", "Maps", "Maps"),
        ("music", "Music", "Music"),
        ("notes", "Notes", "Notes"),
    ]

    for app_id, name, exe in common_apps:
        apps.append(Application(id=app_id, name=name, executable=exe))

    return tuple(apps)
