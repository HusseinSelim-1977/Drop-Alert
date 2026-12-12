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
    children: tuple[AccessibilityNode, ...] = ()
    enabled: bool = True
    bounds: tuple | None = None

    @classmethod
    def from_dict(cls, data: dict) -> AccessibilityNode | None:
        if not data or not isinstance(data, dict):
            return None
        return cls(
            id=str(data.get("id", "")),
            role=str(data.get("role", "")),
            name=str(data.get("name", "")),
            children=tuple(
                node for c in data.get("children", []) if (node := cls.from_dict(c)) is not None
            ),
            enabled=bool(data.get("enabled", True)),
            bounds=tuple(data["bounds"]) if data.get("bounds") else None,
        )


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
