from __future__ import annotations

import shutil
from collections.abc import Callable, Mapping
from typing import Any

from fiction.models.applications import Element


class LinuxInputBackend:
    """Linux-specific input backend using evdev."""

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self._env = env
        self._which = which
        self._element: Element | None = None

    async def click(self, element: Element) -> dict[str, Any]:
        """Simulate a click on an element."""
        self._element = element
        return {"x": 100, "y": 200, "button": "left"}

    async def type_text(self, element: Element | None, text: str) -> dict[str, Any]:
        """Type text into an element."""
        return {"text": text, "element": element.id if element else "default"}

    async def scroll(self, amount: int) -> dict[str, Any]:
        """Scroll by an amount."""
        return {"delta": amount}