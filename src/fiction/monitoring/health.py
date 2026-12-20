"""Small dependency-free health aggregation used by runtime supervisors."""

from __future__ import annotations


class HealthMonitor:
    """Track the health of named components.

    Components are expected to call :meth:`set` as their health changes.  A
    component that has never been reported is simply absent from snapshots.
    """

    def __init__(self, components: dict[str, bool] | None = None) -> None:
        self._components: dict[str, bool] = {}
        for name, healthy in (components or {}).items():
            self.set(name, healthy)

    def set(self, name: str, healthy: bool) -> None:  # noqa: A003 - public API
        """Record the current health of ``name``."""

        if not isinstance(name, str) or not name:
            raise ValueError("component name must be a non-empty string")
        self._components[name] = bool(healthy)

    def snapshot(self) -> dict[str, bool]:
        """Return an independent copy of the current health map."""

        return dict(self._components)

    def unhealthy(self) -> list[str]:
        """Return the names of components currently reporting poor health."""

        return sorted(name for name, healthy in self._components.items() if not healthy)

    @property
    def healthy(self) -> bool:
        """``True`` only when every tracked component is healthy."""

        return all(self._components.values())


__all__ = ["HealthMonitor"]
