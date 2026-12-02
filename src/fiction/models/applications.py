from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Application:
    id: str
    name: str
    executable: str = ""
    desktop_file: str = ""
    running: bool = False


@dataclass(frozen=True)
class AccessibilityNode:
    id: str
    role: str
    name: str
    children: tuple = ()
    enabled: bool = True
    bounds: tuple | None = None


@dataclass(frozen=True)
class Element:
    id: str
    role: str = ""
    name: str = ""
    bounds: tuple | None = None


@dataclass(frozen=True)
class ActionResult:
    ok: bool
    action: str
    detail: str = ""


@dataclass(frozen=True)
class DisplayInfo:
    protocol: str
    desktop: str
    session_type: str
