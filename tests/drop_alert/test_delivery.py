from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from drop_alert.alerts import AlertService
from drop_alert.automation.base import ChallengeRequired
from drop_alert.delivery import DeliveryEngine
from drop_alert.errors import ErrorCode, message
from drop_alert.models import (
    AppSpec,
    ChallengeKind,
    ChallengeRequest,
    DeliveryResult,
    DeliveryStatus,
    Order,
)
from drop_alert.store import Store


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
    def __init__(self, result: DeliveryResult, delay: float = 0.0) -> None:
        self.result = result
        self.delay = delay
        self.cancelled = False

    def run(self, order: Order) -> DeliveryResult:
        import time

        if self.delay:
            time.sleep(self.delay)
        return self.result

    def submit_challenge(self, answer: str) -> DeliveryResult:
        return self.result

    def cancel(self) -> None:
        self.cancelled = True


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


class CaptchaAutomation(Automation):
    def run(self, order: Order) -> DeliveryResult:
        raise ChallengeRequired(
            ChallengeRequest(
                code=int(ErrorCode.CAPTCHA_REQUIRED),
                kind=ChallengeKind.CAPTCHA,
                prompt="captcha",
                order_id=order.order_id,
                application_id=order.application_id,
            )
        )


APP = AppSpec(
    app_id="demo",
    name="Demo",
    package="com.example.demo",
    automation="demo",
)


def make_engine(tmp_path, automation, timeout=1.0):
    store = Store(str(tmp_path / "state.sqlite3"))
    store.upsert_app(APP)
    notifier = Notifier()
    alerts = AlertService(store, notifier)
    containers = Containers()
    engine = DeliveryEngine(
        store,
        containers,
        alerts,
        lambda app: automation,
        {"demo": APP},
        timeout_seconds=timeout,
    )
    return store, engine, containers, notifier


def confirmed_order(order_id="o-1") -> Order:
    order = Order(order_id, "demo", "buyer-7", 25, True)
    order.validate()
    return order


def test_success_is_idempotent_and_never_sends_twice(tmp_path):
    store, engine, containers, notifier = make_engine(tmp_path, Automation(DeliveryResult.delivered()))
    order = confirmed_order()
    assert store.enqueue_order(order) == "new"
    result = asyncio.run(engine.deliver(order.order_id))
    assert result is not None and result.status == DeliveryStatus.DELIVERED
    again = asyncio.run(engine.deliver(order.order_id))
    assert again is not None and again.status == DeliveryStatus.DELIVERED
    assert containers.started == 1
    assert store.orders(order_id=order.order_id)[0]["status"] == "DELIVERED"
    assert any("Token delivery" in text for text in notifier.messages)


def test_unknown_becomes_needs_review_without_retry(tmp_path):
    automation = Automation(DeliveryResult.unknown())
    store, engine, _, _ = make_engine(tmp_path, automation)
    order = confirmed_order()
    store.enqueue_order(order)
    result = asyncio.run(engine.deliver(order.order_id))
    assert result is not None and result.status == DeliveryStatus.NEEDS_REVIEW
    assert store.orders(order_id=order.order_id)[0]["status"] == "NEEDS_REVIEW"
    assert store.claim_order(order.order_id) is False


def test_failure_is_terminal(tmp_path):
    store, engine, _, notifier = make_engine(
        tmp_path, Automation(DeliveryResult.failed(ErrorCode.INSUFFICIENT_BALANCE, "low"))
    )
    order = confirmed_order()
    store.enqueue_order(order)
    result = asyncio.run(engine.deliver(order.order_id))
    assert result is not None and result.status == DeliveryStatus.FAILED
    assert "1005" in "\n".join(notifier.messages)


def test_timeout_needs_review_and_is_never_retried(tmp_path):
    store, engine, _, _ = make_engine(tmp_path, Automation(DeliveryResult.delivered(), delay=0.5), timeout=0.05)
    order = confirmed_order()
    store.enqueue_order(order)
    result = asyncio.run(engine.deliver(order.order_id))
    assert result is not None and result.status == DeliveryStatus.NEEDS_REVIEW
    assert result.error_code == int(ErrorCode.DELIVERY_TIMEOUT)
    again = asyncio.run(engine.deliver(order.order_id))
    assert again is not None and again.status == DeliveryStatus.NEEDS_REVIEW


