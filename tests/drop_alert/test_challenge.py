from __future__ import annotations

import base64
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from drop_alert.automation.base import Node, UIDump  # noqa: E402
from drop_alert.automation.challenge import (  # noqa: E402
    ChallengeState,
    ChallengeType,
    capture_screenshot,
    detect,
    handle_non_otp,
)
from drop_alert.telegram.otp import OtpChallengeHandler, TelegramReply  # noqa: E402

OWNER = 100
CODE = "1234"
REMOTE_PNG = "/sdcard/drop_alert_challenge.png"


def visible_node(**kwargs):
    defaults = dict(
        text="",
        resource_id="",
        description="",
        class_name="android.widget.TextView",
        clickable=False,
        enabled=True,
        bounds=(0, 0, 100, 100),
        package="com.app",
    )
    defaults.update(kwargs)
    return Node(**defaults)


def otp_dump():
    return UIDump(
        package="com.app",
        nodes=[
            visible_node(text="Enter verification code"),
            visible_node(
                resource_id="com.app:id/otp",
                class_name="android.widget.EditText",
                focused=True,
                bounds=(10, 20, 90, 60),
            ),
            visible_node(text="Continue", clickable=True, bounds=(20, 70, 80, 110)),
        ],
    )


def success_dump():
    return UIDump(package="com.app", nodes=[visible_node(text="Transfer complete")])


def captcha_dump():
    return UIDump(package="com.app", nodes=[visible_node(text="Solve the CAPTCHA")])


def verify_dump():
    return UIDump(
        package="com.app",
        nodes=[
            visible_node(text="Confirm it's you"),
            visible_node(text="Try another way", clickable=True, bounds=(5, 5, 55, 45)),
        ],
    )


class Clock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class FakeADB:
    def __init__(self, dump, success_after: int | None = None) -> None:
        self.dump_obj = dump
        self.after_dump = success_dump()
        self.success_after = success_after
        self.calls: list[tuple[str, ...]] = []
        self.taps: list[tuple[int, int]] = []
        self.typed: list[str] = []

    def shell(self, *parts, **kwargs):
        self.calls.append(tuple(parts))
        if parts and parts[0] == "base64":
            return base64.b64encode(b"png-bytes").decode("ascii")
        return ""

    def dump(self):
        if self.success_after is not None and len(self.typed) >= self.success_after:
            return self.after_dump
        return self.dump_obj

    def tap(self, x, y):
        self.taps.append((x, y))

    def text(self, value):
        self.typed.append(value)


class FakeTelegram:
    def __init__(self) -> None:
        self.photos: list[dict] = []
        self.messages: list[dict] = []
        self.edits: list[dict] = []
        self.deleted: list[tuple[int, object]] = []
        self._next_id = 1

    def send_photo(self, chat_id, path, caption=None):
        self.photos.append({"chat_id": chat_id, "path": path, "caption": caption})
        message_id = self._next_id
        self._next_id += 1
        return {"message_id": message_id}

    def send_message(self, chat_id, text, **kwargs):
        self.messages.append({"chat_id": chat_id, "text": text})
        message_id = self._next_id
        self._next_id += 1
        return {"message_id": message_id}

    def edit_message(self, chat_id, message_id, text, **kwargs):
        self.edits.append({"chat_id": chat_id, "message_id": message_id, "text": text})
        return True

    def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))
        return True

    def all_text(self):
        return [item["caption"] for item in self.photos] + [
            item["text"] for item in self.messages + self.edits
        ]


def make_handler(adb, telegram, clock, tmp_path, **kwargs):
    defaults = dict(
        adb=adb,
        telegram=telegram,
        owner_chat_id=OWNER,
        app_id="shop",
        workflow_step="login",
        screen_type="otp",
        otp_field=[{"resource_id": "com.app:id/otp"}],
        confirm=[{"text": "Continue"}],
        resend=[{"text": "Resend"}],
        screenshot_dir=str(tmp_path),
        now=clock,
        sleep=lambda seconds: clock.advance(seconds),
    )
    defaults.update(kwargs)
    return OtpChallengeHandler(**defaults)


def test_detect_all_signature_types():
    assert detect(otp_dump()) is ChallengeType.OTP
    assert detect(otp_dump(), [{"resource_id": "com.app:id/otp"}]) is ChallengeType.OTP
    assert detect(verify_dump()) is ChallengeType.VERIFY_YOU
    assert detect(captcha_dump()) is ChallengeType.CAPTCHA_LIKE
    assert detect(UIDump(nodes=[visible_node(text="Resend code")])) is ChallengeType.RESEND
    assert detect(UIDump(nodes=[visible_node(text="Nothing special")])) is ChallengeType.NONE


def test_handle_non_otp_taps_try_another_way():
    adb = FakeADB(verify_dump())
    result = handle_non_otp(verify_dump(), adb, sleeper=lambda _: None)
    assert result.kind is ChallengeType.VERIFY_YOU
    assert result.handled is True
    assert result.action == "try_another_way"
    assert adb.taps == [(30, 25)]


