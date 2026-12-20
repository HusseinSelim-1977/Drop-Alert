"""Phase E: the security-critical delivery transaction.

``DeliveryTransaction`` interprets a new-style (``send_flow``) profile.  It is
deliberately split from the orchestration in :mod:`drop_alert.delivery`: the
engine owns the 30-second budget, the atomic SQLite claim and idempotency; this
class owns the exact UI sequence and the point-of-no-return discipline.

Safety rules enforced here, independent of the engine:

* Pre-UI validation (recipient, amount, confirmed, balance) fails *safe* with no
  irreversible action taken.
* The recipient and amount are read back from the review screen and compared
  exactly before anything is confirmed.
* A durable ``about_to_confirm`` journal entry is written *before* the single
  point-of-no-return tap, and that tap is performed exactly once, never retried.
* Any doubt at or after the tap becomes ``NEEDS_REVIEW``; it is never retried.
"""

from __future__ import annotations

import contextlib
import math
import re
from collections.abc import Mapping
from typing import Any, Callable, Optional

from ..errors import ErrorCode
from ..models import DeliveryResult, Order
from .base import AutomationError, AutomationProfile, ProfileAutomation

_SELECTOR_KEYS = (
    "resource_id",
    "resource_id_suffix",
    "text",
    "text_contains",
    "description",
    "description_contains",
    "class_contains",
    "text_regex",
    "password",
    "focused",
    "clickable",
)


def _selector_of(step: Mapping[str, Any]) -> Mapping[str, Any]:
    selector = step.get("selector")
    if isinstance(selector, Mapping):
        return selector
    inline = {key: step[key] for key in _SELECTOR_KEYS if key in step}
    return inline


