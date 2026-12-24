from __future__ import annotations

import pytest

from drop_alert.automation.base import (
    ADB,
    AutomationError,
    AutomationProfile,
    ProfileAutomation,
    ScreenTimeout,
    UIDump,
)
from drop_alert.models import AppSpec


def xml(*nodes: str) -> str:
    return '<hierarchy rotation="0">' + "".join(nodes) + "</hierarchy>"


def node(
    text: str = "",
    rid: str = "",
    desc: str = "",
    clickable: bool = True,
    password: bool = False,
    focused: bool = False,
    bounds: str = "[0,0][100,100]",
) -> str:
    return (
        f'<node text="{text}" resource-id="{rid}" content-desc="{desc}" '
        f'class="android.widget.EditText" package="com.example.tokens" '
        f'clickable="{str(clickable).lower()}" enabled="true" '
        f'focused="{str(focused).lower()}" password="{str(password).lower()}" bounds="{bounds}" />'
    )


def make_profile(**overrides) -> AutomationProfile:
    data = {
        "profile_id": "demo",
        "version": "1",
        "package": "com.example.tokens",
        "transfer_entry": [{"resource_id_suffix": ":id/send"}],
        "user_field": [{"resource_id_suffix": ":id/recipient"}],
        "amount_field": [{"resource_id_suffix": ":id/amount"}],
        "review_button": [{"resource_id_suffix": ":id/review"}],
        "confirm_button": [{"resource_id_suffix": ":id/confirm"}],
        "success_texts": ["Transfer successful"],
        "failure_patterns": [],
        "challenge_keywords": ["otp"],
        "otp_field": [],
        "captcha_field": [],
        "challenge_submit": [],
    }
    data.update(overrides)
    return AutomationProfile.from_mapping(data)


class FakeUIADB(ADB):
    def __init__(self, dumps=()):
        self.dumps = list(dumps)
        self.last = None
        self.taps = []
        self.texts = []
        self.secrets = []
        self.shell_calls = []
        self.cleared = 0
        self.backs = 0
        self.swipes = []
        self.dump_calls = 0

    def dump(self, timeout=12):
        self.dump_calls += 1
        if self.dumps:
            self.last = UIDump.parse(self.dumps.pop(0))
        elif self.last is None:
            self.last = UIDump.parse(xml())
        return self.last

    def tap(self, x, y):
        self.taps.append((x, y))

    def text(self, value):
        self.texts.append(value)

    def type_secret(self, value, timeout=30):
        self.secrets.append(value)

    def clear_focused(self):
        self.cleared += 1

    def shell(self, *parts, timeout=10):
        self.shell_calls.append(parts)
        return ""

    def press_back(self):
        self.backs += 1

    def swipe(self, x1, y1, x2, y2, duration_ms=300):
        self.swipes.append((x1, y1, x2, y2))


def engine(profile=None, adb=None, app_id="demo"):
    profile = profile or make_profile()
    adb = adb or FakeUIADB()
    app = AppSpec(app_id, "Demo", "com.example.tokens", "demo")
    return ProfileAutomation(profile, adb, app, sleeper=lambda _seconds: None), adb


def test_dump_ui_parses_password_and_focused():
    adb = FakeUIADB([xml(node(rid=":id/pw", password=True, focused=True))])
    autom, _ = engine(adb=adb)
    dump = autom.dump_ui()
    target = dump.find({"password": True})
    assert target is not None and target.focused is True


def test_selector_supports_text_regex():
    dump = UIDump.parse(xml(node(text="Balance 1,234")))
    assert dump.find({"text_regex": r"balance\s+\d"}) is not None
    assert dump.find({"text_regex": r"^nothing$"}) is None


def test_screen_fingerprint_uses_required_and_forbidden():
    profile = make_profile(
        screens={
            "home": {
                "required": [{"resource_id_suffix": ":id/home"}],
                "forbidden": [{"resource_id_suffix": ":id/login"}],
            },
            "login": {"required": [{"resource_id_suffix": ":id/login"}], "sensitive": True},
        }
    )
    autom, adb = engine(profile=profile, adb=FakeUIADB([xml(node(rid=":id/home"))]))
    assert autom.screen_fingerprint() == "home"
    adb.dumps = [xml(node(rid=":id/home"), node(rid=":id/login"))]
    assert autom.screen_fingerprint() == "login"
    adb.dumps = [xml(node(text="random"))]
    assert autom.screen_fingerprint() == "UNKNOWN"