def test_handle_non_otp_never_solves_captcha():
    adb = FakeADB(captcha_dump())
    result = handle_non_otp(captcha_dump(), adb, sleeper=lambda _: None)
    assert result.handled is False
    assert result.action == "unsolvable"
    assert adb.taps == []


def test_handle_non_otp_none_returns_handled():
    adb = FakeADB(UIDump(nodes=[visible_node(text="Home screen")]))
    result = handle_non_otp(
        UIDump(nodes=[visible_node(text="Home screen")]),
        adb,
        sleeper=lambda _: None,
    )
    assert result.kind is ChallengeType.NONE
    assert result.handled is True
    assert result.action == "none"
    assert adb.taps == []


def test_capture_screenshot_uses_screencap(tmp_path):
    target = str(tmp_path / "shot.png")
    adb = FakeADB(otp_dump())
    assert capture_screenshot(adb, target) == target
    assert Path(target).read_bytes() == b"png-bytes"
    assert ("screencap", "-p", REMOTE_PNG) in adb.calls


def test_otp_success_transitions_and_caption(tmp_path):
    telegram, clock, adb = FakeTelegram(), Clock(), FakeADB(otp_dump(), success_after=1)
    handler = make_handler(adb, telegram, clock, tmp_path)
    handler.submit_reply(TelegramReply(OWNER, CODE, message_id=7))
    outcome = handler.run(otp_dump())
    assert outcome.state is ChallengeState.DONE
    assert outcome.attempts == 1
    assert handler.history == [
        ChallengeState.DETECTED,
        ChallengeState.SCREENSHOT_SENT,
        ChallengeState.AWAITING_REPLY,
        ChallengeState.VALIDATING,
        ChallengeState.ENTERED,
        ChallengeState.DONE,
    ]
    assert adb.typed == [CODE]
    assert (50, 90) in adb.taps  # confirm button center
    caption = telegram.photos[0]["caption"]
    assert "shop" in caption and "login" in caption and "otp" in caption
    assert ("screencap", "-p", REMOTE_PNG) in adb.calls


def test_timeout_sends_30_60_90_reminders(tmp_path):
    telegram, clock = FakeTelegram(), Clock()
    handler = make_handler(FakeADB(otp_dump()), telegram, clock, tmp_path)
    outcome = handler.run(otp_dump())
    assert outcome.state is ChallengeState.TIMEOUT
    assert handler.history[-1] is ChallengeState.TIMEOUT
    reminders = [text for text in telegram.all_text() if "Still waiting" in text]
    assert reminders == [
        "Still waiting for the OTP for shop (30s).",
        "Still waiting for the OTP for shop (60s).",
        "Still waiting for the OTP for shop (90s).",
    ]


def test_wrong_otp_hits_retry_limit(tmp_path):
    telegram, clock = FakeTelegram(), Clock()
    handler = make_handler(FakeADB(otp_dump()), telegram, clock, tmp_path, timeout=5)
    for _ in range(3):
        handler.submit_reply(TelegramReply(OWNER, "9999", message_id=8))
    outcome = handler.run(otp_dump())
    assert outcome.state is ChallengeState.REJECTED
    assert outcome.attempts == 3
    assert handler.history.count(ChallengeState.REJECTED) == 3
    assert handler.history.count(ChallengeState.AWAITING_REPLY) == 3
    assert len([n for n in telegram.all_text() if "OTP rejected" in n]) == 3


def test_wrong_otp_then_success(tmp_path):
    telegram, clock = FakeTelegram(), Clock()
    handler = make_handler(
        FakeADB(otp_dump(), success_after=2), telegram, clock, tmp_path, timeout=5
    )
    handler.submit_reply(TelegramReply(OWNER, "9999", message_id=8))
    handler.submit_reply(TelegramReply(OWNER, CODE, message_id=9))
    outcome = handler.run(otp_dump())
    assert outcome.state is ChallengeState.DONE
    assert outcome.attempts == 2
    assert ChallengeState.REJECTED in handler.history
    assert ChallengeState.DONE in handler.history


def test_resend_command(tmp_path):
    telegram, clock, adb = FakeTelegram(), Clock(), FakeADB(otp_dump(), success_after=1)
    handler = make_handler(adb, telegram, clock, tmp_path, timeout=5)
    resend_node = visible_node(text="Resend", clickable=True, bounds=(0, 200, 40, 240))
    dump = otp_dump()
    dump.nodes.append(resend_node)
    handler.submit_reply(TelegramReply(OWNER, "/resend", message_id=3))
    handler.submit_reply(TelegramReply(OWNER, CODE, message_id=4))
    outcome = handler.run(dump)
    assert outcome.state is ChallengeState.DONE
    assert ChallengeState.RESEND_SENT in handler.history
    assert (20, 220) in adb.taps


