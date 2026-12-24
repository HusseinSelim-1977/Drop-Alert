"""Role-based workflow editor and runner.

Only the CLI/terminal is used: ``view`` and the edit helpers return plain text.
Credentials are encrypted through ``SecretBox`` and ``Store.save_credential``;
OTP codes are fetched at run time, typed, and never stored or logged.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Optional

from ..errors import DropAlertError, ErrorCode
from ..secrets import SecretBox
from ..store import Store
from .format import (
    DIRECTIONS,
    SCHEMA_VERSION,
    STEP_TYPES,
    Step,
    WorkflowValidationError,
    is_placeholder,
    placeholder_field,
    validate_workflow,
)

LOG = logging.getLogger(__name__)

_ACTION_ALIASES = {
    "tap": "click",
    "input": "type",
    "enter": "type",
    "press_back": "back",
    "otp": "await_otp_via_telegram",
}
_SWIPE_COORDS = {
    "up": (360, 1000, 360, 400),
    "down": (360, 400, 360, 1000),
    "left": (1000, 600, 300, 600),
    "right": (300, 600, 1000, 600),
}


class Workflow:
    def __init__(
        self,
        app_id: str,
        package: str,
        steps: Optional[Any] = None,
        *,
        store: Optional[Store] = None,
        secretbox: Optional[SecretBox] = None,
        schema_version: int = SCHEMA_VERSION,
    ) -> None:
        self.app_id = app_id
        self.package = package
        self.schema_version = schema_version
        self.steps: list[Step] = [self._coerce_step(step) for step in (steps or [])]
        self.store = store
        self.secretbox = secretbox
        self._sleep = time.sleep
        self.validate()

    # -- serialization -------------------------------------------------
    @classmethod
    def from_mapping(
        cls,
        data: Mapping[str, Any],
        *,
        store: Optional[Store] = None,
        secretbox: Optional[SecretBox] = None,
    ) -> Workflow:
        validate_workflow(data)
        return cls(
            str(data["app_id"]),
            str(data["package"]),
            data["steps"],
            store=store,
            secretbox=secretbox,
        )

    @classmethod
    def load(
        cls,
        path: str,
        *,
        store: Optional[Store] = None,
        secretbox: Optional[SecretBox] = None,
    ) -> Workflow:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise WorkflowValidationError(f"invalid workflow JSON: {path}") from exc
        return cls.from_mapping(data, store=store, secretbox=secretbox)

    def save(self, path: str) -> None:
        self.validate()
        text = json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"
        Path(path).write_text(text, encoding="utf-8")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "app_id": self.app_id,
            "package": self.package,
            "steps": [step.to_dict() for step in self.steps],
        }

    def validate(self) -> None:
        validate_workflow(self.to_dict())

    # -- recording -----------------------------------------------------
    def build_step_from_command(
        self,
        role_name: str,
        action: str,
        index: Optional[int] = None,
        value: Optional[str] = None,
        secret: bool = False,
    ) -> Step:
        """Build one step; a secret value is encrypted, never embedded."""
        action = _ACTION_ALIASES.get(action, action)
        if action not in STEP_TYPES:
            raise WorkflowValidationError(f"unknown step action {action!r}")
        if action in {"click", "type"} and (not isinstance(role_name, str) or not role_name.strip()):
            raise WorkflowValidationError("click and type steps need a role name")
        if action == "click":
            return Step(type="click", role=role_name, index=index)
        if action == "type":
            if not secret:
                return Step(type="type", role=role_name, index=index, value=value)
            field = self._secret_field(role_name)
            if value is not None:
                self._update_credential(field, str(value))
            return Step(
                type="type",
                role=role_name,
                index=index,
                value="{{" + field + "}}",
                secret=True,
            )
        if action == "await_otp_via_telegram":
            return Step(type=action, role=role_name or "otp_field")
        if action == "swipe":
            direction = value if isinstance(value, str) and value in DIRECTIONS else "up"
            return Step(type="swipe", direction=direction)
        if action == "back":
            return Step(type="back")
        try:
            seconds = float(value) if value else 1.0
        except (TypeError, ValueError) as exc:
            raise WorkflowValidationError("wait needs a number of seconds") from exc
        return Step(type="wait", seconds=seconds)

    @staticmethod
    def _secret_field(role_name: str) -> str:
        lowered = role_name.casefold()
        if any(word in lowered for word in ("password", "passwd", "pass", "pin", "secret")):
            return "password"
        if any(word in lowered for word in ("username", "user", "email", "phone", "account")):
            return "username"
        raise WorkflowValidationError(
            f"role {role_name!r} is not a credential field; OTP and other values are never stored"
        )

    # -- credential store ----------------------------------------------
    def _require_store(self) -> None:
        if self.store is None or self.secretbox is None:
            raise DropAlertError(
                ErrorCode.SECRET_STORE_ERROR, "workflow has no encrypted credential store"
            )

    def load_credentials(self) -> dict[str, Any]:
        self._require_store()
        store, secretbox = self.store, self.secretbox
        assert store is not None and secretbox is not None
        raw = store.load_credential(self.app_id)
        if raw is None:
            return {}
        try:
            data = json.loads(secretbox.decrypt(raw))
        except ValueError as exc:
            raise DropAlertError(ErrorCode.SECRET_STORE_ERROR, "stored credentials are invalid") from exc
        if not isinstance(data, dict):
            raise DropAlertError(ErrorCode.SECRET_STORE_ERROR, "stored credentials are invalid")
        return data

    def _save_credentials(self, payload: dict[str, Any]) -> None:
        self._require_store()
        store, secretbox = self.store, self.secretbox
        assert store is not None and secretbox is not None
        text = json.dumps(payload, separators=(",", ":"))
        store.save_credential(self.app_id, secretbox.encrypt(text))

    def set_credentials(self, username: str, password: str) -> None:
        """Update the encrypted credential data used by placeholder steps."""
        if not str(username).strip() or not str(password):
            raise DropAlertError(ErrorCode.SECRET_STORE_ERROR, "username and password are required")
        self._save_credentials({"username": str(username), "password": str(password)})

    def _update_credential(self, field: str, value: str) -> None:
        payload = self.load_credentials()
        payload[field] = value
        self._save_credentials(payload)

    def has_credentials(self) -> bool:
        return self.store is not None and self.store.load_credential(self.app_id) is not None

    # -- terminal editing ----------------------------------------------
    @staticmethod
    def _coerce_step(value: Any) -> Step:
        if isinstance(value, Step):
            return value
        return Step.from_mapping(value)

    def _position(self, position: int, allow_end: bool = False) -> int:
        if isinstance(position, bool) or not isinstance(position, int):
            raise IndexError("step position must be an integer")
        limit = len(self.steps) if allow_end else len(self.steps) - 1
        if position < 0 or position > limit:
            raise IndexError(f"step position {position} out of range")
        return position

    def view(self) -> str:
        """Plain-text listing for the terminal; values are never printed."""
        lines = [
            f"workflow {self.app_id} package={self.package} schema={self.schema_version}",
            f"credentials: {'stored' if self.has_credentials() else 'none'}",
        ]
        lines.extend(f"{index:>2}  {step.describe()}" for index, step in enumerate(self.steps))
        return "\n".join(lines)

    def insert(self, position: int, step: Any) -> str:
        self.steps.insert(self._position(position, allow_end=True), self._coerce_step(step))
        self.validate()
        return self.view()

    def replace(self, position: int, step: Any) -> str:
        self.steps[self._position(position)] = self._coerce_step(step)
        self.validate()
        return self.view()

    def delete(self, position: int) -> str:
        self.steps.pop(self._position(position))
        return self.view()

    def reorder(self, source: int, destination: int) -> str:
        self._position(source)
        self._position(destination)
        self.steps.insert(destination, self.steps.pop(source))
        return self.view()

    # -- execution -----------------------------------------------------
    def _resolve(
        self,
        role_resolver: Any,
        automation: Any,
        step: Step,
        role: str = "",
        dump: Any = None,
    ) -> Any:
        target = role or step.role
        ui = dump if dump is not None else automation.dump_ui()
        node = role_resolver(ui, target, step.index)
        if node is None:
            raise DropAlertError(ErrorCode.APPLICATION_UI_CHANGED, f"role {target} is not on screen")
        return node

    def _value_for(self, step: Step) -> str:
        value = step.value or ""
        if not is_placeholder(value):
            return value
        field = placeholder_field(value)
        credentials = self.load_credentials()
        if field not in credentials:
            raise DropAlertError(
                ErrorCode.SECRET_STORE_ERROR, f"no stored {field} for {self.app_id}"
            )
        return str(credentials[field])

    @staticmethod
    def _order_fields(order: Any) -> tuple[str, Any, str]:
        get = order.get if isinstance(order, Mapping) else lambda key, default=None: getattr(
            order, key, default
        )
        recipient = get("recipient_id", None)
        if recipient is None:
            recipient = get("buyer_user_id", "")
        amount = get("amount", None)
        if amount is None:
            amount = get("token_amount", None)
        app_id = get("app_id", None)
        if app_id is None:
            app_id = get("application_id", "")
        return str(recipient or "").strip(), amount, str(app_id or "").strip()

    @staticmethod
    def _order_confirmed(order: Any) -> bool:
        get = order.get if isinstance(order, Mapping) else lambda key, default=None: getattr(
            order, key, default
        )
        confirmed = get("confirmed", None)
        return confirmed is None or bool(confirmed)

    def _verify_order(self, order: Any, dump: Any) -> None:
        """Fail safe unless a confirmed order's recipient and amount are on the final screen."""
        if not self._order_confirmed(order):
            raise DropAlertError(ErrorCode.DELIVERY_UNKNOWN, "order is not confirmed")
        recipient, amount, app_id = self._order_fields(order)
        if app_id != self.app_id:
            raise DropAlertError(ErrorCode.DELIVERY_UNKNOWN, "order application does not match workflow")
        if isinstance(amount, bool):
            raise DropAlertError(ErrorCode.ORDER_INVALID, "order amount is invalid")
        try:
            expected_amount = int(amount)
        except (TypeError, ValueError) as exc:
            raise DropAlertError(ErrorCode.ORDER_INVALID, "order amount is invalid") from exc
        if not recipient or expected_amount <= 0:
            raise DropAlertError(ErrorCode.ORDER_INVALID, "order recipient and amount are required")
        nodes = getattr(dump, "nodes", None) or ()
        texts = [
            value.strip()
            for node in nodes
            for value in (node.text, node.description)
            if value and value.strip()
        ]
        recipient_re = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(recipient)}(?![A-Za-z0-9_])")
        amount_re = re.compile(rf"(?<!\d){re.escape(str(expected_amount))}(?!\d)")
        if not any(recipient_re.search(text) for text in texts) or not any(
            amount_re.search(text) for text in texts
        ):
            raise DropAlertError(
                ErrorCode.DELIVERY_UNKNOWN,
                "transaction confirmation did not match order recipient or amount",
            )

    def _input_roles(self) -> list[Step]:
        seen: set[tuple[str, Optional[int]]] = set()
        fields: list[Step] = []
        for step in self.steps:
            if step.type == "type" and (step.role, step.index) not in seen:
                seen.add((step.role, step.index))
                fields.append(step)
        return fields

    def _clear_input_fields(self, automation: Any, role_resolver: Any, dump: Any) -> None:
        """Best-effort clear of every field the workflow typed into; no values logged."""
        adb = automation.adb
        clear = getattr(adb, "clear_focused", None)
        if clear is None:
            return
        fields = self._input_roles()
        cleared_any = False
        for step in fields:
            with contextlib.suppress(Exception):
                node = self._resolve(role_resolver, automation, step, dump=dump)
                adb.tap(*node.center)
                clear()
                cleared_any = True
        if fields and not cleared_any:
            with contextlib.suppress(Exception):
                clear()

    def run(
        self,
        automation: Any,
        role_resolver: Any,
        otp_handler: Any = None,
        order: Any = None,
    ) -> None:
        """Execute steps in order; check for challenges proactively after every step.

        When ``otp_handler`` is None, non-OTP challenges (VERIFY_YOU, RESEND) are
        still handled via :func:`~.automation.challenge.handle_non_otp`.
        Only OTP-specific steps (await_otp_via_telegram) require an otp_handler.
        One UIDump per step is shared by challenge detection, role resolution and
        confirmation read-back.  When ``order`` is given, the final screen must
        show its recipient/userID and amount before the run is treated as confirmed.
        """
        from ..automation.challenge import ChallengeType, detect, handle_non_otp

        adb = automation.adb

        def _check_challenge(dump: Any) -> bool:
            """Check ``dump``; return True if no UI-changing challenge action occurred."""
            if otp_handler is not None:
                outcome = otp_handler.run(dump)
                state = getattr(outcome, "state", outcome)
                state = getattr(state, "value", str(state))
                if state not in {"done", "entered"}:
                    raise DropAlertError(
                        ErrorCode.APPLICATION_UI_CHANGED, f"challenge {state}"
                    )
                return detect(dump, getattr(otp_handler, "otp_field", ())) is ChallengeType.NONE
            result = handle_non_otp(dump, adb, sleeper=self._sleep, otp_field=())
            if not result.handled:
                raise DropAlertError(
                    ErrorCode.APPLICATION_UI_CHANGED, f"challenge {result.kind.value}"
                )
            return result.kind is ChallengeType.NONE

        dump = automation.dump_ui()
        if not _check_challenge(dump):
            dump = automation.dump_ui()
        cleared = False

        for position, step in enumerate(self.steps):
            LOG.info("workflow %s step %d: %s", self.app_id, position, step.describe())
            if step.type == "type":
                cleared = False
            otp_step = step.type == "await_otp_via_telegram"
            if step.type == "wait":
                self._sleep(step.seconds)
            elif step.type == "back":
                adb.press_back()
            elif step.type == "swipe":
                adb.swipe(*_SWIPE_COORDS[step.direction], step.duration_ms)
            elif step.type in {"click", "type"}:
                node = self._resolve(role_resolver, automation, step, dump=dump)
                adb.tap(*node.center)
                if step.type == "type":
                    value = self._value_for(step)
                    if hasattr(adb, "clear_focused"):
                        adb.clear_focused()
                    if step.secret or is_placeholder(step.value):
                        if not getattr(node, "password", True):
                            raise DropAlertError(
                                ErrorCode.APPLICATION_UI_CHANGED,
                                "refusing to type a secret into a non-password field",
                            )
                        adb.type_secret(value)
                    else:
                        adb.text(value)
            elif otp_step:
                if otp_handler is None:
                    raise DropAlertError(
                        ErrorCode.CONFIGURATION_ERROR,
                        "await_otp_via_telegram step requires otp_handler",
                    )
                outcome = otp_handler.run(dump)
                state = getattr(outcome, "state", outcome)
                state = getattr(state, "value", str(state))
                if state not in {"done", "entered"}:
                    raise DropAlertError(
                        ErrorCode.APPLICATION_UI_CHANGED, f"OTP challenge {state}"
                    )

            if otp_step:
                # otp_handler.run(dump) already served as this step's challenge check.
                if position + 1 < len(self.steps) or order is not None or self._input_roles():
                    dump = automation.dump_ui()
                continue

            dump = automation.dump_ui()
            if not _check_challenge(dump):
                dump = automation.dump_ui()

            if order is None and step.type == "click" and any(
                word in step.role.casefold() for word in ("confirm", "send", "submit", "transfer")
            ):
                self._clear_input_fields(automation, role_resolver, dump)
                cleared = True

        if order is not None:
            try:
                self._verify_order(order, dump)
            finally:
                with contextlib.suppress(Exception):
                    self._clear_input_fields(automation, role_resolver, dump)
                cleared = True
        if not cleared:
            self._clear_input_fields(automation, role_resolver, dump)
