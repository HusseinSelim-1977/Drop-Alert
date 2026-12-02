from __future__ import annotations

from fiction.core.exceptions import UnsupportedCapability


class BrowserBackend:
    def connect(self, *args, **kwargs) -> None:
        raise UnsupportedCapability("Browser backend not available")

    def navigate(self, url: str) -> None:
        raise UnsupportedCapability("Browser backend not available")

    def inspect(self) -> dict:
        raise UnsupportedCapability("Browser backend not available")