def test_cancel_command(tmp_path):
    telegram, clock, adb = FakeTelegram(), Clock(), FakeADB(otp_dump())
    handler = make_handler(adb, telegram, clock, tmp_path, timeout=5)
    handler.submit_reply(TelegramReply(OWNER, "/cancel", message_id=2))
    outcome = handler.run(otp_dump())
    assert outcome.state is ChallengeState.CANCELLED
    assert handler.history[-1] is ChallengeState.CANCELLED
    assert adb.typed == []


def test_unauthorized_reply_rejected_and_redacted(tmp_path, caplog):
    telegram, clock, adb = FakeTelegram(), Clock(), FakeADB(otp_dump())
    handler = make_handler(adb, telegram, clock, tmp_path, timeout=1, reminders=())
    handler.submit_reply(TelegramReply(999, CODE, message_id=6))
    outcome = handler.run(otp_dump())
    assert outcome.state is ChallengeState.TIMEOUT
    assert adb.typed == []
    assert all(CODE not in text for text in telegram.all_text())
    assert CODE not in caplog.text


def test_invalid_format_and_length_are_never_typed(tmp_path):
    telegram, clock, adb = FakeTelegram(), Clock(), FakeADB(otp_dump())
    handler = make_handler(
        adb, telegram, clock, tmp_path, timeout=1, reminders=(), min_length=6, max_length=6
    )
    for value in ("12ab", "1234", "1234567"):
        handler.submit_reply(TelegramReply(OWNER, value, message_id=5))
    outcome = handler.run(otp_dump())
    assert outcome.state is ChallengeState.TIMEOUT
    assert adb.typed == []
    assert all("digits only" in text for text in telegram.all_text()[-3:])


def test_redaction_deletes_and_edits_otp_message(tmp_path):
    telegram, clock = FakeTelegram(), Clock()
    handler = make_handler(
        FakeADB(otp_dump(), success_after=1), telegram, clock, tmp_path, timeout=5
    )
    handler.submit_reply(TelegramReply(OWNER, CODE, message_id=7))
    handler.run(otp_dump())
    assert (OWNER, 7) in telegram.deleted
    assert telegram.edits and telegram.edits[0]["message_id"] == 1
    assert all(CODE not in text for text in telegram.all_text())


def test_unrecognized_pauses_saves_evidence_and_waits(tmp_path, capsys):
    telegram, clock = FakeTelegram(), Clock()
    handler = make_handler(FakeADB(captcha_dump()), telegram, clock, tmp_path, timeout=5)
    handler.submit_reply(TelegramReply(OWNER, "/continue", message_id=11))
    outcome = handler.run(captcha_dump())
    assert handler.history[1] is ChallengeState.UNRECOGNIZED_PAUSED
    assert outcome.state is ChallengeState.DONE
    screenshot = tmp_path / "challenge.png"
    dump_file = tmp_path / "challenge_dump.json"
    assert screenshot.read_bytes() == b"png-bytes"
    assert "CAPTCHA" in dump_file.read_text(encoding="utf-8")
    assert CODE not in dump_file.read_text(encoding="utf-8")
    assert "Unrecognized" in capsys.readouterr().out
    assert any("Unrecognized" in text for text in telegram.all_text())


def test_unrecognized_cancel(tmp_path):
    telegram, clock = FakeTelegram(), Clock()
    handler = make_handler(FakeADB(captcha_dump()), telegram, clock, tmp_path, timeout=5)
    handler.submit_reply(TelegramReply(OWNER, "/cancel", message_id=12))
    assert handler.run(captcha_dump()).state is ChallengeState.CANCELLED


def test_run_clean_screen_noop():
    telegram = FakeTelegram()
    clock = Clock()
    handler = make_handler(FakeADB(UIDump(nodes=[visible_node(text="Home")])), telegram, clock, Path("/tmp"))
    outcome = handler.run(UIDump(nodes=[visible_node(text="Home")]))
    assert outcome.state is ChallengeState.DONE
    assert handler.history == [ChallengeState.DETECTED, ChallengeState.DONE]


def test_run_verify_you_handled(tmp_path):
    telegram, clock = FakeTelegram(), Clock()
    adb = FakeADB(verify_dump())
    handler = make_handler(adb, telegram, clock, tmp_path)
    outcome = handler.run(verify_dump())
    assert outcome.state is ChallengeState.DONE
    assert adb.taps == [(30, 25)]
    assert not telegram.photos
    assert not telegram.messages


def test_run_captcha_pauses(tmp_path):
    telegram, clock = FakeTelegram(), Clock()
    handler = make_handler(FakeADB(captcha_dump()), telegram, clock, tmp_path, timeout=5)
    # Advance clock past timeout so loop exits
    clock.advance(10)
    outcome = handler.run(captcha_dump())
    assert outcome.state is ChallengeState.TIMEOUT
    screenshot = tmp_path / "challenge.png"
    assert screenshot.exists()
