from __future__ import annotations

import asyncio
from typing import Callable

from drop_alert.alerts import AlertService
from drop_alert.automation.base import ChallengeRequired
from drop_alert.delivery import DeliveryEngine
from drop_alert.errors import ErrorCode
from drop_alert.events import Event, EventBus
from drop_alert.models import (
    AppSpec,
    ChallengeKind,
    ChallengeRequest,
    DeliveryResult,
    DeliveryStatus,
    Order,
)
from drop_alert.store import Store

APP = AppSpec(app_id="demo", name="Demo", package="com.example.demo", automation="demo")


class Notifier:
    def __init__(self) -> None:
        self.messages: list[str] = []

    async def send(self, text: str) -> bool:
        self.messages.append(text)
        return True


class Containers:
    def __init__(self) -> None:
        self.started = 0
        self.stopped = 0
        self.boot = True

    def start(self, app: AppSpec) -> str:
        self.started += 1
        return "container"

    def stop(self, app: AppSpec) -> None:
        self.stopped += 1

    def wait_booted(self, app: AppSpec, timeout: float = 120.0) -> bool:
        return self.boot

    def health(self, app: AppSpec) -> dict:
        return {"running": True, "booted": True}

    def adb_serial(self, app: AppSpec) -> str:
        return "127.0.0.1:5555"

    def reset_nonpersistent(self, app: AppSpec) -> None:
        self.stopped += 1


class Automation:
    def __init__(self, result: DeliveryResult) -> None:
        self.result = result
        self.journal: Callable[[str], None] | None = None

    def run(self, order: Order) -> DeliveryResult:
        return self.result


class ChallengeAutomation(Automation):
    def run(self, order: Order) -> DeliveryResult:
        raise ChallengeRequired(
            ChallengeRequest(
                code=int(ErrorCode.OTP_REQUIRED),
                kind=ChallengeKind.OTP,
                prompt="verification code",
                order_id=order.order_id,
                application_id=order.application_id,
            )
        )


class FakeBus:
    def __init__(self) -> None:
        self.events: list[Event] = []

    def publish_nowait(self, event: Event) -> bool:
        self.events.append(event)
        return True


def build(tmp_path, automation):
    store = Store(str(tmp_path / "state.sqlite3"))
    store.upsert_app(APP)
    alerts = AlertService(store, Notifier())
    engine = DeliveryEngine(
        store,
        Containers(),
        alerts,
        lambda app: automation,
        {"demo": APP},
        timeout_seconds=2.0,
    )
    bus = FakeBus()
    engine.events = bus
    return store, engine, bus


def confirmed_order(order_id: str = "o-1") -> Order:
    order = Order(order_id, "demo", "buyer-7", 25, True)
    order.validate()
    return order


def event_names(bus: FakeBus) -> list[str]:
    return [event.name for event in bus.events]


def test_journal_marker_forces_recovery_to_needs_review(tmp_path):
    store = Store(str(tmp_path / "state.sqlite3"))
    order = confirmed_order()
    store.enqueue_order(order)
    assert store.claim_order(order.order_id) is True
    store.mark_journal(order.order_id, "about_to_confirm")
    assert store.journal_state(order.order_id) == "about_to_confirm"

    recovered = store.recover_interrupted()

    assert order.order_id in recovered
    assert store.orders(order_id=order.order_id)[0]["status"] == "NEEDS_REVIEW"
    assert store.claim_order(order.order_id) is False


def test_happy_path_emits_lifecycle_events_and_journal(tmp_path):
    automation = Automation(DeliveryResult.delivered())
    store, engine, bus = build(tmp_path, automation)
    order = confirmed_order()
    store.enqueue_order(order)

    result = asyncio.run(engine.deliver(order.order_id))

    assert result is not None and result.status == DeliveryStatus.DELIVERED
    names = event_names(bus)
    assert names[:3] == ["PREPARING", "READY", "DELIVERING"]
    assert "DELIVERED" in names
    assert all(event.payload == {"order_id": order.order_id, "app_id": "demo"} for event in bus.events)

    # The engine bound a durable journal callback that writes the confirmed state.
    assert automation.journal is not None
    automation.journal("about_to_confirm")
    assert store.journal_state(order.order_id) == "about_to_confirm"

    audits = [(row["action"], row["outcome"]) for row in store.audit_entries(limit=50)]
    assert ("state_change", "DELIVERED") in audits


def test_failure_emits_failed_safe(tmp_path):
    store, engine, bus = build(
        tmp_path, Automation(DeliveryResult.failed(ErrorCode.INSUFFICIENT_BALANCE, "low"))
    )
    order = confirmed_order()
    store.enqueue_order(order)

    result = asyncio.run(engine.deliver(order.order_id))

    assert result is not None and result.status == DeliveryStatus.FAILED
    assert "FAILED_SAFE" in event_names(bus)
    assert "DELIVERED" not in event_names(bus)


def test_unknown_emits_needs_review(tmp_path):
    store, engine, bus = build(tmp_path, Automation(DeliveryResult.unknown()))
    order = confirmed_order()
    store.enqueue_order(order)

    result = asyncio.run(engine.deliver(order.order_id))

    assert result is not None and result.status == DeliveryStatus.NEEDS_REVIEW
    assert "NEEDS_REVIEW" in event_names(bus)


def test_challenge_emits_challenge_required(tmp_path):
    store, engine, bus = build(tmp_path, ChallengeAutomation(DeliveryResult.delivered()))
    order = confirmed_order()
    store.enqueue_order(order)

    result = asyncio.run(engine.deliver(order.order_id))

    assert result is not None and result.status == DeliveryStatus.NEEDS_HUMAN
    assert "ChallengeRequired" in event_names(bus)
    assert "DELIVERED" not in event_names(bus)


def test_event_bus_publish_nowait_dedups_and_returns_bool():
    bus = EventBus()
    event = Event.create("DELIVERED", order_id="o-1", app_id="demo")
    assert bus.publish_nowait(event) is True
    assert bus.publish_nowait(event) is False
    assert bus.pending == 1
