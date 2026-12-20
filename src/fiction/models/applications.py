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
            id="" if data.get("id") is None else str(data["id"]),
            role="" if data.get("role") is None else str(data["role"]),
            name="" if data.get("name") is None else str(data["name"]),
            children=tuple(
                node
                for c in (data.get("children") or ())
                if (node := cls.from_dict(c)) is not None
            ),
            enabled=True if data.get("enabled") is None else bool(data["enabled"]),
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