class DeliveryTransaction:
    """Run one ``send_flow`` for an order, with read-back and a single confirm tap."""

    def __init__(
        self,
        engine: ProfileAutomation,
        order: Order,
        journal: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.engine = engine
        self.profile: AutomationProfile = engine.profile
        self.raw: dict[str, Any] = self.profile.raw or {}
        self.order = order
        self._journal = journal or (lambda state: None)

    # -- helpers --------------------------------------------------------------
    def _render(self, value: str, recipient: str, amount: int) -> str:
        rendered = (
            str(value)
            .replace("{{recipient_id}}", recipient)
            .replace("{{amount}}", str(amount))
        )
        if "{{" in rendered:
            raise AutomationError(ErrorCode.CONFIGURATION_ERROR, "unrendered placeholder in send_flow")
        return rendered

    def _run_step(self, step: Mapping[str, Any], recipient: str, amount: int) -> None:
        action = str(step.get("action", "tap"))
        selector = _selector_of(step)
        if action == "tap":
            self.engine.tap(selector)
        elif action == "type":
            value = self._render(str(step.get("value", "")), recipient, amount)
            self.engine.type_text(selector, value, secret=bool(step.get("secret")))
        elif action == "back":
            self.engine.press_back()
        else:
            raise AutomationError(
                ErrorCode.APPLICATION_UI_CHANGED, f"unknown send_flow action: {action}"
            )

    def _fee(self, amount: int) -> int:
        model = self.raw.get("fee_model") or {}
        kind = str(model.get("type", "none"))
        if kind in ("none", ""):
            return 0
        try:
            if kind == "fixed":
                return max(0, int(model.get("amount", 0)))
            if kind == "percent":
                percent = float(model.get("percent", 0))
                return max(0, int(math.ceil(amount * percent / 100.0)))
        except (TypeError, ValueError) as exc:
            raise AutomationError(ErrorCode.CONFIGURATION_ERROR, f"invalid fee_model: {exc}") from exc
        return 0

    def _read_balance(self) -> Optional[int]:
        selector = self.raw.get("balance_selector")
        if not selector:
            return None
        parser = str(self.raw.get("balance_parser") or r"[0-9]+")
        try:
            dump = self.engine.dump_ui()
        except AutomationError:
            return None
        node = dump.find(selector)
        if node is None:
            return None
        try:
            match = re.search(parser, node.text)
        except re.error:
            return None
        if not match:
            return None
        try:
            return int(match.group(0))
        except (TypeError, ValueError):
            return None

    def _readback_matches(self, recipient: str, amount: int) -> bool:
        dump = self.engine.dump_ui()
        texts = [str(node.text).strip() for node in dump.nodes if node.text]
        recipient_re = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(recipient)}(?![A-Za-z0-9_])")
        amount_re = re.compile(rf"(?<!\d){re.escape(str(amount))}(?!\d)")
        has_recipient = any(text == recipient or recipient_re.search(text) for text in texts)
        has_amount = any(text == str(amount) or amount_re.search(text) for text in texts)
        return has_recipient and has_amount

    def _back_out(self) -> None:
        with contextlib.suppress(Exception):
            self.engine.press_back()

    def _verify(self, balance_before: Optional[int], debit: int) -> DeliveryResult:
        success_check = self.raw.get("success_check")
        history_check = self.raw.get("history_check")
        dump = None
        for _ in range(3):
            try:
                dump = self.engine.dump_ui()
            except AutomationError:
                dump = None
            if dump is not None and success_check and dump.find(success_check) is not None:
                break
            self.engine._sleep(0.3)
        if dump is None or (success_check and dump.find(success_check) is None):
            return DeliveryResult.needs_review(
                ErrorCode.DELIVERY_UNKNOWN, "the success screen did not appear after the transfer"
            )
        balance_after = None
        selector = self.raw.get("balance_selector")
        if selector:
            node = dump.find(selector)
            if node is not None:
                try:
                    match = re.search(str(self.raw.get("balance_parser") or r"[0-9]+"), node.text)
                except re.error:
                    match = None
                if match:
                    try:
                        balance_after = int(match.group(0))
                    except (TypeError, ValueError):
                        balance_after = None
        if balance_before is not None and balance_after is None:
            return DeliveryResult.needs_review(
                ErrorCode.DELIVERY_UNKNOWN, "the balance could not be read after the transfer"
            )
        if (
            balance_before is not None
            and balance_after is not None
            and balance_after != balance_before - debit
        ):
            return DeliveryResult.needs_review(
                ErrorCode.DELIVERY_FAILED, "the balance did not decrease by the expected amount"
            )
        if history_check and dump.find(history_check) is None:
            return DeliveryResult.needs_review(
                ErrorCode.DELIVERY_UNKNOWN, "the transfer was not visible in the history"
            )
        return DeliveryResult.delivered()

    # -- validation -----------------------------------------------------------
    def _validate(self, recipient: str, amount: int) -> Optional[DeliveryResult]:
        if not self.order.confirmed:
            return DeliveryResult.failed(ErrorCode.ORDER_NOT_CONFIRMED, "the order is not confirmed")
        regex = self.raw.get("recipient_id_regex")
        if regex:
            try:
                matched = re.fullmatch(str(regex), recipient)
            except re.error as exc:
                return DeliveryResult.failed(ErrorCode.CONFIGURATION_ERROR, f"invalid recipient_id_regex: {exc}")
            if matched is None:
                return DeliveryResult.failed(
                    ErrorCode.BUYER_NOT_FOUND, "the recipient ID does not match the profile format"
                )
        try:
            min_amount = int(self.raw.get("min_amount", 1) or 1)
            max_amount = int(self.raw.get("max_amount", 0) or 0)
        except (TypeError, ValueError) as exc:
            return DeliveryResult.failed(ErrorCode.CONFIGURATION_ERROR, f"invalid amount range: {exc}")
        if amount < min_amount or (max_amount and amount > max_amount):
            return DeliveryResult.failed(
                ErrorCode.ORDER_INVALID, "the amount is outside the profile's allowed range"
            )
        return None

    # -- public ---------------------------------------------------------------
    def run(self) -> DeliveryResult:
        recipient = str(self.order.buyer_user_id)
        try:
            amount = int(self.order.token_amount)
        except (TypeError, ValueError):
            return DeliveryResult.failed(ErrorCode.ORDER_INVALID, "token amount is not a valid integer")
        invalid = self._validate(recipient, amount)
        if invalid is not None:
            return invalid

        steps: list[Mapping[str, Any]] = list(self.raw.get("send_flow") or [])
        point = next(
            (index for index, step in enumerate(steps) if step.get("point_of_no_return")), None
        )
        if point is None:
            return DeliveryResult.failed(
                ErrorCode.CONFIGURATION_ERROR, "the profile has no point-of-no-return step"
            )

        try:
            fee = self._fee(amount)
        except AutomationError as exc:
            return DeliveryResult.failed(exc.code, exc.detail)
        debit = amount + fee
        balance_before = self._read_balance()
        if balance_before is not None and balance_before < debit:
            return DeliveryResult.failed(
                ErrorCode.INSUFFICIENT_BALANCE, "the seller balance is below the order amount"
            )

        # Steps before the point of no return are always safe to retry.
        try:
            for step in steps[:point]:
                self._run_step(step, recipient, amount)
            if not self._readback_matches(recipient, amount):
                self._back_out()
                return DeliveryResult.failed(
                    ErrorCode.APPLICATION_UI_CHANGED,
                    "the review screen did not show the expected recipient and amount",
                )
        except AutomationError as exc:
            return DeliveryResult.failed(exc.code, exc.detail)

        # POINT OF NO RETURN: journal, then tap exactly once.
        self._journal("about_to_confirm")
        try:
            self._run_step(steps[point], recipient, amount)
        except Exception as exc:  # noqa: BLE001 - outcome now uncertain
            return DeliveryResult.needs_review(
                ErrorCode.DELIVERY_UNKNOWN, f"the confirm tap outcome is unknown: {exc}"
            )

        return self._verify(balance_before, debit)