def test_ui_change_pauses_application(tmp_path):
    class Changed(Automation):
        def run(self, order: Order) -> DeliveryResult:
            from drop_alert.automation.base import UIChanged

            raise UIChanged("selector missing")

    store, engine, containers, notifier = make_engine(tmp_path, Changed(DeliveryResult.delivered()))
    order = confirmed_order()
    store.enqueue_order(order)
    result = asyncio.run(engine.deliver(order.order_id))
    assert result is not None and result.error_code == int(ErrorCode.APPLICATION_UI_CHANGED)
    assert store.app_state("demo")["paused"] == 1
    assert store.app_state("demo")["healthy"] == 0
    assert containers.started == 1
    assert any("UI change" in text for text in notifier.messages)


def test_boot_failure_is_definitive(tmp_path):
    store, engine, containers, _ = make_engine(tmp_path, Automation(DeliveryResult.delivered()))
    containers.boot = False
    order = confirmed_order()
    store.enqueue_order(order)
    result = asyncio.run(engine.deliver(order.order_id))
    assert result is not None and result.error_code == int(ErrorCode.REDROID_START_FAILED)
    assert store.orders(order_id=order.order_id)[0]["status"] == "FAILED"


def test_challenge_pauses_and_resumes_same_transaction(tmp_path):
    automation = ChallengeAutomation(DeliveryResult.delivered())
    store, engine, _, notifier = make_engine(tmp_path, automation)
    order = confirmed_order()
    store.enqueue_order(order)
    result = asyncio.run(engine.deliver(order.order_id))
    assert result is not None and result.status == DeliveryStatus.NEEDS_HUMAN
    challenge = store.pending_challenges()[0]
    resumed = asyncio.run(engine.submit_challenge(challenge["id"], "123456", 999))
    assert resumed.status == DeliveryStatus.DELIVERED
    assert store.pending_challenges() == []
    assert any("Security challenge" in text for text in notifier.messages)
    assert "123456" not in "\n".join(notifier.messages)


def test_duplicate_order_is_never_sent_twice(tmp_path):
    store, engine, containers, _ = make_engine(tmp_path, Automation(DeliveryResult.delivered()))
    order = confirmed_order()
    assert store.enqueue_order(order) == "new"
    assert store.enqueue_order(order) == "duplicate"
    first = asyncio.run(engine.deliver(order.order_id))
    assert first is not None and first.status == DeliveryStatus.DELIVERED
    assert store.enqueue_order(order) == "terminal"
    second = asyncio.run(engine.deliver(order.order_id))
    assert second is not None and second.status == DeliveryStatus.DELIVERED
    assert containers.started == 1
    assert len(store.orders(order_id=order.order_id)) == 1


def test_no_double_delivery_after_restart(tmp_path):
    path = str(tmp_path / "state.sqlite3")
    store = Store(path)
    store.upsert_app(APP)
    containers = Containers()
    engine = DeliveryEngine(
        store,
        containers,
        AlertService(store, Notifier()),
        lambda app: Automation(DeliveryResult.delivered()),
        {"demo": APP},
        timeout_seconds=1.0,
    )
    order = confirmed_order()
    store.enqueue_order(order)
    assert asyncio.run(engine.deliver(order.order_id)).status == DeliveryStatus.DELIVERED
    assert containers.started == 1
    store.close()

    reopened = Store(path)
    reopened.upsert_app(APP)
    fresh_containers = Containers()
    factory_calls: list[Order] = []

    def factory(app: AppSpec):
        factory_calls.append(app)  # type: ignore[arg-type]
        return Automation(DeliveryResult.delivered())

    restarted = DeliveryEngine(
        reopened,
        fresh_containers,
        AlertService(reopened, Notifier()),
        factory,  # type: ignore[arg-type]
        {"demo": APP},
        timeout_seconds=1.0,
    )
    assert reopened.enqueue_order(order) == "terminal"
    result = asyncio.run(restarted.deliver(order.order_id))
    assert result is not None and result.status == DeliveryStatus.DELIVERED
    assert fresh_containers.started == 0
    assert factory_calls == []
    reopened.close()


