"""Transaction and system alert formatting and durable delivery."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from .errors import ErrorCode, message
from .logging_setup import redact
from .models import DeliveryResult, DeliveryStatus, Order
from .ports import Notifier
from .store import Store

LOG = logging.getLogger(__name__)


def _simple(text: str, limit: int = 3800) -> str:
    value = str(text)
    return value if len(value) <= limit else value[: limit - 1] + "…"


def mask_buyer(value: Any) -> str:
    """Show only the last four characters of a buyer identifier."""
    text = str(value or "")
    return "****" + text[-4:] if len(text) > 4 else "****"


def transaction_text(
    order: Order,
    result: DeliveryResult,
    application_name: str,
    timestamp: float | None = None,
) -> str:
    stamp = time.strftime(
        "%Y-%m-%d %H:%M:%S UTC",
        time.gmtime(time.time() if timestamp is None else timestamp),
    )
    if result.status == DeliveryStatus.DELIVERED:
        return _simple(
            "\n".join(
                [
                    "✅ Token delivery",
                    f"Time: {stamp}",
                    f"Application: {application_name}",
                    f"Order: {order.order_id}",
                    f"Buyer UserID: {mask_buyer(order.buyer_user_id)}",
                    f"Amount: {order.token_amount}",
                ]
            )
        )
    code = result.error_code or int(ErrorCode.DELIVERY_FAILED)
    # Never forward raw automation detail to Telegram: it can contain OTP,
    # captcha, buyer, or other verification data.  The stable table is safe.
    reason = message(code)
    icon = "⚠️" if result.status in {DeliveryStatus.NEEDS_HUMAN, DeliveryStatus.NEEDS_REVIEW} else "❌"
    return _simple(
        "\n".join(
            [
                f"{icon} Token delivery needs attention",
                f"Time: {stamp}",
                f"Application: {application_name}",
                f"Order: {order.order_id}",
                f"Error number: {code}",
                f"Reason: {reason}",
                f"Status: {result.status.value}",
            ]
        )
    )


class AlertService:
    def __init__(self, store: Store, notifier: Notifier, mode: str = "all") -> None:
        self.store = store
        self.notifier = notifier
        self.mode = mode

    def _allowed(self, status: DeliveryStatus) -> bool:
        mode = self.store.get_setting("alert_mode", self.mode)
        return mode == "all" or status != DeliveryStatus.DELIVERED

    async def transaction(self, order: Order, result: DeliveryResult, app_name: str) -> bool:
        text = transaction_text(order, result, app_name)
        LOG.info("transaction %s %s %s", order.order_id, result.status.value, result.error_code)
        if not self._allowed(result.status):
            return True
        return await self._send_or_queue(text, {"kind": "transaction", "order_id": order.order_id})

    async def system(self, text: str, kind: str = "system") -> bool:
        # Log only the alert kind: the body can contain operator or buyer data.
        LOG.warning("alert queued for delivery: %s", kind)
        return await self._send_or_queue(_simple(redact(text)), {"kind": kind})

    async def _send_or_queue(self, text: str, meta: dict[str, Any]) -> bool:
        try:
            sent = await self.notifier.send(text)
        except Exception as exc:  # noqa: BLE001 - alerting must not stop delivery
            LOG.warning("Telegram alert raised (%s)", type(exc).__name__)
            sent = False
        if sent:
            self.store.audit("system", "alert", "sent", str(meta.get("kind", "")))
            return True
        queued = (
            f"{text}\nError {int(ErrorCode.TELEGRAM_UNREACHABLE)}: "
            f"{message(ErrorCode.TELEGRAM_UNREACHABLE)}"
        )
        self.store.enqueue_alert({"text": queued, **meta})
        self.store.audit("system", "alert", "queued", str(meta.get("kind", "")))
        return False

    async def flush(self, limit: int = 20) -> int:
        sent = 0
        for row in self.store.pending_alerts(limit):
            try:
                payload = json.loads(row["payload"])
                kind = str(payload.get("kind", ""))
                raw = str(payload.get("text", ""))
                text = _simple(raw if kind == "transaction" else redact(raw))
                if await self.notifier.send(text):
                    self.store.mark_alert_sent(int(row["id"]))
                    self.store.audit("system", "alert", "sent", str(payload.get("kind", "")))
                    sent += 1
                else:
                    self.store.mark_alert_attempt(int(row["id"]))
                    break
            except Exception as exc:  # noqa: BLE001
                LOG.warning("queued alert failed (%s)", type(exc).__name__)
                self.store.mark_alert_attempt(int(row["id"]))
                break
        return sent
