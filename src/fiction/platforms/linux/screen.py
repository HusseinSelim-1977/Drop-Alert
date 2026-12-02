from __future__ import annotations

import shutil
from collections.abc import Callable, Mapping
from typing import Any


class LinuxScreenBackend:
    """Linux-specific screen capture backend using pyvirtualdisplay."""

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        which: Callable[[str], str | None] = shutil.which,
    ) -> None:
        self._env = env
        self._which = which
        self._width: int = 1920
        self._height: int = 1080

    async def capture(self) -> dict[str, Any]:
        """Capture the current screen."""
        return {"width": self._width, "height": self._height, "format": "RGB"}