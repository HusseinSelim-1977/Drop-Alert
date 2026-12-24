from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from drop_alert.automation.base import Node, UIDump
from drop_alert.errors import DropAlertError, ErrorCode
from drop_alert.secrets import SecretBox
from drop_alert.store import Store
from drop_alert.workflow import Step, Workflow, WorkflowValidationError

OTP = "938471"
EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "workflow.example.json"


class FakeAdb:
    def __init__(self) -> None:
        self.actions: list[tuple] = []

    def tap(self, x: int, y: int) -> None:
        self.actions.append(("tap", x, y))

    def text(self, value: str) -> None:
        self.actions.append(("text", value))

    def type_secret(self, value: str) -> None:
        self.actions.append(("secret", value))

    def swipe(self, *args) -> None:
        self.actions.append(("swipe", *args))

    def press_back(self) -> None:
        self.actions.append(("back",))

    def clear_focused(self) -> None:
        self.actions.append(("clear",))


class FakeAutomation:
    def __init__(self, nodes: list[Node]) -> None:
        self.adb = FakeAdb()
        self.nodes = nodes
        self.dump_calls = 0

    def dump_ui(self) -> UIDump:
        self.dump_calls += 1
        return UIDump(nodes=list(self.nodes))


def node(role: str, bounds=(0, 0, 10, 10), password: bool = False) -> Node:
    return Node(resource_id=role, bounds=bounds, password=password)


def resolver(dump: UIDump, role: str, index: int | None = None) -> Node | None:
    matches = [item for item in dump.nodes if item.resource_id == role]
    return matches[index or 0] if matches else None


class FakeOtp:
    def __init__(self) -> None:
        self.calls = 0
        self.dump = None

    def run(self, dump):
        self.calls += 1
        self.dump = dump
        return SimpleNamespace(state="done")


@pytest.fixture
def secrets(tmp_path):
    store = Store(str(tmp_path / "db.sqlite3"))
    box = SecretBox(os.urandom(32))
    yield store, box, tmp_path / "db.sqlite3"
    store.close()


def test_save_load_roundtrip_and_schema_validation(tmp_path):
    workflow = Workflow("demo", "com.example.wallet")
    workflow.steps.extend(
        [
            workflow.build_step_from_command("login_button", "click"),
            workflow.build_step_from_command("amount_field", "type", value="10"),
            workflow.build_step_from_command("otp_field", "otp"),
            workflow.build_step_from_command("login_button", "tap", index=0),
            workflow.build_step_from_command("unused", "wait", value="0"),
        ]
    )
    path = tmp_path / "workflow.json"
    workflow.save(str(path))
    loaded = Workflow.load(str(path))
    assert loaded.to_dict() == workflow.to_dict()
    assert loaded.steps[0] == Step(type="click", role="login_button")
    assert loaded.steps[2].to_dict() == {"type": "await_otp_via_telegram", "role": "otp_field"}

    data = json.loads(path.read_text(encoding="utf-8"))
    data["schema_version"] = 2
    with pytest.raises(WorkflowValidationError):
        Workflow.from_mapping(data)
    with pytest.raises(WorkflowValidationError):
        Workflow.from_mapping(
            {
                "schema_version": 1,
                "app_id": "demo",
                "package": "com.example.wallet",
                "steps": [{"type": "click", "role": "com.example:id/login"}],
            }
        )
    with pytest.raises(WorkflowValidationError):
        Workflow.from_mapping(
            {
                "schema_version": 1,
                "app_id": "demo",
                "package": "com.example.wallet",
                "steps": [{"type": "click", "resource_id": "com.example:id/login"}],
            }
        )


def test_example_workflow_loads():
    workflow = Workflow.load(str(EXAMPLE))
    assert workflow.app_id == "demo"
    assert [step.type for step in workflow.steps].count("await_otp_via_telegram") == 1
    assert any(step.type == "click" and step.role == "login_button" for step in workflow.steps)


def test_duplicate_role_index_selects_the_requested_node():
    automation = FakeAutomation(
        [node("send_button", (100, 200, 110, 210)), node("send_button", (300, 400, 310, 410))]
    )
    workflow = Workflow("demo", "pkg", [Step(type="click", role="send_button", index=1)])
    workflow.run(automation, resolver)
    assert automation.adb.actions == [("tap", 305, 405)]


