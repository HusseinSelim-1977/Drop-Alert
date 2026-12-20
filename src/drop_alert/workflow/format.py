"""Role-based workflow JSON format and strict validation.

A step names a logical role; it never carries a UI element id, selector or raw
coordinate.  Literal credentials are forbidden in the file: only
``{{username}}`` / ``{{password}}`` placeholders may appear.  OTP steps have no
value at all -- the code is fetched at run time and never persisted.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Optional

SCHEMA_VERSION = 1

STEP_TYPES = frozenset(
    {"click", "type", "swipe", "back", "wait", "await_otp_via_telegram"}
)
DIRECTIONS = frozenset({"up", "down", "left", "right"})
PLACEHOLDER_RE = re.compile(r"^\{\{(username|password)\}\}$")
ROLE_TYPES = frozenset({"click", "type", "await_otp_via_telegram"})

# Any key outside this table is rejected.  That is what keeps raw element ids,
# selectors and coordinates out of a saved workflow.
ALLOWED_KEYS: dict[str, frozenset[str]] = {
    "click": frozenset({"type", "role", "index"}),
    "type": frozenset({"type", "role", "index", "value", "secret"}),
    "swipe": frozenset({"type", "direction", "duration_ms"}),
    "back": frozenset({"type"}),
    "wait": frozenset({"type", "seconds"}),
    "await_otp_via_telegram": frozenset({"type", "role", "submit_role"}),
}


class WorkflowValidationError(ValueError):
    """A workflow is unsafe or malformed; refuse to save or run it."""


def is_placeholder(value: Any) -> bool:
    return isinstance(value, str) and PLACEHOLDER_RE.match(value) is not None


def placeholder_field(value: str) -> str:
    match = PLACEHOLDER_RE.match(value)
    if match is None:
        raise WorkflowValidationError("not a credential placeholder")
    return match.group(1)


def _check_role(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise WorkflowValidationError(f"{where} must be a non-empty role name")
    if any(marker in value for marker in ("/", ":", "@+id")):
        raise WorkflowValidationError(f"{where} must be a role name, not an element id")
    return value


def validate_step(data: Any, where: str = "step") -> None:
    """Validate one step mapping.  Raise ``WorkflowValidationError`` on failure."""
    if not isinstance(data, Mapping):
        raise WorkflowValidationError(f"{where} must be an object")
    step_type = data.get("type")
    if not isinstance(step_type, str) or step_type not in STEP_TYPES:
        raise WorkflowValidationError(f"{where} has unknown type {step_type!r}")
    extra = set(data) - ALLOWED_KEYS[step_type]
    if extra:
        raise WorkflowValidationError(
            f"{where} has unsupported keys: {', '.join(sorted(str(k) for k in extra))}"
        )

    if step_type in ROLE_TYPES:
        _check_role(data.get("role"), f"{where}.role")
    if "index" in data:
        index = data["index"]
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise WorkflowValidationError(f"{where}.index must be a non-negative integer")
    if "value" in data:
        value = data["value"]
        if value is not None and not isinstance(value, str):
            raise WorkflowValidationError(f"{where}.value must be a string")
    if "secret" in data and not isinstance(data["secret"], bool):
        raise WorkflowValidationError(f"{where}.secret must be a boolean")
    if step_type != "type" and data.get("secret"):
        raise WorkflowValidationError(f"{where}: secret is only valid on type steps")
    if step_type == "type" and data.get("secret"):
        value = data.get("value")
        if value is not None and not is_placeholder(value):
            raise WorkflowValidationError(f"{where}: a secret value must be a placeholder")
    if step_type == "await_otp_via_telegram":
        if "value" in data:
            raise WorkflowValidationError(f"{where}: an OTP step must not carry a value")
        if "submit_role" in data:
            _check_role(data["submit_role"], f"{where}.submit_role")
    if step_type == "wait":
        seconds = data.get("seconds", 1.0)
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds < 0:
            raise WorkflowValidationError(f"{where}.seconds must be a non-negative number")
    if step_type == "swipe":
        direction = data.get("direction", "up")
        if not isinstance(direction, str) or direction not in DIRECTIONS:
            raise WorkflowValidationError(f"{where}.direction must be one of {sorted(DIRECTIONS)}")
        duration = data.get("duration_ms", 300)
        if isinstance(duration, bool) or not isinstance(duration, int) or duration < 0:
            raise WorkflowValidationError(f"{where}.duration_ms must be a non-negative integer")


def validate_workflow(data: Any) -> None:
    """Validate the root document; raise ``WorkflowValidationError`` on failure."""
    if not isinstance(data, Mapping):
        raise WorkflowValidationError("workflow root must be an object")
    if data.get("schema_version") != SCHEMA_VERSION:
        raise WorkflowValidationError(f"schema_version must be {SCHEMA_VERSION}")
    for key in ("app_id", "package"):
        if not isinstance(data.get(key), str) or not str(data[key]).strip():
            raise WorkflowValidationError(f"{key} must be a non-empty string")
    steps = data.get("steps")
    if not isinstance(steps, list):
        raise WorkflowValidationError("steps must be a list")
    for index, step in enumerate(steps):
        validate_step(step, f"steps[{index}]")


@dataclass
class Step:
    type: str
    role: str = ""
    index: Optional[int] = None
    value: Optional[str] = None
    secret: bool = False
    seconds: float = 1.0
    direction: str = "up"
    duration_ms: int = 300
    submit_role: str = ""

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any], where: str = "step") -> Step:
        validate_step(data, where)
        return cls(
            type=str(data["type"]),
            role=str(data.get("role", "")),
            index=data.get("index"),
            value=data.get("value"),
            secret=bool(data.get("secret", False)),
            seconds=float(data.get("seconds", 1.0)),
            direction=str(data.get("direction", "up")),
            duration_ms=int(data.get("duration_ms", 300)),
            submit_role=str(data.get("submit_role", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": self.type}
        if self.type in ROLE_TYPES:
            out["role"] = self.role
        if self.index is not None:
            out["index"] = self.index
        if self.type == "type":
            if self.value is not None:
                out["value"] = self.value
            if self.secret:
                out["secret"] = True
        if self.type == "wait":
            out["seconds"] = self.seconds
        if self.type == "swipe":
            out["direction"] = self.direction
            if self.duration_ms != 300:
                out["duration_ms"] = self.duration_ms
        if self.type == "await_otp_via_telegram" and self.submit_role:
            out["submit_role"] = self.submit_role
        return out

    def describe(self) -> str:
        """Terminal-safe description: never includes a value or an OTP."""
        text = self.type
        if self.role:
            text += " " + self.role
        if self.index is not None:
            text += f"#{self.index}"
        if self.type == "type" and self.secret:
            text += " [secret]"
        if self.type == "wait":
            text += f" {self.seconds:g}s"
        if self.type == "await_otp_via_telegram" and self.submit_role:
            text += " submit=" + self.submit_role
        return text
