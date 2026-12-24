from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from drop_alert.automation.base import (
    ADB,
    ProfileAutomation,
    UIChanged,
    UIDump,
    load_profile,
    redact_text,
)
from drop_alert.errors import ErrorCode
from drop_alert.models import AppSpec, DeliveryStatus, Order

PROFILE = Path(__file__).parents[2] / "src" / "drop_alert" / "automation" / "profiles" / "example.json"


def xml(*nodes: str) -> str:
    return "<hierarchy rotation=\"0\">" + "".join(nodes) + "</hierarchy>"


def node(text="", rid="", desc="", clickable=True, bounds="[0,0][100,100]"):
    return (
        f'<node text="{text}" resource-id="{rid}" content-desc="{desc}" class="android.widget.Button" '
        f'package="com.example.tokens" clickable="{str(clickable).lower()}" enabled="true" bounds="{bounds}" />'
    )


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeADB(ADB):
    def __init__(self, dumps):
        self.dumps = list(dumps)
        self.taps = []
        self.typed = []
        self.shell_calls = []
        self.clears = 0
        self.dump_calls = 0

    def dump(self, timeout=12):
        self.dump_calls += 1
        if not self.dumps:
            raise AssertionError("no scripted dumps left")
        return UIDump.parse(self.dumps.pop(0) if len(self.dumps) > 1 else self.dumps[0])

    def tap(self, x, y):
        self.taps.append((x, y))

    def text(self, value):
        self.typed.append(value)

    def clear_focused(self):
        self.clears += 1

    def shell(self, *parts, timeout=10):
        self.shell_calls.append(parts)
        return ""


def run_legacy(dumps, order=None, **profile_overrides):
    profile = replace(load_profile(str(PROFILE)), **profile_overrides)
    adb = FakeADB(dumps)
    clock = FakeClock()
    app = AppSpec("demo", "Demo", "com.example.tokens", str(PROFILE))
    engine = ProfileAutomation(profile, adb, app, clock=clock, sleeper=clock.advance)
    return engine.run(order or Order("o1", "demo", "buyer", 12, True)), adb, clock


def test_ui_dump_parses_bounds_and_package():
    dump = UIDump.parse(xml(node("Send", "com.example.tokens:id/send")))
    assert dump.package == "com.example.tokens"
    assert dump.nodes[0].center == (50, 50)
    assert dump.find({"resource_id_suffix": ":id/send"}) is not None


def test_profile_runs_deterministic_transfer():
    dumps = [
        xml(node("Recipient", "com.example.tokens:id/recipient")),
        xml(node("Amount", "com.example.tokens:id/amount")),
        xml(node("Review", "com.example.tokens:id/review")),
        xml(node("Confirm", "com.example.tokens:id/confirm")),
        xml(node("Transfer successful", ""), node("buyer 12", ":id/history_row")),
    ]
    result, adb, clock = run_legacy(dumps)
    assert result.status == DeliveryStatus.DELIVERED
    assert adb.typed == ["buyer", "12"]
    assert clock.now == 0.0  # settled screens cause no blind sleeps
    assert adb.dump_calls == 5


def test_missing_confirm_stops_with_ui_changed():
    dumps = [
        xml(node("Recipient", "com.example.tokens:id/recipient")),
        xml(node("Amount", "com.example.tokens:id/amount")),
        xml(node("Review", "com.example.tokens:id/review")),
        xml(node("Unexpected screen", "")),
    ]
    with pytest.raises(UIChanged):
        run_legacy(dumps)


def test_change_on_wrong_package_is_rejected():
    profile = load_profile(str(PROFILE))
    wrong = UIDump([], package="com.other.app")
    from drop_alert.models import AppSpec

    class WrongADB(FakeADB):
        def dump(self, timeout=12):
            return wrong

    app = AppSpec("demo", "Demo", "com.example.tokens", str(PROFILE))
    with pytest.raises(UIChanged):
        ProfileAutomation(profile, WrongADB([]), app).run(Order("o1", "demo", "buyer", 12, True))


def test_redact_text_masks_sensitive_values():
    # Generated placeholder, not a real key: it only needs to look like an
    # opaque token long enough for the redaction pattern to catch it.
    example_token = "example-placeholder-token-value"
    text = (
        "OTP 123456 card 4111 1111 1111 1111 "
        f"balance 9876543210 key {example_token}"
    )
    out = redact_text(text)
    for secret in (
        "123456",
        "4111",
        "9876543210",
        example_token,
    ):
        assert secret not in out


def test_unknown_screen_text_is_redacted():
    unknown = xml(node("Account balance 9876543210 reference 123456", ""))
    dumps = [
        xml(node("Recipient", "com.example.tokens:id/recipient")),
        xml(node("Amount", "com.example.tokens:id/amount")),
        xml(node("Review", "com.example.tokens:id/review")),
        xml(node("Confirm", "com.example.tokens:id/confirm")),
        unknown,
    ]
    result, _, _ = run_legacy(dumps, result_timeout_seconds=0.1)
    assert result.status == DeliveryStatus.UNKNOWN
    assert "9876543210" not in result.detail
    assert "123456" not in result.detail


