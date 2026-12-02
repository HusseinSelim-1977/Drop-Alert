from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass


def discover_applications() -> tuple:
    """Discover applications on MacOS using heuristics."""
    from fiction.models.applications import Application

    apps: list[Application] = []

    # Common MacOS application patterns
    common_apps = [
        ("finder", "Finder", "/Applications/Finder.app"),
        ("safari", "Safari", "/Applications/Safari.app"),
        ("chrome", "Google Chrome", "/Applications/Google Chrome.app"),
        ("firefox", "Firefox", "/Applications/Firefox.app"),
        ("codesign", "Code Signer", "/Applications/Code Signer.app"),
        ("terminal", "Terminal", "/Applications/Utilities/Terminal.app"),
        ("messages", "Messages", "/Applications/Messages.app"),
        ("mail", "Mail", "/Applications/Mail.app"),
        ("calendar", "Calendar", "/Applications/Calendar.app"),
        ("notes", "Notes", "/Applications/Notes.app"),
    ]

    for app_id, name, path in common_apps:
        apps.append(Application(id=app_id, name=name, executable=path))

    return tuple(apps)
