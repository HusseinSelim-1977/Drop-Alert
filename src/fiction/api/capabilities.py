from __future__ import annotations

from fiction.platforms.base.capabilities import DriverCapability
from fiction.platforms.base.driver import Driver


def list_capabilities(driver: Driver) -> list[str]:
    return driver.capabilities.as_list()


def has_capability(driver: Driver, capability: DriverCapability | str) -> bool:
    cap = DriverCapability(capability) if isinstance(capability, str) else capability
    return driver.supports(cap)
