from __future__ import annotations

from pathlib import Path

from drop_alert.automation.base import ADB, ProfileAutomation, UIDump, load_profile
from drop_alert.automation.transaction import DeliveryTransaction
from drop_alert.errors import ErrorCode
from drop_alert.models import AppSpec, DeliveryStatus, Order

EXAMPLE = Path(__file__).parents[2] / "config" / "example_ui_profile.json"


def node(text: str = "", rid: str = "", password: bool = False,
         bounds: str = "[0,0][100,100]") -> str:
    return (
        f'<node text="{text}" resource-id="{rid}" content-desc="" class="android.widget.EditText" '
        f'package="com.example.tokens" clickable="true" enabled="true" '
        f'password="{str(password).lower()}" bounds="{bounds}" />'
    )


def screen(*nodes: str) -> str:
    return '<hierarchy rotation="0">' + "".join(nodes) + "</hierarchy>"


def happy_dumps(balance="Balance 100", readback=("alice", "10"), after="Balance 90"):
    return [
        screen(node(balance, ":id/balance")),
        screen(node("Send", ":id/send")),
        screen(node("", ":id/recipient")),
        screen(node("", ":id/amount")),
        screen(node("Review", ":id/review")),
        screen(node(readback[0]), node(readback[1])),
        screen(node("Confirm", ":id/confirm", bounds="[0,900][100,1000]")),
        screen(
            node("Success", ":id/success"),
            node(after, ":id/balance"),
            node("alice 10", ":id/history_row"),
        ),
    ]


class FakeTxADB(ADB):
    def __init__(self, dumps):
        self.dumps = list(dumps)
        self.events = []
        self.texts = []
        self.secrets = []
        self.clears = 0

    def dump(self, timeout=12):
        if not self.dumps:
            raise AssertionError("no scripted dumps left")
        return UIDump.parse(self.dumps.pop(0) if len(self.dumps) > 1 else self.dumps[0])

    def tap(self, x, y):
        self.events.append(("tap", (x, y)))

    def text(self, value):
        self.texts.append(value)
        self.events.append(("text", value))

    def type_secret(self, value, timeout=30):
        self.secrets.append(value)

    def clear_focused(self):
        self.clears += 1

    def press_back(self):
        self.events.append(("back", None))

    def shell(self, *parts, timeout=10):
        return ""

    def swipe(self, x1, y1, x2, y2, duration_ms=300):
        pass


def engine(adb):
    profile = load_profile(str(EXAMPLE))
    app = AppSpec("example_ui", "Example", "com.example.tokens", "example_ui")
    return ProfileAutomation(profile, adb, app, sleeper=lambda _seconds: None)


def order(buyer="alice", amount=10):
    return Order("o1", "example_ui", buyer, amount, True)


def test_happy_path_delivers():
    adb = FakeTxADB(happy_dumps())
    result = DeliveryTransaction(engine(adb), order()).run()
    assert result.status == DeliveryStatus.DELIVERED
    assert "alice" in adb.texts and "10" in adb.texts


def test_journal_precedes_single_confirm_tap():
    adb = FakeTxADB(happy_dumps())

    def journal(state):
        adb.events.append(("journal", state))

    DeliveryTransaction(engine(adb), order(), journal=journal).run()
    journals = [i for i, (kind, value) in enumerate(adb.events) if kind == "journal"]
    confirms = [
        i for i, (kind, value) in enumerate(adb.events) if kind == "tap" and value == (50, 950)
    ]
    assert len(journals) == 1
    assert len(confirms) == 1
    assert journals[0] < confirms[0]


def test_recipient_mismatch_backs_out_before_confirm():
    adb = FakeTxADB(happy_dumps(readback=("bob", "10")))
    journaled: list[str] = []
    result = DeliveryTransaction(engine(adb), order(), journal=journaled.append).run()
    assert result.status == DeliveryStatus.FAILED
    assert result.error_code == int(ErrorCode.APPLICATION_UI_CHANGED)
    assert journaled == []
    assert ("tap", (50, 950)) not in adb.events


def test_insufficient_balance_fails_safe():
    adb = FakeTxADB(happy_dumps(balance="Balance 5"))
    journaled: list[str] = []
    result = DeliveryTransaction(engine(adb), order(), journal=journaled.append).run()
    assert result.status == DeliveryStatus.FAILED
    assert result.error_code == int(ErrorCode.INSUFFICIENT_BALANCE)
    assert journaled == []
    assert ("tap", (50, 950)) not in adb.events


def test_invalid_recipient_fails_without_ui():
    adb = FakeTxADB(happy_dumps())
    result = DeliveryTransaction(engine(adb), order(buyer="a")).run()
    assert result.status == DeliveryStatus.FAILED
    assert result.error_code == int(ErrorCode.BUYER_NOT_FOUND)
    assert adb.events == []


def test_success_screen_missing_needs_review():
    dumps = happy_dumps()
    dumps[-1] = screen(node("Balance 90", ":id/balance"), node("alice 10", ":id/history_row"))
    result = DeliveryTransaction(engine(FakeTxADB(dumps)), order()).run()
    assert result.status == DeliveryStatus.NEEDS_REVIEW


def test_balance_mismatch_needs_review():
    result = DeliveryTransaction(engine(FakeTxADB(happy_dumps(after="Balance 80"))), order()).run()
    assert result.status == DeliveryStatus.NEEDS_REVIEW
    assert result.error_code == int(ErrorCode.DELIVERY_FAILED)


def test_engine_run_delegates_send_flow():
    adb = FakeTxADB(happy_dumps())
    eng = engine(adb)
    journaled: list[str] = []
    eng.journal = journaled.append
    result = eng.run(order())
    assert result.status == DeliveryStatus.DELIVERED
    assert journaled == ["about_to_confirm"]
    assert adb.clears == 2  # typed recipient + amount, no extra field clears


def test_engine_run_rejects_result_with_wrong_recipient_or_amount():
    dumps = happy_dumps()
    dumps[-1] = screen(
        node("Success", ":id/success"),
        node("Balance 90", ":id/balance"),
        node("bob 10", ":id/history_row"),
    )
    assert engine(FakeTxADB(dumps)).run(order()).status == DeliveryStatus.NEEDS_REVIEW

    dumps = happy_dumps()
    dumps[-1] = screen(
        node("Success", ":id/success"),
        node("Balance 90", ":id/balance"),
        node("alice 99", ":id/history_row"),
    )
    assert engine(FakeTxADB(dumps)).run(order()).status == DeliveryStatus.NEEDS_REVIEW


def test_engine_run_clears_inputs_present_on_result_screen():
    dumps = happy_dumps()
    dumps[-1] = screen(
        node("Success", ":id/success"),
        node("Balance 90", ":id/balance"),
        node("alice 10", ":id/history_row"),
        node("", ":id/recipient"),
        node("", ":id/amount"),
    )
    adb = FakeTxADB(dumps)
    result = engine(adb).run(order())
    assert result.status == DeliveryStatus.DELIVERED
    assert adb.clears == 4  # 2 typed + 2 cleared