def test_unconfirmed_and_expired_orders_are_rejected():
    base = {
        "order_id": "bad-1",
        "application_id": "demo",
        "buyer_user_id": "buyer",
        "token_amount": 5,
    }
    with pytest.raises(ValueError):
        Order.from_mapping({**base, "confirmed": False})
    with pytest.raises(ValueError):
        Order.from_mapping({**base, "confirmed": True, "expires_at": 1})
    with pytest.raises(ValueError):
        Order.from_mapping({**base, "confirmed": True, "token_amount": "not-a-number"})


def test_expired_challenge_closes_order_as_review(tmp_path):
    automation = ChallengeAutomation(DeliveryResult.delivered())
    store, engine, containers, _ = make_engine(tmp_path, automation)
    engine.challenge_timeout_seconds = -1
    order = confirmed_order()
    store.enqueue_order(order)
    result = asyncio.run(engine.deliver(order.order_id))
    assert result is not None and result.status == DeliveryStatus.NEEDS_HUMAN
    asyncio.run(engine.expire_challenges())
    assert store.orders(order_id=order.order_id)[0]["status"] == "NEEDS_REVIEW"
    assert store.claim_order(order.order_id) is False
    assert containers.stopped >= 1


def test_captcha_continuation_never_stores_answer(tmp_path):
    automation = CaptchaAutomation(DeliveryResult.delivered())
    store, engine, _, notifier = make_engine(tmp_path, automation)
    order = confirmed_order()
    store.enqueue_order(order)
    result = asyncio.run(engine.deliver(order.order_id))
    assert result is not None and result.status == DeliveryStatus.NEEDS_HUMAN
    challenge = store.pending_challenges()[0]
    answer = "ZX9Q7"
    done = asyncio.run(engine.submit_challenge(challenge["id"], answer, 7))
    assert done.status == DeliveryStatus.DELIVERED
    row = store.orders(order_id=order.order_id)[0]
    stored = row["detail"] + row["result_json"] + str(store.audit_entries())
    stored += str(store.get_challenge(challenge["id"]))
    assert answer not in stored
    assert answer not in "\n".join(notifier.messages)
    assert answer.encode() not in Path(store.path).read_bytes()


def test_one_delivery_at_a_time_per_app(tmp_path):
    class Concurrent(Automation):
        active = 0
        peak = 0

        def run(self, order: Order) -> DeliveryResult:
            import time

            Concurrent.active += 1
            Concurrent.peak = max(Concurrent.peak, Concurrent.active)
            time.sleep(0.05)
            Concurrent.active -= 1
            return DeliveryResult.delivered()

    store, engine, containers, _ = make_engine(tmp_path, Concurrent(DeliveryResult.delivered()))
    store.enqueue_order(confirmed_order("a"))
    store.enqueue_order(confirmed_order("b"))

    async def run_both() -> None:
        await asyncio.gather(engine.deliver("a"), engine.deliver("b"))

    asyncio.run(run_both())
    assert Concurrent.peak == 1
    assert containers.started == 2


def test_error_table_has_required_codes():
    required = {
        ErrorCode.INVALID_CREDENTIALS,
        ErrorCode.EXPIRED_SESSION,
        ErrorCode.APPLICATION_UI_CHANGED,
        ErrorCode.BUYER_NOT_FOUND,
        ErrorCode.INSUFFICIENT_BALANCE,
        ErrorCode.REDROID_START_FAILED,
        ErrorCode.BINDER_UNAVAILABLE,
        ErrorCode.IPV6_UNAVAILABLE,
        ErrorCode.DISK_FULL,
        ErrorCode.TELEGRAM_UNREACHABLE,
        ErrorCode.OTP_REQUIRED,
        ErrorCode.OTP_EXPIRED,
        ErrorCode.VGA_GPU_DETECTED,
    }
    for code in required:
        assert message(code)
    assert ErrorCode.VGA_GPU_DETECTED == 1015
