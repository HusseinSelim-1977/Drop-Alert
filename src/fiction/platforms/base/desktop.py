from __future__ import annotations

from abc import ABC, abstractmethod


class DesktopBackend(ABC):
    @abstractmethod
    def list_windows(self) -> list[dict]:
        raise NotImplementedError

    @abstractmethod
    def activate_window(self, window_id: str) -> bool:
        raise NotImplementedError
