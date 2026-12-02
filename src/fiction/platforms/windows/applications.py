from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass


def discover_applications() -> tuple:
    """Discover applications on Windows using heuristics."""
    from fiction.models.applications import Application

    apps: list[Application] = []

    # Common Windows application patterns
    common_apps = [
        ("notepad", "Notepad", "notepad.exe"),
        ("winword", "Microsoft Word", "winword.exe"),
        ("excel", "Microsoft Excel", "excel.exe"),
        ("outlook", "Microsoft Outlook", "outlook.exe"),
        ("chrome", "Google Chrome", "chrome.exe"),
        ("firefox", "Firefox", "firefox.exe"),
        ("edge", "Microsoft Edge", "msedge.exe"),
        ("spotify", "Spotify", "spotify.exe"),
        ("slack", "Slack", "slack.exe"),
        ("zoom", "Zoom", "zoom.exe"),
    ]

    for app_id, name, exe in common_apps:
        apps.append(Application(id=app_id, name=name, executable=exe))

    return tuple(apps)
