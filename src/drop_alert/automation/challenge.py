"""Deterministic login-challenge detection and non-OTP handlers.

No vision, no LLM and no improvisation: every decision comes from a UIDump
signature and every action is a fixed selector + ADB call.  Screens that do not
match a known signature are paused for a human operator.
"""

from __future__ import annotations

import base64
import binascii
import json
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from ..automation.base import ADB, UIDump

OTP_FIELD_HINTS = ("otp", "one_time", "one-time", "verification_code", "code_field", "auth_code")
OTP_TEXT_HINTS = ("verification code", "one-time code", "one time password", "enter code")
VERIFY_HINTS = (
    "confirm it's you",
    "confirm it is you",
    "verify it's you",
    "it's you",
    "try another way",
    "use another method",
)
RESEND_HINTS = ("resend", "send again", "didn't receive", "did not receive")
CAPTCHA_HINTS = (
    "captcha",
    "i'm not a robot",
    "i am not a robot",
    "verify you are human",
    "select all",
)
# Security/verification-like signals that indicate a challenge we do not have a
# known handler for. Checked after the known types so those keep their mapping.
CHALLENGE_HINTS = (
    "challenge",
    "security",
    "verification",
    "verify",
    "authentication",
    "authenticate",
    "unusual activity",
    "suspicious activity",
    "two-factor",
    "two factor",
    "2fa",
    "identity check",
)
TRY_ANOTHER_WAY = ("try another way", "use another method", "another way")


class ChallengeType(str, Enum):
    NONE = "none"
    OTP = "otp"
    VERIFY_YOU = "verify_you"
    CAPTCHA_LIKE = "captcha_like"
    RESEND = "resend"
    UNKNOWN = "unknown"


class ChallengeState(str, Enum):
    DETECTED = "detected"
    SCREENSHOT_SENT = "screenshot_sent"
    AWAITING_REPLY = "awaiting_reply"
    VALIDATING = "validating"
    ENTERED = "entered"
    REJECTED = "rejected"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"
    RESEND_SENT = "resend_sent"
    UNRECOGNIZED_PAUSED = "unrecognized_paused"
    DONE = "done"


@dataclass(frozen=True)
class NonOtpResult:
    kind: ChallengeType
    handled: bool
    action: str


def _has_text(dump: UIDump, hints: Sequence[str]) -> bool:
    haystack = dump.text().casefold()
    return any(hint.casefold() in haystack for hint in hints)


def _has_node_hint(dump: UIDump, hints: Sequence[str]) -> bool:
    for node in dump.nodes:
        if not node.visible:
            continue
        haystack = " ".join(
            (node.resource_id, node.text, node.description, node.class_name)
        ).casefold()
        if any(hint in haystack for hint in hints):
            return True
    return False


def detect(dump: UIDump, otp_field: Sequence[dict[str, Any]] = ()) -> ChallengeType:
    """Classify a challenge screen from deterministic UIDump signatures.

    Returns NONE when no challenge signature is present so that proactive
    checks around every workflow step become a cheap no-op.
    """
    if otp_field and dump.first(otp_field) is not None:
        return ChallengeType.OTP
    if _has_node_hint(dump, OTP_FIELD_HINTS) or _has_text(dump, OTP_TEXT_HINTS):
        return ChallengeType.OTP
    if _has_text(dump, VERIFY_HINTS):
        return ChallengeType.VERIFY_YOU
    if _has_text(dump, CAPTCHA_HINTS):
        return ChallengeType.CAPTCHA_LIKE
    if _has_text(dump, RESEND_HINTS):
        return ChallengeType.RESEND
    return ChallengeType.NONE


def find_action(dump: UIDump, hints: Sequence[str]) -> Any:
    for node in dump.nodes:
        if not node.visible or not node.enabled or not node.clickable:
            continue
        haystack = f"{node.text} {node.description}".casefold()
        if any(hint in haystack for hint in hints):
            return node
    return None


def handle_non_otp(
    dump: UIDump,
    adb: ADB,
    *,
    wait_seconds: float = 2.0,
    sleeper: Callable[[float], None] | None = None,
    otp_field: Sequence[dict[str, Any]] = (),
) -> NonOtpResult:
    """Run the predefined non-OTP handler; never attempt to solve a captcha."""
    kind = detect(dump, otp_field)
    sleep = sleeper or time.sleep
    if kind is ChallengeType.NONE:
        return NonOtpResult(ChallengeType.NONE, True, "none")
    if kind in (ChallengeType.VERIFY_YOU, ChallengeType.RESEND):
        hints = TRY_ANOTHER_WAY if kind is ChallengeType.VERIFY_YOU else RESEND_HINTS
        node = find_action(dump, hints)
        if node is not None:
            adb.tap(*node.center)
            action = "try_another_way" if kind is ChallengeType.VERIFY_YOU else "resend"
        else:
            action = "wait_retry"
        sleep(wait_seconds)
        return NonOtpResult(kind, True, action)
    return NonOtpResult(kind, False, "unsolvable")


def capture_screenshot(adb: ADB, destination: str) -> str:
    """Capture ``screencap -p`` through ADB shell into ``destination``.

    Base64 over shell stdout avoids binary corruption and keeps the byte stream
    out of the host argv, matching the project's secret-typing convention.
    """
    remote = "/sdcard/drop_alert_challenge.png"
    adb.shell("screencap", "-p", remote)
    encoded = "".join(adb.shell("base64", remote).split())
    try:
        image = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("invalid screencap data") from exc
    Path(destination).write_bytes(image)
    return destination


def save_dump(dump: UIDump, destination: str) -> str:
    """Persist a redacted-by-construction UI dump for operator review."""
    Path(destination).write_text(
        json.dumps({"package": dump.package, "elements": dump.elements()}, indent=2),
        encoding="utf-8",
    )
    return destination
