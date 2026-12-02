from __future__ import annotations

from abc import ABC, abstractmethod

from fiction.models.applications import ActionResult, Element


class InputBackend(ABC):
    @abstractmethod
    def click(self, element: Element) -> ActionResult:
        raise NotImplementedError

    @abstractmethod
    def type_text(self, element: Element | None, text: str) -> ActionResult:
        raise NotImplementedError

    @abstractmethod
    def scroll(self, amount: int) -> ActionResult:
        raise NotImplementedError