def test_edit_ops_keep_plain_terminal_output():
    workflow = Workflow(
        "demo",
        "pkg",
        [
            {"type": "click", "role": "login_button"},
            {"type": "type", "role": "password_field", "value": "{{password}}", "secret": True},
            {"type": "back"},
        ],
    )
    text = workflow.view()
    assert "login_button" in text
    assert "{{password}}" not in text
    assert "<html" not in text.lower()

    workflow.insert(1, {"type": "wait", "seconds": 0.5})
    assert [step.type for step in workflow.steps] == ["click", "wait", "type", "back"]
    workflow.replace(1, {"type": "swipe", "direction": "down"})
    assert workflow.steps[1].direction == "down"
    workflow.reorder(3, 0)
    assert [step.type for step in workflow.steps] == ["back", "click", "swipe", "type"]
    workflow.delete(0)
    assert [step.type for step in workflow.steps] == ["click", "swipe", "type"]
    with pytest.raises(IndexError):
        workflow.delete(9)


def test_encrypted_credentials_and_no_plaintext_in_workflow(tmp_path, secrets):
    store, box, db_path = secrets
    workflow = Workflow("demo", "pkg", store=store, secretbox=box)
    workflow.set_credentials("seller", "hunter2")
    assert b"hunter2" not in db_path.read_bytes()
    assert workflow.load_credentials() == {"username": "seller", "password": "hunter2"}

    step = workflow.build_step_from_command(
        "password_field", "type", value="new-secret-value", secret=True
    )
    assert step.value == "{{password}}"
    assert step.secret is True
    assert b"new-secret-value" not in db_path.read_bytes()
    assert workflow.load_credentials()["password"] == "new-secret-value"

    path = tmp_path / "workflow.json"
    workflow.save(str(path))
    assert "new-secret-value" not in path.read_text(encoding="utf-8")

    automation = FakeAutomation([node("password_field", password=True)])
    workflow.steps = [step]
    workflow.run(automation, resolver)
    assert ("secret", "new-secret-value") in automation.adb.actions
    assert ("text", "new-secret-value") not in automation.adb.actions


def test_otp_value_never_saved_or_logged(tmp_path, secrets, caplog):
    store, box, _ = secrets
    handler = FakeOtp()
    workflow = Workflow(
        "demo",
        "pkg",
        [
            {
                "type": "await_otp_via_telegram",
                "role": "otp_field",
                "submit_role": "otp_submit",
            }
        ],
        store=store,
        secretbox=box,
    )
    path = tmp_path / "workflow.json"
    workflow.save(str(path))
    assert OTP not in path.read_text(encoding="utf-8")

    automation = FakeAutomation([node("otp_field"), node("otp_submit", (20, 30, 40, 50))])
    with caplog.at_level(logging.INFO, logger="drop_alert.workflow.workflow"):
        workflow.run(automation, resolver, handler)
    # One pre-loop check and one OTP step check; no duplicate around the OTP step
    assert handler.calls == 2
    assert handler.dump is not None
    assert automation.adb.actions == []
    assert OTP not in caplog.text
    assert OTP not in workflow.view()


def test_proactive_challenge_check_passes_on_clean_screen():
    handler = FakeOtp()
    workflow = Workflow(
        "demo",
        "pkg",
        [Step(type="click", role="login_button")],
    )
    automation = FakeAutomation([node("login_button")])
    workflow.run(automation, resolver, handler)
    # Pre-loop check + post-step check
    assert handler.calls == 2
    assert automation.adb.actions == [("tap", 5, 5)]


def test_proactive_challenge_nonterminal_raises(tmp_path, secrets):
    store, box, _ = secrets

    class FailOtp:
        def run(self, dump):
            return SimpleNamespace(state="rejected")

    handler = FailOtp()
    workflow = Workflow(
        "demo",
        "pkg",
        [Step(type="click", role="login_button")],
        store=store,
        secretbox=box,
    )
    automation = FakeAutomation([node("login_button")])
    with pytest.raises(Exception) as exc_info:
        workflow.run(automation, resolver, handler)
    assert "challenge rejected" in str(exc_info.value)


def test_run_without_otp_handler_handles_clean_screen():
    """When otp_handler is None, clean screens (NONE) pass through."""
    workflow = Workflow(
        "demo",
        "pkg",
        [Step(type="click", role="login_button")],
    )
    automation = FakeAutomation([node("login_button")])
    workflow.run(automation, resolver, otp_handler=None)
    assert automation.adb.actions == [("tap", 5, 5)]


def test_run_without_otp_handler_handles_verify_you(tmp_path, secrets):
    """VERIFY_YOU + RESEND are handled by handle_non_otp (handled=True)."""
    store, box, _ = secrets
    verify_node = Node(
        text="Confirm it's you",
        bounds=(0, 0, 100, 50),
    )
    try_node = Node(
        text="Try another way",
        bounds=(0, 60, 100, 110),
        clickable=True,
    )
    automation = FakeAutomation([node("login_button"), verify_node, try_node])
    workflow = Workflow(
        "demo",
        "pkg",
        [Step(type="click", role="login_button")],
        store=store,
        secretbox=box,
    )
    workflow.run(automation, resolver, otp_handler=None)
    # handle_non_otp should have tapped "Try another way"
    assert ("tap", 50, 85) in automation.adb.actions


