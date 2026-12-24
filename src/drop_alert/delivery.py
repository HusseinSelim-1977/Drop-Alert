"""The delivery state machine.

Safety rules encoded here:

* the order ID is the idempotency key;
* only a PENDING order can be claimed;
* one delivery runs per application at a time;
* the whole confirmed-order path is bounded by 30 seconds;
* UNKNOWN and timeout become NEEDS_REVIEW and are never retried;
* a UI mismatch pauses the application and blocks token sending.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import time
from typing import Any, Callable

from .alerts import AlertService
from .automation.base import AutomationError, ChallengeRequired, UIChanged
from .errors import ErrorCode
from .models import (
    AppSpec,
    ChallengeKind,
    DeliveryResult,
    DeliveryStatus,
    Order,
)
from .ports import Automation, ContainerManager
from .redroid.manager import DisplayForbidden
from .store import Store

LOG = logging.getLogger(__name__)

_CONFIRM_HOOKS = ("_confirm_result", "verify_confirmation", "confirm_order", "confirm_delivery")
_CLEAR_HOOKS = (
    "_clear_transaction_fields",
    "clear_input_fields",
    "clear_after_delivery",
    "clear_inputs",
)


def _find_hook(obj: Any, names: tuple[str, ...]) -> Any:
    for name in names:
        hook = getattr(obj, name, None)
        if callable(hook):
            return hook
    return None


def _call_hook(hook: Any, *args: Any) -> Any:
    try:
        params = inspect.signature(hook).parameters.values()
        arity = sum(
            1 for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        )
    except (TypeError, ValueError):
        arity = 1
    return hook(*args[:arity])


def _order_identity(order: Order, app: AppSpec) -> tuple[str, int, str]:
    recipient = getattr(order, "recipient_id", None) or order.buyer_user_id
    amount = getattr(order, "amount", None)
    if amount is None:
        amount = order.token_amount
    app_id = getattr(order, "app_id", None) or app.app_id
    return str(recipient), int(amount), str(app_id)


def _result_matches_order(result: DeliveryResult, order: Order, app: AppSpec) -> bool:
    if getattr(result, "confirmed", True) is False:
        return False
    recipient, amount, app_id = _order_identity(order, app)
    expected = (
        (("recipient_id", "confirmed_recipient_id", "confirmed_recipient", "buyer_user_id"), recipient),
        (("amount", "confirmed_amount", "token_amount"), str(amount)),
        (("app_id", "application_id", "confirmed_app_id"), app_id),
        (("order_id", "confirmed_order_id"), order.order_id),
    )
    for names, value in expected:
        for name in names:
            found = getattr(result, name, None)
            if found is not None and str(found) != value:
                return False
    return True


class DeliveryEngine:
    def __init__(
        self,
        store: Store,
        containers: ContainerManager,
        alerts: AlertService,
        automation_factory: Callable[[AppSpec], Automation],
        apps: dict[str, AppSpec],
        timeout_seconds: float = 30.0,
        challenge_timeout_seconds: int = 900,
    ) -> None:
        self.store = store
        self.containers = containers
        self.alerts = alerts
        self.automation_factory = automation_factory
        self.apps = apps
        self.timeout_seconds = timeout_seconds
        self.challenge_timeout_seconds = challenge_timeout_seconds
        self._locks: dict[str, asyncio.Lock] = {}
        self._active: dict[str, Automation] = {}
        self._last_activity: dict[str, float] = {}
        self.events: Any = None

    def _lock(self, app_id: str) -> asyncio.Lock:
        if app_id not in self._locks:
            self._locks[app_id] = asyncio.Lock()
        return self._locks[app_id]

    @property
    def last_activity(self) -> dict[str, float]:
        return dict(self._last_activity)

    def _emit(self, name: str, order_id: str, app_id: str) -> None:
        self.store.audit("system", "state_change", name, f"{order_id} {app_id}")
        bus = self.events
        if bus is None:
            return
        from .events import Event

        with contextlib.suppress(Exception):
            bus.publish_nowait(Event.create(name, order_id=order_id, app_id=app_id))

    def _terminal(self, order: Order, app_id: str, result: DeliveryResult) -> None:
        if result.status == DeliveryStatus.DELIVERED:
            self._emit("DELIVERED", order.order_id, app_id)
        elif result.status == DeliveryStatus.FAILED:
            self._emit("FAILED_SAFE", order.order_id, app_id)
        elif result.status in (DeliveryStatus.NEEDS_REVIEW, DeliveryStatus.UNKNOWN):
            self._emit("NEEDS_REVIEW", order.order_id, app_id)

    def _bind_journal(self, automation: Automation, order: Order) -> None:
        store = self.store
        order_id = order.order_id

        def journal(state: str) -> None:
            with contextlib.suppress(Exception):
                store.mark_journal(order_id, state)

        with contextlib.suppress(Exception):
            automation.journal = journal  # type: ignore[attr-defined]

    def _confirmation_matches(
        self, automation: Automation, order: Order, app: AppSpec, result: DeliveryResult
    ) -> bool:
        hook = _find_hook(automation, _CONFIRM_HOOKS)
        if hook is not None:
            try:
                if getattr(hook, "__name__", "") == "_confirm_result":
                    outcome = hook(result)
                else:
                    outcome = _call_hook(hook, order, result, app)
            except Exception:  # noqa: BLE001 - doubt after success means review
                LOG.warning("delivery confirmation check failed for %s", app.app_id)
                return False
            if isinstance(outcome, DeliveryResult):
                return (
                    outcome.status == DeliveryStatus.DELIVERED
                    and _result_matches_order(outcome, order, app)
                    and _result_matches_order(result, order, app)
                )
            if not bool(outcome):
                return False
        return _result_matches_order(result, order, app)

    def _clear_inputs(self, automation: Automation, app: AppSpec) -> None:
        # ponytail: dedicated automation hook clears all input fields in one pass;
        # fallback is a single no-dump focused-field clear to keep latency low.
        try:
            hook = _find_hook(automation, _CLEAR_HOOKS)
            if hook is not None:
                _call_hook(hook)
                return
            clear_field = getattr(automation, "clear_field", None)
            if callable(clear_field):
                for selector in getattr(automation, "clear_selectors", ()) or ():
                    with contextlib.suppress(Exception):
                        clear_field(selector)
            clear_focused = getattr(automation, "clear_focused", None)
            if callable(clear_focused):
                clear_focused()
        except Exception:  # noqa: BLE001 - cleanup never flips a confirmed delivery
            LOG.warning("post-delivery input cleanup failed for %s", app.app_id)

    def _settle(
        self, automation: Automation, order: Order, app: AppSpec, result: DeliveryResult
    ) -> DeliveryResult:
        if not self._confirmation_matches(automation, order, app, result):
            return DeliveryResult.needs_review(
                ErrorCode.DELIVERY_UNKNOWN, "delivery confirmation did not match the order"
            )
        self._clear_inputs(automation, app)
        return result

    async def deliver(self, order_id: str) -> DeliveryResult | None:
        row = self.store.get_order(order_id)
        if not row:
            return None
        status = DeliveryStatus(row["status"])
        if status.terminal or status == DeliveryStatus.NEEDS_HUMAN:
            self.store.audit("system", "delivery_duplicate", "ignored", order_id)
            return DeliveryResult(status, int(row["error_code"]), row["detail"])
        order = Order(
            order_id=row["order_id"],
            application_id=row["application_id"],
            buyer_user_id=row["buyer_user_id"],
            token_amount=int(row["token_amount"]),
            confirmed=bool(row["confirmed"]),
        )
        try:
            order.validate()
        except ValueError as exc:
            result = DeliveryResult.failed(ErrorCode.ORDER_INVALID, str(exc))
            self._terminal(order, order.application_id, result)
            self.store.finish_order(order_id, result)
            await self.alerts.transaction(order, result, order.application_id)
            return result
        app = self.apps.get(order.application_id)
        if app is None:
            result = DeliveryResult.failed(ErrorCode.CONFIGURATION_ERROR, "unknown application")
            self._terminal(order, order.application_id, result)
            self.store.finish_order(order_id, result)
            await self.alerts.transaction(order, result, order.application_id)
            return result

        async with self._lock(app.app_id):
            state = self.store.app_state(app.app_id) or {}
            if state.get("paused") or not state.get("healthy", True):
                if not self.store.claim_order(order_id):
                    self.store.audit("system", "delivery_duplicate", "ignored", order_id)
                    return None
                result = DeliveryResult.needs_review(
                    ErrorCode.APP_UNHEALTHY, "application paused or unhealthy; manual review required"
                )
                self._terminal(order, app.app_id, result)
                self.store.finish_order(order_id, result)
                await self.alerts.transaction(order, result, app.name)
                return result
            if not self.store.claim_order(order_id):
                self.store.audit("system", "delivery_duplicate", "ignored", order_id)
                return None
            self._last_activity[app.app_id] = time.monotonic()
            result = await self._with_timeout(order, app)
            self._terminal(order, app.app_id, result)
            self.store.finish_order(order_id, result)
            await self.alerts.transaction(order, result, app.name)
            self._last_activity[app.app_id] = time.monotonic()
            return result

    async def _with_timeout(self, order: Order, app: AppSpec) -> DeliveryResult:
        try:
            return await asyncio.wait_for(
                self._execute(order, app), timeout=self.timeout_seconds
            )
        except asyncio.TimeoutError:
            automation = self._active.pop(order.order_id, None)
            cancel_fn = getattr(automation, "cancel", None)
            if callable(cancel_fn):
                with contextlib.suppress(Exception):
                    cancel_fn()
            await self._safe_reset(app)
            return DeliveryResult.needs_review(
                ErrorCode.DELIVERY_TIMEOUT,
                "The transfer took longer than 30 seconds; automatic retry is blocked.",
            )
        except DisplayForbidden as exc:
            await self._safe_reset(app)
            await self.alerts.system("🚫 Hard failure: " + str(exc), "vga_gpu")
            return DeliveryResult.failed(ErrorCode.VGA_GPU_DETECTED, str(exc))
        except ChallengeRequired as exc:
            return await self._needs_human(order, app, exc)
        except UIChanged as exc:
            self._pause_unhealthy(app, exc.detail)
            await self.alerts.system(
                "⚠️ UI change detected for "
                f"{app.name}: the automation was paused and nothing was sent.\n"
                f"Reason: {exc.detail}",
                "ui_changed",
            )
            await self._safe_reset(app)
            return DeliveryResult.failed(ErrorCode.APPLICATION_UI_CHANGED, exc.detail)
        except AutomationError as exc:
            if exc.code == ErrorCode.INVALID_CREDENTIALS:
                self.store.audit("system", "session", "invalid_credentials", app.app_id)
            if exc.code in {ErrorCode.DELIVERY_UNKNOWN, ErrorCode.REDROID_START_FAILED}:
                await self._safe_reset(app)
            return DeliveryResult.failed(exc.code, exc.detail)
        except Exception as exc:  # noqa: BLE001
            LOG.exception("delivery failed unexpectedly")
            await self._safe_reset(app)
            return DeliveryResult.unknown(ErrorCode.DELIVERY_UNKNOWN, str(exc)[:300])

    async def _execute(self, order: Order, app: AppSpec) -> DeliveryResult:
        self._emit("PREPARING", order.order_id, app.app_id)
        started = await asyncio.to_thread(self.containers.start, app)
        self.store.set_container_state(app.app_id, "starting")
        LOG.info("started container %s for %s", started, app.app_id)
        booted = await asyncio.to_thread(self.containers.wait_booted, app, 20.0)
        if not booted:
            self.store.set_container_state(app.app_id, "failed")
            await self._safe_reset(app)
            return DeliveryResult.failed(
                ErrorCode.REDROID_START_FAILED, "Android did not finish booting in time."
            )
        self.store.set_container_state(app.app_id, "running")
        self._emit("READY", order.order_id, app.app_id)
        automation = self.automation_factory(app)
        self._bind_journal(automation, order)
        self._active[order.order_id] = automation
        self._emit("DELIVERING", order.order_id, app.app_id)
        try:
            result = await asyncio.to_thread(automation.run, order)
        except ChallengeRequired:
            # Keep the live automation instance so the human answer can continue
            # the exact same transaction rather than starting a second one.
            raise
        except asyncio.CancelledError:
            self._active.pop(order.order_id, None)
            cancel_fn = getattr(automation, "cancel", None)
            if callable(cancel_fn):
                with contextlib.suppress(Exception):
                    cancel_fn()
            raise
        except BaseException:
            self._active.pop(order.order_id, None)
            raise
        else:
            self._active.pop(order.order_id, None)
            if result.status == DeliveryStatus.DELIVERED:
                result = await asyncio.to_thread(self._settle, automation, order, app, result)
        if result.status == DeliveryStatus.UNKNOWN:
            await self._safe_reset(app)
            return DeliveryResult.needs_review(
                result.error_code or ErrorCode.DELIVERY_UNKNOWN, result.detail
            )
        if result.status == DeliveryStatus.FAILED:
            await self._safe_reset(app)
            return result
        return result

    async def _needs_human(
        self, order: Order, app: AppSpec, exc: ChallengeRequired
    ) -> DeliveryResult:
        automation = self._active.get(order.order_id)
        if automation is None:
            return DeliveryResult.needs_review(
                exc.request.code,
                "Challenge raised but delivery context was lost; manual review required.",
            )
        request = exc.request
        expires = time.time() + self.challenge_timeout_seconds
        challenge_id = self.store.create_challenge(
            order.order_id, app.app_id, request.kind, request.prompt, expires
        )
        self._emit("ChallengeRequired", order.order_id, app.app_id)
        self._active[order.order_id] = automation
        result = DeliveryResult.needs_human(
            request.code, f"Security challenge #{challenge_id}: {request.prompt}"
        )
        await self.alerts.system(
            "\n".join(
                [
                    "🔐 Security challenge",
                    f"Application: {app.name}",
                    f"Order: {order.order_id}",
                    f"Type: {request.kind.value}",
                    f"Challenge: #{challenge_id}",
                    "An owner or admin must respond from the Security menu.",
                ]
            ),
            "security_challenge",
        )
        self._last_activity[app.app_id] = time.monotonic()
        return result

    async def submit_challenge(
        self, challenge_id: int, answer: str, telegram_id: int
    ) -> DeliveryResult:
        row = self.store.get_challenge(challenge_id)
        if not row or row["status"] != "pending":
            raise ValueError("challenge is not pending")
        order_row = self.store.get_order(row["order_id"])
        if not order_row:
            raise ValueError("unknown order")
        app = self.apps.get(order_row["application_id"])
        if app is None:
            raise ValueError("unknown application")
        if not self.store.answer_challenge(challenge_id, telegram_id):
            raise ValueError("challenge expired or already answered")
        order = Order(
            order_id=order_row["order_id"],
            application_id=order_row["application_id"],
            buyer_user_id=order_row["buyer_user_id"],
            token_amount=int(order_row["token_amount"]),
            confirmed=bool(order_row["confirmed"]),
        )
        async with self._lock(app.app_id):
            self._last_activity[app.app_id] = time.monotonic()
            automation = self._active.get(order.order_id)
            if automation is None:
                result = DeliveryResult.needs_review(
                    ErrorCode.HUMAN_CHALLENGE_FAILED,
                    "delivery context was lost; manual review required",
                )
                self._terminal(order, app.app_id, result)
                self.store.finish_order(order.order_id, result)
                self.store.audit(str(telegram_id), "challenge_submit", result.status.value, order.order_id)
                await self.alerts.transaction(order, result, app.name)
                return result
            try:
                result = await asyncio.wait_for(
                    asyncio.to_thread(automation.submit_challenge, answer),
                    timeout=self.timeout_seconds,
                )
            except asyncio.TimeoutError:
                cancel_fn = getattr(automation, "cancel", None)
                if callable(cancel_fn):
                    with contextlib.suppress(Exception):
                        cancel_fn()
                await self._safe_reset(app)
                result = DeliveryResult.unknown(
                    ErrorCode.DELIVERY_TIMEOUT, "Challenge continuation timed out; review needed."
                )
            except ChallengeRequired as exc:
                return await self._needs_human(order, app, exc)
            except UIChanged as exc:
                self._pause_unhealthy(app, exc.detail)
                await self._safe_reset(app)
                result = DeliveryResult.failed(ErrorCode.APPLICATION_UI_CHANGED, exc.detail)
            except AutomationError as exc:
                result = DeliveryResult.failed(exc.code, exc.detail)
            except Exception as exc:  # noqa: BLE001
                LOG.exception("challenge submission failed unexpectedly")
                await self._safe_reset(app)
                result = DeliveryResult.unknown(ErrorCode.DELIVERY_UNKNOWN, str(exc)[:300])
            finally:
                answer = ""  # noqa: F841 - drop the plaintext immediately
            if result.status == DeliveryStatus.UNKNOWN:
                result = DeliveryResult.needs_review(
                    result.error_code or ErrorCode.DELIVERY_UNKNOWN, result.detail
                )
            elif result.status == DeliveryStatus.FAILED:
                await self._safe_reset(app)
            elif result.status == DeliveryStatus.DELIVERED:
                result = await asyncio.to_thread(self._settle, automation, order, app, result)
            self._terminal(order, app.app_id, result)
            self.store.finish_order(order.order_id, result)
            self._active.pop(order.order_id, None)
            await self.alerts.transaction(order, result, app.name)
            self.store.audit(str(telegram_id), "challenge_submit", result.status.value, order.order_id)
            self._last_activity[app.app_id] = time.monotonic()
            return result

    async def expire_challenges(self) -> None:
        for row in self.store.expire_challenges():
            order_id = row["order_id"]
            order_row = self.store.get_order(order_id)
            # A challenge that nobody answered leaves the transaction in an
            # unknown state.  Close it as NEEDS_REVIEW so it can never be
            # retried automatically, and release the live automation.
            if order_row and order_row["status"] == DeliveryStatus.NEEDS_HUMAN.value:
                code = (
                    ErrorCode.CAPTCHA_EXPIRED
                    if row["kind"] == ChallengeKind.CAPTCHA.value
                    else ErrorCode.OTP_EXPIRED
                )
                result = DeliveryResult.needs_review(
                    code, "The security challenge expired; automatic retry is blocked."
                )
                order = Order(
                    order_id=order_row["order_id"],
                    application_id=order_row["application_id"],
                    buyer_user_id=order_row["buyer_user_id"],
                    token_amount=int(order_row["token_amount"]),
                    confirmed=bool(order_row["confirmed"]),
                )
                self._terminal(order, order.application_id, result)
                self.store.finish_order(order_id, result)
                self._active.pop(order_id, None)
                app = self.apps.get(order_row["application_id"])
                if app is not None:
                    async with self._lock(app.app_id):
                        await self._safe_reset(app)
            await self.alerts.system(
                f"⌛ Security challenge #{row['id']} expired for order {order_id}.",
                "challenge_expired",
            )
            self.store.audit("system", "challenge_expired", "expired", order_id)

    def _pause_unhealthy(self, app: AppSpec, reason: str) -> None:
        self.store.set_app_health(app.app_id, False, reason)
        self.store.set_app_paused(app.app_id, True)
        self.store.audit("system", "app_paused", "ui_changed", app.app_id)
        LOG.error("application %s paused: %s", app.app_id, reason)

    async def _safe_reset(self, app: AppSpec) -> None:
        try:
            await asyncio.to_thread(self.containers.stop, app)
            self.store.set_container_state(app.app_id, "stopped")
        except Exception:  # noqa: BLE001
            LOG.exception("could not stop Redroid for %s", app.app_id)

    async def reap_idle(self, idle_seconds: dict[str, int]) -> None:
        now = time.monotonic()
        for app_id, last in list(self._last_activity.items()):
            idle = idle_seconds.get(app_id, 300)
            if now - last >= idle:
                app = self.apps.get(app_id)
                if app is None:
                    continue
                if self._lock(app_id).locked():
                    continue
                if any(
                    challenge["app_id"] == app_id
                    for challenge in self.store.pending_challenges()
                ):
                    continue
                try:
                    await asyncio.to_thread(self.containers.stop, app)
                    self.store.set_container_state(app_id, "stopped")
                except Exception:  # noqa: BLE001
                    LOG.exception("idle stop failed for %s", app_id)
                self._last_activity.pop(app_id, None)
