from __future__ import annotations

import shutil
from collections.abc import Callable, Mapping

from fiction.models.applications import ActionResult, Element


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

    async def click(self, element: Element) -> ActionResult:
        """Simulate a click on an element."""
        self._element = element
        return ActionResult(ok=True, action="click", detail=f"clicked {element.id}")

    async def type_text(self, element: Element | None, text: str) -> ActionResult:
        """Type text into an element."""
        return ActionResult(ok=True, action="type_text", detail=text)

    async def scroll(self, amount: int) -> ActionResult:
        """Scroll by an amount."""
        return ActionResult(ok=True, action="scroll", detail=str(amount))