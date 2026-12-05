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
from drop_alert.models import AppSpec, DeliveryStatus, Order

PROFILE = Path(__file__).parents[2] / "src" / "drop_alert" / "automation" / "profiles" / "example.json"


def xml(*nodes: str) -> str:
    return "<hierarchy rotation=\"0\">" + "".join(nodes) + "</hierarchy>"


def node(text="", rid="", desc="", clickable=True, bounds="[0,0][100,100]"):
    return (
        f'<node text="{text}" resource-id="{rid}" content-desc="{desc}" class="android.widget.Button" '
        f'package="com.example.tokens" clickable="{str(clickable).lower()}" enabled="true" bounds="{bounds}" />'
    )


class FakeADB(ADB):
    def __init__(self, dumps):
        self.dumps = list(dumps)
        self.taps = []
        self.typed = []
        self.shell_calls = []

    def dump(self, timeout=12):
        return UIDump.parse(self.dumps.pop(0))

    def tap(self, x, y):
        self.taps.append((x, y))

    def text(self, value):
        self.typed.append(value)

    def clear_focused(self):
        pass

    def shell(self, *parts, timeout=10):
        self.shell_calls.append(parts)
        return ""


def test_ui_dump_parses_bounds_and_package():
    dump = UIDump.parse(xml(node("Send", "com.example.tokens:id/send")))
    assert dump.package == "com.example.tokens"
    assert dump.nodes[0].center == (50, 50)
    assert dump.find({"resource_id_suffix": ":id/send"}) is not None


def test_profile_runs_deterministic_transfer():
    profile = load_profile(str(PROFILE))
    dumps = [
        xml(node("Recipient", "com.example.tokens:id/recipient")),
        xml(node("Recipient", "com.example.tokens:id/recipient")),
        xml(node("Amount", "com.example.tokens:id/amount")),
        xml(node("Review", "com.example.tokens:id/review")),
        xml(node("Confirm", "com.example.tokens:id/confirm")),
        xml(node("Transfer successful", "")),
    ]
    adb = FakeADB(dumps)
    from drop_alert.models import AppSpec

    app = AppSpec("demo", "Demo", "com.example.tokens", str(PROFILE))
    result = ProfileAutomation(profile, adb, app).run(Order("o1", "demo", "buyer", 12, True))
    assert result.status == DeliveryStatus.DELIVERED
    assert adb.typed == ["buyer", "12"]


def test_missing_confirm_stops_with_ui_changed():
    profile = load_profile(str(PROFILE))
    dumps = [
        xml(node("Recipient", "com.example.tokens:id/recipient")),
        xml(node("Recipient", "com.example.tokens:id/recipient")),
        xml(node("Amount", "com.example.tokens:id/amount")),
        xml(node("Review", "com.example.tokens:id/review")),
        xml(node("Unexpected screen", "")),
    ]
    from drop_alert.models import AppSpec

    app = AppSpec("demo", "Demo", "com.example.tokens", str(PROFILE))
    with pytest.raises(UIChanged):
        ProfileAutomation(profile, FakeADB(dumps), app).run(Order("o1", "demo", "buyer", 12, True))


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
    profile = replace(load_profile(str(PROFILE)), result_timeout_seconds=0.1)
    unknown = xml(node("Account balance 9876543210 reference 123456", ""))
    dumps = [
        xml(node("Recipient", "com.example.tokens:id/recipient")),
        xml(node("Recipient", "com.example.tokens:id/recipient")),
        xml(node("Amount", "com.example.tokens:id/amount")),
        xml(node("Review", "com.example.tokens:id/review")),
        xml(node("Confirm", "com.example.tokens:id/confirm")),
        unknown,
        unknown,
    ]
    app = AppSpec("demo", "Demo", "com.example.tokens", str(PROFILE))
    result = ProfileAutomation(profile, FakeADB(dumps), app).run(
        Order("o1", "demo", "buyer", 12, True)
    )
    assert result.status == DeliveryStatus.UNKNOWN
    assert "9876543210" not in result.detail
    assert "123456" not in result.detail