def test_run_without_otp_handler_raises_on_captcha(tmp_path, secrets):
    """CAPTCHA_LIKE and UNKNOWN raise APPLICATION_UI_CHANGED."""
    store, box, _ = secrets
    captcha_node = Node(
        text="Solve the CAPTCHA",
        bounds=(0, 0, 100, 50),
    )
    automation = FakeAutomation([node("login_button"), captcha_node])
    workflow = Workflow(
        "demo",
        "pkg",
        [Step(type="click", role="login_button")],
        store=store,
        secretbox=box,
    )
    with pytest.raises(Exception) as exc_info:
        workflow.run(automation, resolver, otp_handler=None)
    assert "challenge captcha_like" in str(exc_info.value)


def test_await_otp_without_handler_raises():
    """await_otp_via_telegram step requires otp_handler."""
    workflow = Workflow(
        "demo",
        "pkg",
        [Step(type="await_otp_via_telegram", role="otp_field")],
    )
    # Use a clean screen so _check_challenge() passes (NONE),
    # allowing execution to reach the step-level check.
    automation = FakeAutomation([node("login_button")])
    with pytest.raises(Exception) as exc_info:
        workflow.run(automation, resolver, otp_handler=None)
    assert "await_otp_via_telegram step requires otp_handler" in str(exc_info.value)


def test_single_dump_per_step_and_no_duplicate_otp_check():
    handler = FakeOtp()
    workflow = Workflow(
        "demo",
        "pkg",
        [
            Step(type="click", role="login_button"),
            Step(type="await_otp_via_telegram", role="otp_field"),
            Step(type="click", role="send_button"),
        ],
    )
    automation = FakeAutomation([node("login_button"), node("send_button")])
    workflow.run(automation, resolver, handler)
    # Initial dump + one refresh after each step, reused for role resolution.
    assert automation.dump_calls == 4
    # Pre-loop + two post-click checks + OTP step (no duplicate right after OTP).
    assert handler.calls == 4


def test_order_confirmation_clears_all_input_fields(caplog):
    order = SimpleNamespace(recipient_id="buyer-123", amount=10, app_id="demo")
    workflow = Workflow(
        "demo",
        "pkg",
        [
            Step(type="type", role="recipient_field", value="buyer-123"),
            Step(type="type", role="amount_field", value="10"),
            Step(type="type", role="note_field", value="gift"),
            Step(type="click", role="send_button"),
        ],
    )
    recipient = node("recipient_field", (0, 0, 10, 10))
    amount = node("amount_field", (0, 20, 10, 30))
    note = node("note_field", (0, 40, 10, 50))
    send = node("send_button", (0, 60, 10, 70))
    confirmation = Node(text="Recipient buyer-123 Amount 10")
    automation = FakeAutomation([recipient, amount, note, send, confirmation])

    with caplog.at_level(logging.INFO, logger="drop_alert.workflow.workflow"):
        workflow.run(automation, resolver, order=order)

    for field in (recipient, amount, note):
        assert automation.adb.actions.count(("tap", *field.center)) >= 2
    # Each typed field was focused and cleared at least once before and after the tap.
    assert automation.adb.actions.count(("clear",)) >= 6
    assert "buyer-123" not in caplog.text
    assert automation.dump_calls == 5

    # Order from the real dataclass uses buyer_user_id / token_amount / application_id.
    from drop_alert.models import Order

    real_order = Order(
        order_id="o1",
        application_id="demo",
        buyer_user_id="buyer-123",
        token_amount=10,
        confirmed=True,
    )
    workflow.run(automation, resolver, order=real_order)


@pytest.mark.parametrize(
    "order",
    [
        SimpleNamespace(recipient_id="other-user", amount=10, app_id="demo"),
        SimpleNamespace(recipient_id="buyer-123", amount=99, app_id="demo"),
        SimpleNamespace(recipient_id="buyer-123", amount=10, app_id="other"),
    ],
)
def test_order_mismatch_fails_safe(order):
    workflow = Workflow(
        "demo",
        "pkg",
        [
            Step(type="type", role="recipient_field", value="buyer-123"),
            Step(type="type", role="amount_field", value="10"),
            Step(type="click", role="send_button"),
        ],
    )
    recipient = node("recipient_field")
    amount = node("amount_field")
    send = node("send_button", (0, 60, 10, 70))
    automation = FakeAutomation(
        [recipient, amount, send, Node(text="Recipient buyer-123 Amount 10")]
    )
    with pytest.raises(DropAlertError) as exc_info:
        workflow.run(automation, resolver, order=order)
    assert exc_info.value.code in {ErrorCode.ORDER_INVALID, ErrorCode.DELIVERY_UNKNOWN}
    for field in (recipient, amount):
        assert automation.adb.actions.count(("tap", *field.center)) >= 2
    assert automation.adb.actions[-1] == ("clear",)


