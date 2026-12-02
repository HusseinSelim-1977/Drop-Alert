from __future__ import annotations

from fiction.core.exceptions import UnsupportedCapability
from fiction.models.applications import AccessibilityNode, ActionResult, Application, Element
from fiction.platforms.base.capabilities import DriverCapability
from fiction.platforms.base.driver import Driver


class AutomationAPI:
    def __init__(self, driver: Driver | None = None) -> None:
        self.driver = driver

    def set_driver(self, driver: Driver) -> None:
        self.driver = driver

    def _require_driver(self) -> Driver:
        if self.driver is None:
            raise UnsupportedCapability("No driver configured")
        return self.driver

    def _require_capability(self, cap: DriverCapability) -> Driver:
        driver = self._require_driver()
        if not driver.supports(cap):
            raise UnsupportedCapability(f"Driver does not support {cap.value}")
        return driver

    def capabilities(self) -> list[str]:
        driver = self._require_driver()
        return driver.capabilities.as_list()

    async def connect(self) -> None:
        driver = self._require_driver()
        await driver.connect()

    async def disconnect(self) -> None:
        driver = self._require_driver()
        await driver.disconnect()

    async def discover_applications(self) -> tuple[Application, ...]:
        driver = self._require_capability(DriverCapability.APPLICATION_DISCOVERY)
        return await driver.discover_applications()

    async def open_application(self, app_id: str) -> bool:
        driver = self._require_capability(DriverCapability.APPLICATION_DISCOVERY)
        return await driver.open_application(app_id)

    async def find_element(self, locator: dict) -> Element | None:
        driver = self._require_capability(DriverCapability.ACCESSIBILITY)
        return await driver.find_element(locator)

    async def click(self, element: Element) -> ActionResult:
        driver = self._require_capability(DriverCapability.INPUT)
        return await driver.click(element)

    async def type_text(self, element: Element | None, text: str) -> ActionResult:
        driver = self._require_capability(DriverCapability.INPUT)
        return await driver.type_text(element, text)

    async def scroll(self, amount: int) -> ActionResult:
        driver = self._require_capability(DriverCapability.INPUT)
        return await driver.scroll(amount)

    async def inspect_accessibility_tree(self) -> AccessibilityNode | None:
        driver = self._require_capability(DriverCapability.ACCESSIBILITY)
        return await driver.inspect_accessibility_tree()

    async def inspect_screen(self) -> dict:
        driver = self._require_capability(DriverCapability.SCREEN_CAPTURE)
        return await driver.inspect_screen()

    async def get_session_state(self, app_id: str) -> str:
        driver = self._require_capability(DriverCapability.SESSION_STATE)
        return await driver.get_session_state(app_id)
