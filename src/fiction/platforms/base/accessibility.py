from __future__ import annotations

from abc import ABC, abstractmethod

from fiction.models.applications import AccessibilityNode, Element


class AccessibilityBackend(ABC):
    @abstractmethod
    def available(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def tree(self) -> AccessibilityNode | None:
        raise NotImplementedError

    @abstractmethod
    def find(self, locator: dict) -> Element | None:
        raise NotImplementedError
