"""Validated plugin manifests.

A manifest is data-only: it never imports plugin code. The plugin manager uses
it to reject incompatible or duplicate plugins before anything is executed.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from fiction.core.exceptions import PluginError
from fiction.platforms.base.capabilities import DriverCapability

_ID_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,63}\Z")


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
        if not isinstance(self.id, str) or not _ID_RE.match(self.id):
            raise PluginError(f"invalid plugin id: {self.id!r}")
        if not isinstance(self.name, str) or not self.name.strip():
            raise PluginError(f"plugin {self.id!r} must have a name")
        if not isinstance(self.version, str) or not self.version.strip():
            raise PluginError(f"plugin {self.id!r} must have a version")
        if not isinstance(self.description, str):
            raise PluginError(f"plugin {self.id!r} description must be a string")
        if not self.platforms:
            raise PluginError(f"plugin {self.id!r} must declare at least one platform")
        for platform in self.platforms:
            if not isinstance(platform, str) or not platform.strip():
                raise PluginError(f"plugin {self.id!r} has an empty platform")
        for dependency in self.dependencies:
            if not isinstance(dependency, str) or not dependency.strip():
                raise PluginError(f"plugin {self.id!r} has an empty dependency")

    def supports_platform(self, platform: str) -> bool:
        """Return True when the plugin declares support for ``platform``."""
        return "any" in self.platforms or platform in self.platforms

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PluginManifest:
        """Build a manifest from plain data, rejecting unknown fields."""
        if not isinstance(data, Mapping):
            raise PluginError("manifest data must be a mapping")
        known = {f for f in cls.__dataclass_fields__}
        unknown = set(data) - known
        if unknown:
            raise PluginError(f"unknown manifest fields: {', '.join(sorted(unknown))}")

        raw_caps = data.get("capabilities", ())
        if isinstance(raw_caps, (str, bytes)) or not isinstance(raw_caps, Iterable):
            raise PluginError("manifest 'capabilities' must be an iterable of capability names")
        caps: frozenset[DriverCapability] = frozenset()
        for cap_str in raw_caps:
            try:
                caps = frozenset({*caps, DriverCapability(cap_str)})
            except ValueError:
                raise PluginError(f"unknown capability: {cap_str!r}") from None

        raw_platforms = data.get("platforms", ("linux",))
        if isinstance(raw_platforms, (str, bytes)) or not isinstance(raw_platforms, Iterable):
            raise PluginError("manifest 'platforms' must be an iterable of platform names")

        raw_deps = data.get("dependencies", ())
        if isinstance(raw_deps, (str, bytes)) or not isinstance(raw_deps, Iterable):
            raise PluginError("manifest 'dependencies' must be an iterable of plugin ids")

        return cls(
            id=data.get("id", ""),
            name=data.get("name", ""),
            version=data.get("version", ""),
            platforms=tuple(raw_platforms),
            dependencies=tuple(raw_deps),
            capabilities=caps,
            description=data.get("description", ""),
        )