def test_wait_for_screen_polls_until_present():
    profile = make_profile(screens={"home": {"required": [{"resource_id_suffix": ":id/home"}]}})
    adb = FakeUIADB([xml(), xml(), xml(node(rid=":id/home"))])
    autom, _ = engine(profile=profile, adb=adb)
    assert autom.wait_for_screen("home", timeout=5) is not None


def test_wait_for_screen_times_out():
    profile = make_profile(screens={"home": {"required": [{"resource_id_suffix": ":id/home"}]}})
    autom, _ = engine(profile=profile, adb=FakeUIADB([xml()]))
    with pytest.raises(ScreenTimeout):
        autom.wait_for_screen("home", timeout=0)


def test_unknown_screen_dismisses_known_dialog():
    profile = make_profile(
        screens={"home": {"required": [{"resource_id_suffix": ":id/home"}]}},
        known_dialogs=[{"resource_id_suffix": ":id/ok"}],
    )
    adb = FakeUIADB([xml(node(rid=":id/ok")), xml(node(rid=":id/home"))])
    autom, _ = engine(profile=profile, adb=adb)
    autom.wait_for_screen("home", timeout=5)
    assert adb.taps


def test_tap_uses_runtime_node_center():
    adb = FakeUIADB([xml(node(rid=":id/btn", bounds="[10,20][30,40]"))])
    autom, _ = engine(adb=adb)
    autom.tap({"resource_id_suffix": ":id/btn"})
    assert adb.taps == [(20, 30)]


def test_type_text_plain_goes_through_input_text():
    adb = FakeUIADB([xml(node(rid=":id/recipient"))])
    autom, _ = engine(adb=adb)
    autom.type_text({"resource_id_suffix": ":id/recipient"}, "buyer1")
    assert adb.texts == ["buyer1"]
    assert adb.secrets == []


def test_secret_refused_into_non_password_field():
    adb = FakeUIADB([xml(node(rid=":id/name", password=False))])
    autom, _ = engine(adb=adb)
    with pytest.raises(AutomationError):
        autom.type_text({"resource_id_suffix": ":id/name"}, "hunter2", secret=True)
    assert adb.secrets == []


def test_secret_uses_type_secret_never_input_text_or_argv():
    adb = FakeUIADB([xml(node(rid=":id/pw", password=True))])
    autom, _ = engine(adb=adb)
    autom.type_text({"resource_id_suffix": ":id/pw"}, "hunter2", secret=True)
    assert adb.secrets == ["hunter2"]
    assert adb.texts == []
    assert all("hunter2" not in " ".join(parts) for parts in adb.shell_calls)


def test_clear_field_and_press_back():
    adb = FakeUIADB([xml(node(rid=":id/amount"))])
    autom, _ = engine(adb=adb)
    autom.clear_field({"resource_id_suffix": ":id/amount"})
    autom.press_back()
    assert adb.cleared >= 1
    assert adb.backs == 1


def test_swipe_until_finds_element():
    adb = FakeUIADB([xml(), xml(), xml(node(rid=":id/target"))])
    autom, _ = engine(adb=adb)
    found = autom.swipe_until({"resource_id_suffix": ":id/target"}, max_swipes=3)
    assert found is not None
    assert len(adb.swipes) == 2


def test_per_app_lock_is_shared():
    profile = make_profile()
    first, _ = engine(profile=profile, app_id="same")
    second, _ = engine(profile=profile, app_id="same")
    assert first._lock is second._lock


def test_wait_for_reuses_settled_dump_without_sleeping():
    adb = FakeUIADB([xml(node(rid=":id/recipient"), node(rid=":id/amount"))])
    autom, _ = engine(adb=adb)
    slept = []
    autom._sleep = slept.append
    dump = autom._wait_for(
        [{"resource_id_suffix": ":id/recipient"}, {"resource_id_suffix": ":id/amount"}]
    )
    assert dump is not None
    assert adb.dump_calls == 1
    assert slept == []
    found = autom._resolve({"resource_id_suffix": ":id/amount"}, dump=dump)
    assert found.resource_id == ":id/amount"
    assert adb.dump_calls == 1
