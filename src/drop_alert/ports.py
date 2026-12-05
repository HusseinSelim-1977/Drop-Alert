"""Small interfaces that keep the control service testable."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from .models import AppSpec, DeliveryResult, Order


class Notifier(Protocol):
    async def send(self, text: str) -> bool:
        ...


class OrderSource(Protocol):
    def fetch(self, app: AppSpec, order_key: str) -> Sequence[Order]:
        ...


class Automation(Protocol):
    def run(self, order: Order) -> DeliveryResult:
        ...

    def submit_challenge(self, answer: str) -> DeliveryResult:
        ...


class ContainerManager(Protocol):
    def start(self, app: AppSpec) -> str:
        ...

    def stop(self, app: AppSpec) -> None:
        ...

    def wait_booted(self, app: AppSpec, timeout: float = 120.0) -> bool:
        ...

    def health(self, app: AppSpec) -> dict:
        ...

    def adb_serial(self, app: AppSpec) -> str:
        ...

    def reset_nonpersistent(self, app: AppSpec) -> None:
        ...
