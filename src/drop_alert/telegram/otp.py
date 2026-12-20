"""Telegram-driven OTP challenge state machine.

The owner supplies the code manually.  Nothing is inferred, no OTP is written
to a workflow file, and the raw code never reaches Telegram messages or logs.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, SimpleQueue
from typing import Any

from ..automation.base import ADB, UIDump, redact_text
from ..automation.challenge import (
    ChallengeState,
    ChallengeType,
    capture_screenshot,
    detect,
    find_action,
    handle_non_otp,
    save_dump,
)

DEFAULT_TIMEOUT = 120.0
DEFAULT_REMINDERS = (30.0, 60.0, 90.0)
DEFAULT_RETRY_LIMIT = 3
DEFAULT_MIN_LENGTH = 4
DEFAULT_MAX_LENGTH = 8
POLL_INTERVAL = 0.25


@dataclass(frozen=True)
class TelegramReply:
    chat_id: int
    text: str
    message_id: int | None = None


@dataclass(frozen=True)
class OtpOutcome:
    state: ChallengeState
    attempts: int = 0


class OtpChallengeHandler:
    """Drive one OTP screen from detection to a terminal state."""

    def __init__(
        self,
        adb: ADB,
        telegram: Any,
        owner_chat_id: int,
        app_id: str,
        workflow_step: str = "login",
        screen_type: str = "otp",
        *,
        otp_field: Sequence[dict[str, Any]] = (),
        confirm: Sequence[dict[str, Any]] = (),
        resend: Sequence[dict[str, Any]] = (),
        min_length: int = DEFAULT_MIN_LENGTH,
        max_length: int = DEFAULT_MAX_LENGTH,
        timeout: float = DEFAULT_TIMEOUT,
        reminders: Sequence[float] = DEFAULT_REMINDERS,
        retry_limit: int = DEFAULT_RETRY_LIMIT,
        screenshot_dir: str = "",
        now: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        if min_length < 1 or max_length < min_length:
            raise ValueError("invalid OTP length range")
        self.adb = adb
        self.telegram = telegram
        self.owner_chat_id = int(owner_chat_id)
        self.app_id = app_id
        self.workflow_step = workflow_step
        self.screen_type = screen_type
        self.otp_field = list(otp_field)
        self.confirm = list(confirm)
        self.resend = list(resend)
        self.min_length = min_length
        self.max_length = max_length
        self.timeout = float(timeout)
        self.reminders = tuple(float(value) for value in reminders)
        self.retry_limit = int(retry_limit)
        self.screenshot_dir = str(screenshot_dir or ".")
        self._now = now or time.monotonic
        self._sleep = sleep or time.sleep
        self._inbox: SimpleQueue[TelegramReply] = SimpleQueue()
        self._caption_message_id: int | None = None
        self.state = ChallengeState.DETECTED
        self.history: list[ChallengeState] = [self.state]
        self.active = False

    # -- public API ---------------------------------------------------
    def submit_reply(self, reply: TelegramReply) -> None:
        """Feed an incoming Telegram message into the paused state machine."""
        self._inbox.put(reply)

    def run(self, dump: UIDump) -> OtpOutcome:
        """Handle a challenge (or no-op on a clean screen) and return its terminal state.

        Safe to call proactively after every workflow step:
        - NONE -> return DONE immediately (no screenshot, no Telegram, no typing).
        - VERIFY_YOU / RESEND -> run predefined handler; return DONE when handled,
          otherwise pause_unrecognized for unsolvable cases.
        - CAPTCHA_LIKE / UNKNOWN -> pause_unrecognized (never solve captcha).
        - OTP -> full OTP flow (photo, owner-only reply, typing).
        """
        self.active = True
        try:
            kind = detect(dump, self.otp_field)
            if kind is ChallengeType.OTP:
                return self._handle_otp(dump)
            if kind is ChallengeType.NONE:
                self._transition(ChallengeState.DONE)
                return OtpOutcome(self.state)
            if kind in (ChallengeType.VERIFY_YOU, ChallengeType.RESEND):
                result = handle_non_otp(
                    dump,
                    self.adb,
                    sleeper=self._sleep,
                    otp_field=self.otp_field,
                )
                if result.handled:
                    self._transition(ChallengeState.DONE)
                    return OtpOutcome(self.state)
                return self.pause_unrecognized(dump, kind)
            return self.pause_unrecognized(dump, kind)
        finally:
            self.active = False

    def pause_unrecognized(self, dump: UIDump, kind: ChallengeType) -> OtpOutcome:
        """Stop safely: save evidence, notify, and wait for an operator command."""
        self._transition(ChallengeState.UNRECOGNIZED_PAUSED)
        screenshot = capture_screenshot(self.adb, str(Path(self.screenshot_dir) / "challenge.png"))
        dump_path = save_dump(dump, str(Path(self.screenshot_dir) / "challenge_dump.json"))
        notice = (
            f"Unrecognized {kind.value} challenge for {self.app_id} "
            f"(step={self.workflow_step}, screen={self.screen_type}). Paused. "
            f"Evidence: {screenshot}, {dump_path}. Use /cancel or /continue."
        )
        self._notify_text(notice)
        print(notice)
        deadline = self._now() + self.timeout
        while self._now() < deadline:
            reply = self._take_reply()
            if reply is None:
                self._sleep(POLL_INTERVAL)
                continue
            if reply.chat_id != self.owner_chat_id:
                continue
            command = reply.text.strip().lower()
            if command == "/cancel":
                self._transition(ChallengeState.CANCELLED)
                return OtpOutcome(self.state)
            if command == "/continue":
                self._transition(ChallengeState.DONE)
                return OtpOutcome(self.state)
            self._notify_text("Only /cancel or /continue are accepted while paused.")
        self._transition(ChallengeState.TIMEOUT)
        return OtpOutcome(self.state)

    # -- OTP flow -----------------------------------------------------
    def _handle_otp(self, dump: UIDump) -> OtpOutcome:
        screenshot = capture_screenshot(self.adb, str(Path(self.screenshot_dir) / "challenge.png"))
        self._transition(ChallengeState.SCREENSHOT_SENT)
        caption = (
            f"OTP required for {self.app_id} "
            f"(step={self.workflow_step}, screen={self.screen_type}). "
            f"Screenshot: {screenshot}. Reply with the code; /resend or /cancel."
        )
        result = self._send_photo(
            screenshot, redact_text(caption, limit=400)
        )
        if isinstance(result, dict):
            message_id = result.get("message_id")
            self._caption_message_id = int(message_id) if message_id is not None else None
        self._transition(ChallengeState.AWAITING_REPLY)
        attempts = 0
        start = self._now()
        reminders = list(self.reminders)
        while True:
            reply = self._take_reply()
            if reply is not None:
                attempts = self._consume_reply(reply, dump, attempts)
                if self.state in (ChallengeState.CANCELLED, ChallengeState.DONE):
                    return OtpOutcome(self.state, attempts)
                if self.state is ChallengeState.REJECTED and attempts >= self.retry_limit:
                    return OtpOutcome(self.state, attempts)
                continue
            elapsed = self._now() - start
            while reminders and elapsed >= reminders[0]:
                threshold = reminders.pop(0)
                self._notify_text(
                    f"Still waiting for the OTP for {self.app_id} ({int(threshold)}s)."
                )
            if elapsed >= self.timeout:
                self._transition(ChallengeState.TIMEOUT)
                return OtpOutcome(self.state, attempts)
            self._sleep(POLL_INTERVAL)

    def _consume_reply(self, reply: TelegramReply, dump: UIDump, attempts: int) -> int:
        if reply.chat_id != self.owner_chat_id:
            return attempts
        self._delete_message(reply.chat_id, reply.message_id)
        text = reply.text.strip()
        command = text.split()[0].lower() if text else ""
        if command == "/cancel":
            self._transition(ChallengeState.CANCELLED)
            self._edit_caption("OTP challenge cancelled.")
            return attempts
        if command == "/resend":
            self._request_resend(dump)
            return attempts
        if not self._code_pattern().fullmatch(text):
            self._notify_text("OTP must be digits only, within the configured length range.")
            return attempts
        self._transition(ChallengeState.VALIDATING)
        self._edit_caption("OTP code received and being validated.")
        attempts += 1
        node = dump.first(self.otp_field) if self.otp_field else find_action(dump, ("otp", "code"))
        if node is None:
            self._transition(ChallengeState.REJECTED)
            self._notify_text("OTP field is not on screen; challenge rejected.")
            return attempts
        self.adb.tap(*node.center)
        self.adb.text(text)  # raw code never logged or stored here
        confirm = dump.first(self.confirm) if self.confirm else find_action(
            dump, ("confirm", "continue", "submit", "verify")
        )
        if confirm is not None:
            self.adb.tap(*confirm.center)
        text = ""  # ponytail: do not keep the code alive past this call
        self._transition(ChallengeState.ENTERED)
        if detect(self.adb.dump(), self.otp_field) is ChallengeType.OTP:
            self._transition(ChallengeState.REJECTED)
            self._notify_text(f"OTP rejected. Attempt {attempts} of {self.retry_limit}.")
            if attempts < self.retry_limit:
                self._transition(ChallengeState.AWAITING_REPLY)
            return attempts
        self._transition(ChallengeState.DONE)
        self._notify_text("OTP accepted.")
        return attempts

    def _request_resend(self, dump: UIDump) -> None:
        node = dump.first(self.resend) if self.resend else find_action(dump, ("resend", "send again"))
        if node is not None:
            self.adb.tap(*node.center)
        self._transition(ChallengeState.RESEND_SENT)
        self._notify_text("Resend requested; waiting for the new code.")
        self._transition(ChallengeState.AWAITING_REPLY)

    # -- helpers ------------------------------------------------------
    def _code_pattern(self) -> re.Pattern[str]:
        return re.compile(rf"\d{{{self.min_length},{self.max_length}}}")

    def _transition(self, state: ChallengeState) -> None:
        self.state = state
        self.history.append(state)

    def _take_reply(self) -> TelegramReply | None:
        try:
            return self._inbox.get_nowait()
        except Empty:
            return None

    def _send_photo(self, path: str, caption: str) -> Any:
        sender = getattr(self.telegram, "send_photo", None)
        if callable(sender):
            return sender(self.owner_chat_id, path, caption=caption)
        return self._notify_text(caption)

    def _notify_text(self, text: str) -> Any:
        value = redact_text(str(text), limit=400)
        sender = getattr(self.telegram, "send_message", None)
        if callable(sender):
            return sender(self.owner_chat_id, value)
        notify = getattr(self.telegram, "notify", None)
        if callable(notify):
            return notify(value)
        return None

    def _edit_caption(self, text: str) -> None:
        editor = getattr(self.telegram, "edit_message", None)
        if callable(editor) and self._caption_message_id is not None:
            editor(self.owner_chat_id, self._caption_message_id, redact_text(text, limit=400))

    def _delete_message(self, chat_id: int, message_id: int | None) -> None:
        deleter = getattr(self.telegram, "delete_message", None)
        if callable(deleter) and message_id is not None:
            deleter(chat_id, message_id)


__all__ = ["OtpChallengeHandler", "OtpOutcome", "TelegramReply"]
