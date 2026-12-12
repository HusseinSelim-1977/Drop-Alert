"""Validated plugin manifests.

A manifest is data-only: it never imports plugin code. The plugin manager uses
it to reject incompatible or duplicate plugins before anything is executed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from fiction.core.exceptions import PluginError
from fiction.platforms.base.capabilities import DriverCapability

_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,63}$")


@dataclass(frozen=True, slots=True)
class PluginManifest:
    """Static description of a plugin and what it can do."""

    id: str
    name: str
    version: str
    platforms: tuple[str, ...] = ("linux",)
    dependencies: tuple[str, ...] = ()
    capabilities: frozenset[DriverCapability] = field(default_factory=frozenset)
    description: str = ""

    def __post_init__(self) -> None:
        if not _ID_RE.match(self.id):
            raise PluginError(f"invalid plugin id: {self.id!r}")
        if not self.name.strip():
            raise PluginError(f"plugin {self.id!r} must have a name")
        if not self.version.strip():
            raise PluginError(f"plugin {self.id!r} must have a version")
        if not self.platforms:
            raise PluginError(f"plugin {self.id!r} must declare at least one platform")
        for dependency in self.dependencies:
            if not dependency.strip():
                raise PluginError(f"plugin {self.id!r} has an empty dependency")

    def supports_platform(self, platform: str) -> bool:
        """Return True when the plugin declares support for ``platform``."""
        return "any" in self.platforms or platform in self.platforms

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PluginManifest:
        """Build a manifest from plain data, rejecting unknown fields."""
        known = {f for f in cls.__dataclass_fields__}
        unknown = set(data) - known
        if unknown:
            raise PluginError(f"unknown manifest fields: {', '.join(sorted(unknown))}")
        caps: frozenset[DriverCapability] = frozenset()
        for cap_str in data.get("capabilities", ()):
            try:
                caps = frozenset({*caps, DriverCapability(cap_str)})
            except ValueError:
                raise PluginError(f"unknown capability: {cap_str!r}") from None
        platforms = tuple(data.get("platforms", ("linux",)))
        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            version=str(data.get("version", "")),
            platforms=platforms,
            dependencies=tuple(data.get("dependencies", ())),
            capabilities=caps,
            description=str(data.get("description", "")),
        )
