from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class DriverCapability(StrEnum):
    APPLICATION_DISCOVERY = "APPLICATION_DISCOVERY"
    WINDOW_MANAGEMENT = "WINDOW_MANAGEMENT"
    ACCESSIBILITY = "ACCESSIBILITY"
    INPUT = "INPUT"
    SCREEN_CAPTURE = "SCREEN_CAPTURE"
    BROWSER = "BROWSER"
    SESSION_STATE = "SESSION_STATE"


@dataclass(frozen=True)
class CapabilitySet:
    items: frozenset[DriverCapability]

    def supports(self, cap: DriverCapability) -> bool:
        return cap in self.items

    def as_list(self) -> list[str]:
        return [cap.value for cap in sorted(self.items, key=lambda c: c.value)]
