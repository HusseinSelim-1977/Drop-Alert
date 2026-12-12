from __future__ import annotations

import shutil
from collections.abc import Callable, Mapping

from fiction.models.applications import AccessibilityNode, Element


class LinuxAccessibilityBackend:
    """Linux-specific accessibility backend using evdev/wayland."""

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self._env = env
        self._which = which
        self._tree: dict[str, AccessibilityNode] = {}

    async def find(self, locator: dict) -> Element | None:
        """Find an element by locator."""
        # Simplified implementation: map AccessibilityNode → Element
        node = self._tree.get("title")
        if node is None:
            return None
        return Element(id=node.id, role=node.role, name=node.name, bounds=node.bounds)

    async def tree(self) -> AccessibilityNode | None:
        """Return the accessibility tree."""
        return AccessibilityNode.from_dict(self._tree)

    async def build_tree(self) -> None:
        """Build the accessibility tree from platform sources."""
        self._tree = {}