def test_generic_success_without_order_identity_needs_review():
    dumps = [
        xml(node("Recipient", "com.example.tokens:id/recipient")),
        xml(node("Amount", "com.example.tokens:id/amount")),
        xml(node("Review", "com.example.tokens:id/review")),
        xml(node("Confirm", "com.example.tokens:id/confirm")),
        xml(node("Transfer successful", "")),
    ]
    result, _, _ = run_legacy(dumps)
    assert result.status == DeliveryStatus.NEEDS_REVIEW
    assert result.error_code == int(ErrorCode.DELIVERY_UNKNOWN)


@pytest.mark.parametrize(
    "result_screen",
    [
        xml(node("Transfer successful", ""), node("other 12", ":id/history_row")),
        xml(node("Transfer successful", ""), node("buyer 99", ":id/history_row")),
        '<hierarchy rotation="0"><node text="Transfer successful" resource-id="" '
        'content-desc="" class="android.widget.TextView" package="com.other.app" '
        'clickable="false" enabled="true" bounds="[0,0][100,100]" /></hierarchy>',
    ],
)
def test_result_mismatch_or_wrong_app_fails_safe(result_screen):
    dumps = [
        xml(node("Recipient", "com.example.tokens:id/recipient")),
        xml(node("Amount", "com.example.tokens:id/amount")),
        xml(node("Review", "com.example.tokens:id/review")),
        xml(node("Confirm", "com.example.tokens:id/confirm")),
        result_screen,
    ]
    result, _, _ = run_legacy(dumps)
    assert result.status == DeliveryStatus.NEEDS_REVIEW


def test_transaction_fields_cleared_without_extra_dumps():
    dumps = [
        xml(node("Recipient", "com.example.tokens:id/recipient")),
        xml(node("Amount", "com.example.tokens:id/amount")),
        xml(node("Review", "com.example.tokens:id/review")),
        xml(node("Confirm", "com.example.tokens:id/confirm")),
        xml(
            node("Transfer successful", ""),
            node("buyer 12", ":id/history_row"),
            node("", "com.example.tokens:id/recipient"),
            node("", "com.example.tokens:id/amount"),
        ),
    ]
    result, adb, _ = run_legacy(dumps)
    assert result.status == DeliveryStatus.DELIVERED
    assert adb.dump_calls == 5
    assert len(adb.taps) == 6  # 2 typed + review + confirm + 2 clears
    assert adb.clears == 4  # 2 typed + 2 cleared


def screen_with_inputs(*content, recipient="", amount=""):
    return xml(
        *content,
        node(recipient, "com.example.tokens:id/recipient"),
        node(amount, "com.example.tokens:id/amount"),
    )


@pytest.mark.parametrize(
    "result_screen,expected_status",
    [
        # Generic success with retained typed inputs is not proof of the transfer.
        (
            screen_with_inputs(node("Payment completed", ""), recipient="buyer", amount="12"),
            DeliveryStatus.NEEDS_REVIEW,
        ),
        (screen_with_inputs(node("Success", "")), DeliveryStatus.NEEDS_REVIEW),
        (
            screen_with_inputs(node("Sent", ""), node("buyer 12", ":id/history_row")),
            DeliveryStatus.DELIVERED,
        ),
        (
            screen_with_inputs(node("Sent", ""), node("buyer 99", ":id/history_row")),
            DeliveryStatus.NEEDS_REVIEW,
        ),
        (
            screen_with_inputs(node("Sent", ""), node("other 12", ":id/history_row")),
            DeliveryStatus.NEEDS_REVIEW,
        ),
    ],
)
def test_success_screen_identity_and_input_clearing(result_screen, expected_status):
    dumps = [
        xml(node("Recipient", "com.example.tokens:id/recipient")),
        xml(node("Amount", "com.example.tokens:id/amount")),
        xml(node("Review", "com.example.tokens:id/review")),
        xml(node("Confirm", "com.example.tokens:id/confirm")),
        result_screen,
    ]
    result, adb, clock = run_legacy(dumps, success_texts=["Success", "Sent", "Payment completed"])
    assert result.status == expected_status
    assert adb.dump_calls == 5
    assert clock.now == 0.0  # no blind sleeps
    assert len(adb.taps) == 6  # 2 typed + review + confirm + 2 clears
    assert adb.clears == 4


def test_timeout_result_clears_inputs_without_extra_dumps():
    dumps = [
        xml(node("Recipient", "com.example.tokens:id/recipient")),
        xml(node("Amount", "com.example.tokens:id/amount")),
        xml(node("Review", "com.example.tokens:id/review")),
        xml(node("Confirm", "com.example.tokens:id/confirm")),
        xml(
            node("Loading", ""),
            node("", "com.example.tokens:id/recipient"),
            node("", "com.example.tokens:id/amount"),
        ),
    ]
    result, adb, clock = run_legacy(dumps, result_timeout_seconds=0.1)
    assert result.status == DeliveryStatus.UNKNOWN
    assert adb.dump_calls == 6
    assert adb.clears == 4
    assert clock.now == 0.2


def test_clear_focused_uses_single_shell_call():
    calls = []
    adb = ADB("serial", runner=lambda argv, timeout: (calls.append(argv) or (0, "", "")))
    adb.clear_focused()
    assert len(calls) == 1
    assert calls[0][:5] == ["adb", "-s", "serial", "shell", "input"]
    assert "KEYCODE_MOVE_END" in calls[0]
    assert calls[0].count("KEYCODE_DEL") >= 32
