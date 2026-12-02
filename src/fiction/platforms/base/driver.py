from __future__ import annotations

from abc import ABC, abstractmethod

from fiction.core.exceptions import UnsupportedCapability
from fiction.models.applications import AccessibilityNode, ActionResult, Application, Element
from fiction.platforms.base.capabilities import CapabilitySet, DriverCapability


class Driver(ABC):
    id: str = ""
    name: str = ""
    capabilities: CapabilitySet = CapabilitySet(frozenset())

    def supports(self, cap: DriverCapability) -> bool:
        return self.capabilities.supports(cap)

    def _require(self, cap: DriverCapability) -> None:
        if not self.supports(cap):
            raise UnsupportedCapability(f"{self.id or self.__class__.__name__} does not support {cap.value}")

    @abstractmethod
    async def connect(self) -> None:
        raise NotImplementedError

    @abstractmethod
    async def disconnect(self) -> None:
        raise NotImplementedError

    @abstractmethod
    async def health(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def discover_applications(self) -> tuple[Application, ...]:
        raise NotImplementedError

    @abstractmethod
    async def open_application(self, app_id: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def find_element(self, locator: dict) -> Element | None:
        raise NotImplementedError

    @abstractmethod
    async def click(self, element: Element) -> ActionResult:
        raise NotImplementedError

    @abstractmethod
    async def type_text(self, element: Element | None, text: str) -> ActionResult:
        raise NotImplementedError

    @abstractmethod
    async def scroll(self, amount: int) -> ActionResult:
        raise NotImplementedError

    @abstractmethod
    async def inspect_accessibility_tree(self) -> AccessibilityNode | None:
        raise NotImplementedError

    @abstractmethod
    async def get_session_state(self, app_id: str) -> str:
        raise NotImplementedError

    @abstractmethod
    async def inspect_screen(self) -> dict:
        raise NotImplementedError