def _order_fixture(screen: list[Node], order=None):
    from drop_alert.models import Order

    if order is None:
        order = Order(
            order_id="o1",
            application_id="demo",
            buyer_user_id="buyer-123",
            token_amount=10,
            confirmed=True,
        )
    workflow = Workflow(
        "demo",
        "pkg",
        [
            Step(type="type", role="recipient_field", value="buyer-123"),
            Step(type="type", role="amount_field", value="10"),
            Step(type="type", role="note_field", value="gift"),
            Step(type="click", role="send_button"),
        ],
    )
    fields = (
        node("recipient_field", (0, 0, 10, 10)),
        node("amount_field", (0, 20, 10, 30)),
        node("note_field", (0, 40, 10, 50)),
    )
    send = node("send_button", (0, 60, 10, 70))
    automation = FakeAutomation([*fields, send, *screen])
    return workflow, automation, fields, order


@pytest.mark.parametrize(
    "screen",
    [[Node(text="Amount 10")], [Node(text="Recipient buyer-123")]],
    ids=["missing-recipient", "missing-amount"],
)
def test_order_final_screen_missing_fields_fails_safe_and_clears(screen, caplog):
    workflow, automation, fields, order = _order_fixture(screen)
    with caplog.at_level(logging.INFO, logger="drop_alert.workflow.workflow"), pytest.raises(
        DropAlertError
    ) as exc_info:
        workflow.run(automation, resolver, order=order)
    assert exc_info.value.code == ErrorCode.DELIVERY_UNKNOWN
    assert all(automation.adb.actions.count(("tap", *field.center)) >= 2 for field in fields)
    assert automation.adb.actions[-1] == ("clear",)
    assert "buyer-123" not in caplog.text


@pytest.mark.parametrize(
    "order",
    [
        {"recipient_id": "buyer-123", "amount": 10, "app_id": "demo", "confirmed": False},
        {"recipient_id": "buyer-123", "amount": 10, "app_id": "demo", "confirmed": 0},
        SimpleNamespace(recipient_id="buyer-123", amount=10, app_id="demo", confirmed=False),
    ],
    ids=["dict-false", "dict-zero", "object-false"],
)
def test_unconfirmed_order_fails_safe_and_clears(order):
    workflow, automation, fields, _ = _order_fixture(
        [Node(text="Recipient buyer-123 Amount 10")], order
    )
    with pytest.raises(DropAlertError) as exc_info:
        workflow.run(automation, resolver, order=order)
    assert exc_info.value.code == ErrorCode.DELIVERY_UNKNOWN
    assert all(automation.adb.actions.count(("tap", *field.center)) >= 2 for field in fields)


@pytest.mark.parametrize(
    "order",
    [
        {"recipient_id": "buyer-123", "amount": 10, "confirmed": True},
        {"recipient_id": "buyer-123", "amount": 10, "app_id": "other", "confirmed": True},
    ],
    ids=["missing-app-id", "wrong-app-id"],
)
def test_order_app_identity_required(order):
    workflow, automation, fields, _ = _order_fixture(
        [Node(text="Recipient buyer-123 Amount 10")], order
    )
    with pytest.raises(DropAlertError) as exc_info:
        workflow.run(automation, resolver, order=order)
    assert exc_info.value.code == ErrorCode.DELIVERY_UNKNOWN
    assert all(automation.adb.actions.count(("tap", *field.center)) >= 2 for field in fields)


@pytest.mark.parametrize(
    "order",
    [
        {"recipient_id": "buyer-123", "amount": 10, "app_id": "demo", "confirmed": True},
        SimpleNamespace(recipient_id="buyer-123", amount=10, app_id="demo", confirmed=True),
        None,
    ],
    ids=["dict", "object", "real-order"],
)
def test_order_exact_match_succeeds_and_clears(order, caplog):
    workflow, automation, fields, order = _order_fixture(
        [Node(text="Recipient buyer-123 Amount 10")], order
    )
    with caplog.at_level(logging.INFO, logger="drop_alert.workflow.workflow"):
        workflow.run(automation, resolver, order=order)
    assert all(automation.adb.actions.count(("tap", *field.center)) >= 2 for field in fields)
    assert automation.adb.actions[-1] == ("clear",)
    assert "buyer-123" not in caplog.text
