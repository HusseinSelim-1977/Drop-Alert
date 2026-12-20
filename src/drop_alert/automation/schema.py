"""Phase C: strict validation for the extended UI-automation profile.

Validation is pure and side-effect free.  ``validate_profile`` runs before an
extended profile is trusted; a violation always means "refuse to run", never
"weaken the check".  The older flat profiles (which have no ``send_flow``) are
still accepted by the legacy loader and are not passed through here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

# A selector must carry at least one of these keys; raw coordinates alone are
# never allowed because the node is always found at runtime.
SELECTOR_KEYS = {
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
}
COORDINATE_KEYS = {"x", "y", "xy", "coordinates", "tap_xy", "bounds"}
SECRET_KEYS = {"password", "passwd", "secret", "api_key", "apikey", "token", "credentials"}
PLACEHOLDERS = {"{{username}}", "{{password}}"}
CHALLENGE_KINDS = {"", "otp", "captcha", "device_verification"}
DEFAULT_TOS_TRUE = True


class ProfileValidationError(ValueError):
    """A profile is unsafe or internally inconsistent; refuse to run it."""


def _compile(pattern: Any, what: str) -> None:
    try:
        re.compile(str(pattern))
    except re.error as exc:
        raise ProfileValidationError(f"{what} is not a valid regular expression") from exc


def _reject_literal_secrets(node: Any, path: str = "") -> None:
    if isinstance(node, Mapping):
        for key, value in node.items():
            key_lower = str(key).lower()
            if (
                key_lower in SECRET_KEYS
                and isinstance(value, str)
                and value
                and value not in PLACEHOLDERS
            ):
                raise ProfileValidationError(
                    f"literal secret at {path}{key}: only {{{{username}}}}/{{{{password}}}} "
                    "placeholders are allowed"
                )
            _reject_literal_secrets(value, f"{path}{key}.")
    elif isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
        for index, item in enumerate(node):
            _reject_literal_secrets(item, f"{path}{index}.")


def _check_selector(selector: Any, where: str) -> None:
    if not isinstance(selector, Mapping):
        raise ProfileValidationError(f"{where} must be a selector object")
    keys = set(selector)
    if not (keys & SELECTOR_KEYS):
        if keys & COORDINATE_KEYS:
            raise ProfileValidationError(
                f"{where} is coordinate-only; use a resource-id/text/desc selector"
            )
        raise ProfileValidationError(f"{where} has no recognised selector key")
    if "text_regex" in selector:
        _compile(selector["text_regex"], f"{where} text_regex")


def _check_steps(steps: Any, where: str) -> None:
    if not isinstance(steps, Sequence) or isinstance(steps, (str, bytes)):
        raise ProfileValidationError(f"{where} must be a list of selectors")
    for index, step in enumerate(steps):
        _check_selector(step, f"{where}[{index}]")


def _check_flow(flow: Any, where: str) -> None:
    if not isinstance(flow, Sequence) or isinstance(flow, (str, bytes)):
        raise ProfileValidationError(f"{where} must be a list of steps")
    for index, step in enumerate(flow):
        if not isinstance(step, Mapping):
            raise ProfileValidationError(f"{where}[{index}] must be an object")
        action = str(step.get("action", "tap"))
        keys = set(step)
        has_inline_selector = "selector" in keys or "selectors" in keys
        if action != "back" and not has_inline_selector and not (keys & SELECTOR_KEYS):
            if keys & COORDINATE_KEYS:
                raise ProfileValidationError(
                    f"{where}[{index}] is coordinate-only; use a selector"
                )
            raise ProfileValidationError(f"{where}[{index}] has no selector")
        if "selector" in step:
            _check_selector(step["selector"], f"{where}[{index}].selector")
        if "selectors" in step:
            _check_steps(step["selectors"], f"{where}[{index}].selectors")
        if step.get("secret"):
            value = step.get("value")
            if value is not None and str(value) not in PLACEHOLDERS:
                raise ProfileValidationError(
                    f"{where}[{index}] secret step must use a {{{{username}}}}/{{{{password}}}} "
                    "placeholder"
                )


def validate_profile(data: Mapping[str, Any]) -> None:
    """Raise ``ProfileValidationError`` unless the profile is safe to run."""
    if not isinstance(data, Mapping):
        raise ProfileValidationError("profile root must be an object")

    package = data.get("package")
    if not isinstance(package, str) or not package.strip():
        raise ProfileValidationError("package is required")
    if data.get("tos_acknowledged") is not DEFAULT_TOS_TRUE:
        raise ProfileValidationError(
            "tos_acknowledged must be true; automating a seller account may violate the app's terms"
        )
    if not (data.get("version_name") or data.get("min_version")):
        raise ProfileValidationError("a pinned version_name or min_version is required (D8)")

    _reject_literal_secrets(data)

    screens = data.get("screens", {}) or {}
    if not isinstance(screens, Mapping):
        raise ProfileValidationError("screens must be an object")
    for name, spec in screens.items():
        if not isinstance(spec, Mapping):
            raise ProfileValidationError(f"screen {name} must be an object")
        challenge = str(spec.get("challenge", ""))
        if challenge not in CHALLENGE_KINDS:
            raise ProfileValidationError(
                f"screen {name} challenge must be one of {sorted(CHALLENGE_KINDS)}"
            )
        _check_steps(spec.get("required", []), f"screen {name} required")
        _check_steps(spec.get("forbidden", []), f"screen {name} forbidden")

    _check_flow(data.get("login_flow", []) or [], "login_flow")
    send_flow = data.get("send_flow", []) or []
    _check_flow(send_flow, "send_flow")

    points = [
        step
        for step in send_flow
        if isinstance(step, Mapping) and step.get("point_of_no_return") is True
    ]
    if len(points) != 1:
        raise ProfileValidationError(
            f"send_flow must have exactly one point_of_no_return step (found {len(points)})"
        )

    known_dialogs = data.get("known_dialogs")
    if known_dialogs:
        _check_steps(known_dialogs, "known_dialogs")

    logged_in_check = data.get("logged_in_check")
    if logged_in_check:
        if isinstance(logged_in_check, Mapping):
            _check_selector(logged_in_check, "logged_in_check")
        else:
            _check_steps(logged_in_check, "logged_in_check")

    balance_selector = data.get("balance_selector")
    balance_parser = data.get("balance_parser")
    history_check = data.get("history_check")
    success_check = data.get("success_check")
    if balance_selector is not None:
        _check_selector(balance_selector, "balance_selector")
    if history_check is not None:
        _check_selector(history_check, "history_check")
    if success_check is not None:
        _check_selector(success_check, "success_check")
    has_balance = bool(balance_selector) and bool(balance_parser)
    if not (has_balance or history_check):
        raise ProfileValidationError(
            "profile needs a readable balance (balance_selector + balance_parser) or a "
            "history_check; verification must never be relaxed (D6)"
        )
    if balance_parser:
        _compile(balance_parser, "balance_parser")

    recipient = data.get("recipient_id_regex")
    if not recipient:
        raise ProfileValidationError("recipient_id_regex is required")
    _compile(recipient, "recipient_id_regex")

    minimum = data.get("min_amount")
    maximum = data.get("max_amount")
    if (
        isinstance(minimum, bool)
        or isinstance(maximum, bool)
        or not isinstance(minimum, int)
        or not isinstance(maximum, int)
        or minimum <= 0
        or maximum <= 0
    ):
        raise ProfileValidationError("min_amount and max_amount must be positive integers")
    if minimum > maximum:
        raise ProfileValidationError("min_amount must not exceed max_amount")
