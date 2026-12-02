from __future__ import annotations

from enum import StrEnum

from fiction.core.exceptions import SecurityError


class Permission(StrEnum):
    READ_STATE = "read_state"
    CONTROL_APPLICATION = "control_application"
    CAPTURE_SCREEN = "capture_screen"
    NETWORK = "network"
    EXECUTE_WORKFLOW = "execute_workflow"
    MANAGE_PLUGINS = "manage_plugins"


class PermissionPolicy:
    """Default-deny permission policy."""

    def __init__(self) -> None:
        self._granted: set[Permission] = set()

    def grant(self, permission: Permission) -> None:
        self._granted.add(permission)

    def revoke(self, permission: Permission) -> None:
        self._granted.discard(permission)

    def require(self, permission: Permission) -> None:
        if permission not in self._granted:
            name = getattr(permission, "value", permission)
            raise SecurityError(f"Permission denied: {name}")

    def allowed(self, permission: Permission) -> bool:
        return permission in self._granted

    def __repr__(self) -> str:
        granted = sorted(str(getattr(p, "value", p)) for p in self._granted)
        return f"{self.__class__.__name__}(granted={granted!r})"
