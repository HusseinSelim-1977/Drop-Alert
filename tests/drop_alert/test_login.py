from __future__ import annotations

import pytest

from drop_alert.automation.base import (
    ADB,
    AutomationError,
    AutomationProfile,
    ChallengeRequired,
    ProfileAutomation,
    UIDump,
)
from drop_alert.errors import ErrorCode
from drop_alert.models import AppSpec, ChallengeKind

APP = AppSpec("demo", "Demo", "com.example.tokens", "demo")


def xml(*nodes: str) -> str:
    return '<hierarchy rotation="0">' + "".join(nodes) + "</hierarchy>"


def node(text: str = "", rid: str = "", password: bool = False, bounds: str = "[0,0][100,100]") -> str:
    return (
        f'<node text="{text}" resource-id="{rid}" content-desc="" class="android.widget.EditText" '
        f'package="com.example.tokens" clickable="true" enabled="true" focusable="true" '
        f'password="{str(password).lower()}" bounds="{bounds}" />'
    )


def login_dict(**overrides):
    data = {
        "username": [{"resource_id": "com.example.tokens:id/username"}],
        "password": [{"resource_id": "com.example.tokens:id/password"}],
        "submit": [{"resource_id": "com.example.tokens:id/login_button"}],
        "success_texts": ["Home"],
        "invalid_texts": ["Invalid username or password"],
        "otp_field": [],
    }
    data.update(overrides)
    return data


def make_profile(**overrides) -> AutomationProfile:
    data = {
        "profile_id": "demo",
        "version": "1",
        "package": "com.example.tokens",
        "transfer_entry": [{"resource_id_suffix": ":id/send"}],
        "user_field": [{"resource_id": "com.example.tokens:id/recipient"}],
        "amount_field": [{"resource_id": "com.example.tokens:id/amount"}],
        "review_button": [{"resource_id_suffix": ":id/review"}],
        "confirm_button": [{"resource_id_suffix": ":id/confirm"}],
        "success_texts": ["Transfer successful"],
        "failure_patterns": [],
        "challenge_keywords": ["otp"],
        "otp_field": [],
        "captcha_field": [],
        "challenge_submit": [],
        "login": login_dict(),
    }
    data.update(overrides)
    return AutomationProfile.from_mapping(data)


class FakeLoginADB(ADB):
    def __init__(self, dumps):
        self.dumps = list(dumps)
        self.taps = []
        self.typed = []
        self.secrets = []
        self.shell_calls = []

    def dump(self, timeout=12):
        return UIDump.parse(self.dumps.pop(0) if len(self.dumps) > 1 else self.dumps[0])

    def tap(self, x, y):
        self.taps.append((x, y))

    def text(self, value):
        self.typed.append(value)

    def type_secret(self, value, timeout=30):
        self.secrets.append(value)

    def clear_focused(self):
        pass

    def shell(self, *parts, timeout=10):
        self.shell_calls.append(parts)
        return ""


def engine(profile, adb) -> ProfileAutomation:
    return ProfileAutomation(profile, adb, APP, sleeper=lambda _seconds: None)


def test_already_logged_in_skips_credentials():
    adb = FakeLoginADB([xml(node("Home", "com.example.tokens:id/home"))])
    profile = make_profile(logged_in_check=[{"resource_id": "com.example.tokens:id/home"}])
    assert engine(profile, adb).login("demo_user", "s3cret") is True
    assert adb.typed == []
    assert adb.secrets == []


def test_normal_login_types_username_and_secret():
    adb = FakeLoginADB(
        [
            xml(node("Sign in", "com.example.tokens:id/login_screen")),
            xml(node("", "com.example.tokens:id/username")),
            xml(node("", "com.example.tokens:id/password", password=True)),
            xml(node("Login", "com.example.tokens:id/login_button")),
            xml(node("Home", "")),
        ]
    )
    assert engine(make_profile(), adb).login("demo_user", "s3cret") is True
    assert adb.typed == ["demo_user"]
    assert adb.secrets == ["s3cret"]
    assert "s3cret" not in adb.typed
    assert all("s3cret" not in " ".join(call) for call in adb.shell_calls)


def test_otp_challenge_raises():
    adb = FakeLoginADB(
        [
            xml(node("Sign in", "com.example.tokens:id/login_screen")),
            xml(node("", "com.example.tokens:id/username")),
            xml(node("", "com.example.tokens:id/password", password=True)),
            xml(node("Login", "com.example.tokens:id/login_button")),
            xml(node("Enter code", "com.example.tokens:id/otp")),
        ]
    )
    profile = make_profile(login=login_dict(otp_field=[{"resource_id": "com.example.tokens:id/otp"}]))
    with pytest.raises(ChallengeRequired) as info:
        engine(profile, adb).login("demo_user", "s3cret")
    assert info.value.request.kind == ChallengeKind.OTP


def test_wrong_password_raises_invalid_credentials():
    adb = FakeLoginADB(
        [
            xml(node("Sign in", "com.example.tokens:id/login_screen")),
            xml(node("", "com.example.tokens:id/username")),
            xml(node("", "com.example.tokens:id/password", password=True)),
            xml(node("Login", "com.example.tokens:id/login_button")),
            xml(node("Invalid username or password", "")),
        ]
    )
    with pytest.raises(AutomationError) as info:
        engine(make_profile(), adb).login("demo_user", "s3cret")
    assert info.value.code == ErrorCode.INVALID_CREDENTIALS


def test_secret_refused_into_non_password_field():
    adb = FakeLoginADB(
        [
            xml(node("Sign in", "com.example.tokens:id/login_screen")),
            xml(node("", "com.example.tokens:id/username")),
            xml(node("", "com.example.tokens:id/password", password=False)),
        ]
    )
    with pytest.raises(AutomationError) as info:
        engine(make_profile(), adb).login("demo_user", "s3cret")
    assert info.value.code == ErrorCode.APPLICATION_UI_CHANGED
    assert adb.secrets == []
