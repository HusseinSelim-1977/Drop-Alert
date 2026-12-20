from __future__ import annotations

import asyncio
import json
import sys
import time
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import drop_alert.telegram.client as client_module  # noqa: E402
from drop_alert.alerts import AlertService, transaction_text  # noqa: E402
from drop_alert.errors import ErrorCode, message  # noqa: E402
from drop_alert.models import (  # noqa: E402
    DeliveryResult,
    Order,
    Role,
    User,
)
from drop_alert.telegram import TelegramBot  # noqa: E402
from drop_alert.telegram.client import TelegramClient, TelegramError  # noqa: E402
from drop_alert.telegram.sync import TelegramOtpBridge  # noqa: E402


class FakeClient:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []
        self.deleted: list[tuple[int, int]] = []
        self.answered: list[dict[str, Any]] = []
        self.fail_delete = False

    async def send_message(self, chat_id, text, reply_markup=None, parse_mode=None):
        self.sent.append(
            {"chat_id": chat_id, "text": text, "reply_markup": reply_markup}
        )
        return {"message_id": len(self.sent)}

    async def edit_message(self, chat_id, message_id, text, reply_markup=None):
        self.edits.append(
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "reply_markup": reply_markup,
            }
        )
        return True

    async def answer_callback(self, callback_query_id, text=""):
        self.answered.append({"id": callback_query_id, "text": text})
        return True

    async def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))
        return not self.fail_delete

    async def send(self, text):
        self.sent.append({"chat_id": 0, "text": text, "reply_markup": None})
        return True

    async def get_updates(self, offset=None, timeout=25):
        return []

    def texts(self):
        return [entry["text"] for entry in self.sent] + [entry["text"] for entry in self.edits]


class FakeStore:
    def __init__(self) -> None:
        self.audit_calls: list[tuple[Any, str, str, str]] = []
        self.challenges = {
            42: {
                "id": 42,
                "app_id": "app1",
                "order_id": "order-1",
                "kind": "otp",
                "status": "pending",
                "expires_at": 0,
            }
        }

    def audit(self, actor, action, outcome, detail=""):
        self.audit_calls.append((actor, action, outcome, detail))

    def get_setting(self, key, default=""):
        return default

    def pending_challenges(self):
        return list(self.challenges.values())

    def get_challenge(self, challenge_id):
        return self.challenges.get(int(challenge_id))

    def app_states(self):
        return [
            {
                "name": "App One",
                "app_id": "app1",
                "paused": 0,
                "healthy": 1,
                "container_state": "running",
            }
        ]


class FakeLogin:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def login(self, app_id):
        self.calls.append(app_id)
        return "Login succeeded."


class FakeControl:
    def __init__(self) -> None:
        self.users = {1: Role.OWNER, 2: Role.ADMIN, 3: Role.VIEWER}
        self.store = FakeStore()
        self.settings = SimpleNamespace(
            owner_telegram_id=1,
            telegram_channel_id="",
            telegram_poll_timeout=1,
            apps={"app1": SimpleNamespace(name="App One")},
        )
        self.login = FakeLogin()
        self.pauses: list[tuple[Any, str, bool]] = []
        self.order_keys: list[tuple[Any, str, str]] = []
        self.credentials: list[tuple[Any, str, str, str]] = []
        self.challenge_answers: list[tuple[Any, int, str]] = []
        self.status_calls = 0
        self.alert_modes: list[tuple[Any, str]] = []
        self.login_calls: list[str] = []
        self.invite_result = "Invite accepted. You are now viewer."

    def user(self, tg_id):
        role = self.users.get(int(tg_id))
        return User(int(tg_id), role) if role else None

    def authorize(self, tg_id, minimum=Role.VIEWER):
        role = self.users.get(int(tg_id))
        order = {Role.VIEWER: 0, Role.ADMIN: 1, Role.OWNER: 2}
        return role is not None and order[role] >= order[minimum]

    def status(self):
        self.status_calls += 1
        return "status ok"

    def apps_text(self):
        return "app1 running"

    def transactions(self, status=None, app_id=None, error_code=None, order_id=None, limit=10):
        return "transaction list"

    def challenges_text(self):
        return "Challenge #42 for app1"

    def list_users(self):
        return "1 owner"

    def usage(self):
        return "usage ok"

    def session_state(self, app_id):
        return f"{app_id}: session=logged_in"

    def pause(self, actor, app_id, paused):
        self.pauses.append((actor, app_id, paused))
        return f"{app_id} is now {'paused' if paused else 'active'}."

    def store_order_key(self, actor, app_id, key):
        self.order_keys.append((actor, app_id, key))
        return "Order key updated."

    def store_credentials(self, actor, app_id, username, password):
        self.credentials.append((actor, app_id, username, password))
        return "Credentials stored."

    async def answer_challenge(self, actor, challenge_id, answer):
        self.challenge_answers.append((actor, challenge_id, answer))
        return "Challenge finished."

    def set_alert_mode(self, actor, mode):
        self.alert_modes.append((actor, mode))
        return f"Alerts now show {mode}."

    def logout(self, actor, app_id):
        return f"{app_id} logged out."

    def create_invite(self, actor, role, ttl_seconds=600):
        return "One-use invite code: abc"

    def redeem_invite(self, tg_id, code):
        return self.invite_result

    def add_user(self, actor, tg_id, role):
        return "Added user."

    def remove_user(self, actor, tg_id):
        return "Removed user."


def message_update(tg_id, text, message_id=1, chat_id=None):
    return {
        "update_id": 1,
        "message": {
            "message_id": message_id,
            "date": 0,
            "chat": {"id": int(chat_id if chat_id is not None else tg_id), "type": "private"},
            "from": {"id": int(tg_id), "is_bot": False, "first_name": "Tester"},
            "text": text,
        },
    }


def callback_update(tg_id, data, message_id=10, chat_id=None):
    return {
        "update_id": 2,
        "callback_query": {
            "id": "cb-1",
            "from": {"id": int(tg_id), "is_bot": False, "first_name": "Tester"},
            "message": {
                "message_id": message_id,
                "date": 0,
                "chat": {
                    "id": int(chat_id if chat_id is not None else tg_id),
                    "type": "private",
                },
            },
            "data": data,
        },
    }


def make_bot(maintenance=None):
    client = FakeClient()
    control = FakeControl()
    return TelegramBot(client, control, maintenance=maintenance), client, control


def test_unauthorized_user_is_ignored_and_audited():
    bot, client, control = make_bot()

    asyncio.run(bot.handle_update(message_update(999, "/status")))

    assert client.sent == []
    assert ("999", "unauthorized", "denied", "") in control.store.audit_calls


def test_viewer_cannot_pause():
    bot, client, control = make_bot()

    asyncio.run(bot.handle_update(message_update(3, "/pause app1")))

    assert control.pauses == []
    assert any("permission" in text.lower() for text in client.texts())


def test_owner_can_pause():
    bot, client, control = make_bot()

    asyncio.run(bot.handle_update(message_update(1, "/pause app1")))

    assert control.pauses == [(1, "app1", True)]
    assert any("paused" in text.lower() for text in client.texts())


def test_maintenance_requires_confirmation():
    calls = []

    async def maintenance(action):
        calls.append(action)
        return f"{action} done"

    bot, client, control = make_bot(maintenance)
    asyncio.run(bot.handle_update(callback_update(1, "restart")))

    assert calls == []
    assert any("Are you sure" in text for text in client.texts())

    confirm_data = None
    for entry in client.edits:
        markup = entry.get("reply_markup") or {}
        for row in markup.get("inline_keyboard", []):
            for button in row:
                if button.get("callback_data", "").startswith("confirm:restart:"):
                    confirm_data = button["callback_data"]
    assert confirm_data is not None

    asyncio.run(bot.handle_update(callback_update(1, confirm_data)))

    assert calls == ["restart"]


def test_rate_limit_blocks_after_twenty_commands():
    bot, client, control = make_bot()

    async def run_many():
        for index in range(21):
            await bot.handle_update(message_update(1, "/status", message_id=index + 1))

    asyncio.run(run_many())

    assert control.status_calls == 20
    assert any("too many" in text.lower() for text in client.texts())


def test_order_key_pending_deletes_message_and_does_not_retain_value():
    bot, client, control = make_bot()
    secret = "order-key-value-123456789"

    asyncio.run(bot.handle_update(message_update(1, "/orderkey app1", message_id=50)))
    asyncio.run(bot.handle_update(message_update(1, secret, message_id=51)))

    assert control.order_keys == [(1, "app1", secret)]
    assert (1, 51) in client.deleted
    assert bot._pending == {}
    assert all(secret not in text for text in client.texts())


def test_challenge_answer_calls_control_and_deletes_message():
    bot, client, control = make_bot()

    asyncio.run(bot.handle_update(callback_update(2, "challenge:42")))
    asyncio.run(bot.handle_update(message_update(2, "654321", message_id=77)))

    assert control.challenge_answers == [(2, 42, "654321")]
    assert (2, 77) in client.deleted
    assert bot._pending_challenge == {}
    assert all("654321" not in text for text in client.texts())


# -- additional coverage -------------------------------------------------


def _callback_data(client, prefix):
    found = []
    for entry in client.sent + client.edits:
        markup = entry.get("reply_markup") or {}
        for row in markup.get("inline_keyboard", []):
            for button in row:
                data = str(button.get("callback_data", ""))
                if data.startswith(prefix):
                    found.append(data)
    return found


def _button_labels(client):
    labels = []
    for entry in client.sent + client.edits:
        markup = entry.get("reply_markup") or {}
        for row in markup.get("inline_keyboard", []):
            for button in row:
                labels.append(button.get("text", ""))
    return labels


def test_help_menu_has_all_required_buttons():
    bot, client, _ = make_bot()

    asyncio.run(bot.handle_update(message_update(1, "/help")))

    labels = _button_labels(client)
    for required in [
        "Status",
        "Applications",
        "ORDER_API_KEY",
        "Transactions",
        "Security challenges",
        "Server",
        "Alert settings",
        "Users",
    ]:
        assert required in labels


def test_unauthorized_callback_is_ignored_and_audited():
    bot, client, control = make_bot()

    asyncio.run(bot.handle_update(callback_update(999, "status")))

    assert client.sent == [] and client.edits == []
    assert ("999", "unauthorized", "denied", "") in control.store.audit_calls


def test_invalid_invite_is_ignored_and_audited():
    bot, client, control = make_bot()
    control.invite_result = "That invite code is invalid, used, or expired."

    asyncio.run(bot.handle_update(message_update(999, "/start bad-code")))

    assert client.sent == []
    assert ("999", "unauthorized", "denied", "") in control.store.audit_calls


def test_repeated_invalid_commands_lock_out_user(monkeypatch):
    bot, client, control = make_bot()

    async def spam():
        for _ in range(5):
            await bot.handle_update(message_update(1, "/nonsense"))

    asyncio.run(spam())
    assert bot._lockout_until.get(1, 0.0) > 0.0

    asyncio.run(bot.handle_update(message_update(1, "/status")))
    assert control.status_calls == 0
    assert any("too many" in text.lower() for text in client.texts())

    import drop_alert.telegram.bot as bot_module

    future = 10**9
    monkeypatch.setattr(
        bot_module, "time", SimpleNamespace(monotonic=lambda: future, time=lambda: future)
    )
    asyncio.run(bot.handle_update(message_update(1, "/status")))
    assert control.status_calls == 1


@pytest.mark.parametrize(
    "tg_id,command",
    [
        (3, "/users"),
        (3, "/server"),
        (3, "/health"),
        (3, "/challenges"),
        (3, "/orderkey app1"),
        (3, "/mode all"),
        (3, "/session app1"),
        (2, "/users"),
        (2, "/mode all"),
        (2, "/password app1"),
    ],
)
def test_role_gates_for_sensitive_commands(tg_id, command):
    bot, client, control = make_bot()

    asyncio.run(bot.handle_update(message_update(tg_id, command)))

    assert any(
        "permission" in text.lower() or "only" in text.lower() for text in client.texts()
    )
    assert bot._pending == {}
    assert control.order_keys == [] and control.credentials == []
    assert control.alert_modes == []


def test_viewer_cannot_answer_challenge():
    bot, client, control = make_bot()

    asyncio.run(bot.handle_update(callback_update(3, "challenge:42")))

    assert 42 not in bot._pending_challenge
    assert any("only" in entry["text"].lower() for entry in client.answered)
    assert control.challenge_answers == []


def test_expired_challenge_cannot_be_selected():
    bot, client, control = make_bot()
    control.store.challenges[42]["expires_at"] = time.time() - 1

    asyncio.run(bot.handle_update(callback_update(2, "challenge:42")))

    assert 42 not in bot._pending_challenge
    assert any("expired" in entry["text"].lower() for entry in client.answered)


def test_challenge_answer_rechecks_role_before_submitting():
    bot, client, control = make_bot()
    asyncio.run(bot.handle_update(callback_update(2, "challenge:42")))
    control.users[2] = Role.VIEWER

    asyncio.run(bot.handle_update(message_update(2, "123456", message_id=88)))

    assert control.challenge_answers == []
    assert (2, 88) in client.deleted
    assert bot._pending_challenge == {}
    assert any("permission" in text.lower() for text in client.texts())


def test_order_key_menu_is_owner_gated_and_opens_app_picker():
    bot, client, control = make_bot()

    asyncio.run(bot.handle_update(callback_update(3, "orderkey")))
    assert any("only" in entry["text"].lower() for entry in client.answered)

    asyncio.run(bot.handle_update(callback_update(1, "orderkey")))
    assert any("choose an application" in entry["text"].lower() for entry in client.edits)
    assert "keyapp:app1" in _callback_data(client, "keyapp:")

    asyncio.run(bot.handle_update(callback_update(1, "keyapp:app1")))
    assert bot._pending[1].kind == "order_key"
    assert any("not end-to-end encrypted" in text for text in client.texts())


def test_credentials_flow_deletes_both_messages_and_warns():
    bot, client, control = make_bot()
    username = "seller-account"
    password = "s3cr3t-pass"

    asyncio.run(bot.handle_update(message_update(1, "/password app1", message_id=60)))
    assert any("not end-to-end encrypted" in text for text in client.texts())

    asyncio.run(bot.handle_update(message_update(1, username, message_id=61)))
    assert (1, 61) in client.deleted
    assert any("not end-to-end encrypted" in text for text in client.texts())

    asyncio.run(bot.handle_update(message_update(1, password, message_id=62)))
    assert (1, 62) in client.deleted
    assert control.credentials == [(1, "app1", username, password)]
    assert bot._pending == {}
    assert all(password not in text for text in client.texts())
    assert all(username not in text for text in client.texts())


def test_secret_submission_rechecks_owner_role():
    bot, client, control = make_bot()
    asyncio.run(bot.handle_update(message_update(1, "/orderkey app1", message_id=70)))
    control.users[1] = Role.ADMIN

    asyncio.run(bot.handle_update(message_update(1, "order-key-value-123456789", message_id=71)))

    assert control.order_keys == []
    assert (1, 71) in client.deleted
    assert bot._pending == {}
    assert any("permission" in text.lower() for text in client.texts())


def test_expired_secret_request_is_discarded():
    bot, client, control = make_bot()
    asyncio.run(bot.handle_update(message_update(1, "/orderkey app1", message_id=72)))
    bot._pending[1].created_at -= 1000.0

    asyncio.run(bot.handle_update(message_update(1, "order-key-value-123456789", message_id=73)))

    assert control.order_keys == []
    assert bot._pending == {}
    assert any("expired" in text.lower() for text in client.texts())


def test_secret_is_not_stored_when_deletion_fails():
    bot, client, control = make_bot()
    client.fail_delete = True
    asyncio.run(bot.handle_update(message_update(1, "/orderkey app1", message_id=74)))

    asyncio.run(bot.handle_update(message_update(1, "order-key-value-123456789", message_id=75)))

    assert control.order_keys == []
    assert bot._pending == {}
    assert any("could not delete" in text.lower() for text in client.texts())


def test_dangerous_confirmation_is_bound_to_user_chat_and_expiry():
    calls = []

    async def maintenance(action):
        calls.append(action)
        return f"{action} done"

    bot, client, control = make_bot(maintenance)
    asyncio.run(bot.handle_update(callback_update(1, "restart", message_id=10, chat_id=1)))
    confirm = _callback_data(client, "confirm:restart:")[-1]

    asyncio.run(bot.handle_update(callback_update(1, confirm, message_id=10, chat_id=55)))
    assert calls == []

    asyncio.run(bot.handle_update(callback_update(1, "restart", message_id=10, chat_id=1)))
    confirm = _callback_data(client, "confirm:restart:")[-1]
    nonce = confirm.split(":", 2)[2]
    bot._confirmations[nonce].expires_at = 0.0
    asyncio.run(bot.handle_update(callback_update(1, confirm, message_id=10, chat_id=1)))
    assert calls == []


def test_confirmation_cannot_be_cancelled_by_another_user():
    bot, client, control = make_bot()
    asyncio.run(bot.handle_update(callback_update(1, "restart", message_id=10, chat_id=1)))
    cancel = _callback_data(client, "cancel:")[-1]

    asyncio.run(bot.handle_update(callback_update(2, cancel, message_id=10, chat_id=1)))
    assert any("not valid" in entry["text"].lower() for entry in client.answered)

    asyncio.run(bot.handle_update(callback_update(1, cancel, message_id=10, chat_id=1)))
    assert any("cancelled" in entry["text"].lower() for entry in client.answered)


class FakeAlertStore:
    def __init__(self):
        self.rows = []
        self.sent_ids = []
        self.attempts = []
        self.audits = []

    def get_setting(self, key, default=""):
        return default

    def enqueue_alert(self, payload):
        row = {"id": len(self.rows) + 1, "payload": json.dumps(payload)}
        self.rows.append(row)
        return row["id"]

    def pending_alerts(self, limit=20):
        return [row for row in self.rows if row["id"] not in self.sent_ids][:limit]

    def mark_alert_sent(self, alert_id):
        self.sent_ids.append(alert_id)

    def mark_alert_attempt(self, alert_id):
        self.attempts.append(alert_id)

    def audit(self, *args):
        self.audits.append(args)


class FakeNotifier:
    def __init__(self):
        self.ok = False
        self.messages = []

    async def send(self, text):
        self.messages.append(text)
        return self.ok


def test_alert_is_queued_when_telegram_is_down_and_flushed_later():
    store = FakeAlertStore()
    notifier = FakeNotifier()
    service = AlertService(store, notifier)
    order = Order("order-1", "app1", "buyer-PII-9876", 5, True)

    queued = asyncio.run(service.transaction(order, DeliveryResult.delivered(), "App"))

    assert queued is False
    payload = json.loads(store.rows[0]["payload"])
    assert f"Error {int(ErrorCode.TELEGRAM_UNREACHABLE)}" in payload["text"]
    assert "buyer-PII-9876" not in payload["text"]
    assert "****9876" in payload["text"]

    notifier.ok = True
    assert asyncio.run(service.flush()) == 1
    assert store.sent_ids == [1]
    assert store.pending_alerts() == []


def test_failed_alert_never_contains_raw_detail_or_otp():
    order = Order("order-2", "app1", "buyer-PII-9876", 5, True)
    result = DeliveryResult.failed(ErrorCode.OTP_REQUIRED, "otp=123456 / answer=999999")

    text = transaction_text(order, result, "App")

    assert message(ErrorCode.OTP_REQUIRED) in text
    assert "123456" not in text
    assert "999999" not in text
    assert "buyer-PII-9876" not in text


def test_transaction_amount_is_not_redacted():
    order = Order("order-3", "app1", "buyer-1111", 123456, True)

    text = transaction_text(order, DeliveryResult.delivered(), "App")

    assert "123456" in text
    assert "****1111" in text


def test_system_alert_redacts_secret_looking_text():
    store = FakeAlertStore()
    notifier = FakeNotifier()
    service = AlertService(store, notifier)

    asyncio.run(service.system("password=hunter2 otp=123456", "security"))

    payload = json.loads(store.rows[0]["payload"])
    assert "hunter2" not in payload["text"]
    assert "123456" not in payload["text"]


def test_alert_queue_survives_notifier_exception():
    store = FakeAlertStore()
    notifier = FakeNotifier()
    notifier.send = _raising_send  # type: ignore[method-assign]
    service = AlertService(store, notifier)

    sent = asyncio.run(service.system("system test", "crash"))

    assert sent is False
    assert len(store.rows) == 1
    assert ("system", "alert", "queued", "crash") in store.audits


async def _raising_send(text):
    raise RuntimeError("telegram down")


class _Response:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_client_errors_and_repr_never_include_token(monkeypatch):
    token = "123456:AAH-secret-token"
    seen = {}

    def fake_urlopen(request, timeout=0):
        seen["url"] = request.full_url
        body = json.dumps({"ok": False, "description": f"bad request {token}"})
        return _Response(body.encode())

    monkeypatch.setattr(client_module.urllib.request, "urlopen", fake_urlopen)

    with pytest.raises(TelegramError) as info:
        asyncio.run(TelegramClient(token).call("getMe"))

    assert token not in str(info.value)
    assert token not in repr(TelegramClient(token))
    assert urllib.parse.quote(token, safe="") in seen["url"]


def test_bot_routes_active_otp_replies_to_handler():
    bot, client, _ = make_bot()

    class Handler:
        owner_chat_id = 1
        active = True

        def __init__(self) -> None:
            self.replies = []

        def submit_reply(self, reply):
            self.replies.append(reply)

    handler = Handler()
    bot.set_otp_handler(handler)
    asyncio.run(bot.handle_update(message_update(1, "938471", message_id=7)))
    assert len(handler.replies) == 1
    assert handler.replies[0].text == "938471"
    assert handler.replies[0].message_id == 7
    assert client.sent == []


def test_otp_bridge_only_forwards_owner_messages():
    class Handler:
        owner_chat_id = 1
        active = True

        def __init__(self) -> None:
            self.replies = []

        def submit_reply(self, reply):
            self.replies.append(reply)

    handler = Handler()
    bridge = TelegramOtpBridge(FakeClient())
    bridge.attach(handler)
    bridge._submit(message_update(1, "1234")["message"])
    bridge._submit(message_update(999, "5678")["message"])
    assert [reply.text for reply in handler.replies] == ["1234"]


def test_client_send_photo_uploads_without_exposing_token(monkeypatch, tmp_path: Path) -> None:
    photo = tmp_path / "challenge.png"
    photo.write_bytes(b"png-bytes")
    seen = {}

    def fake_urlopen(request, timeout=0):
        seen["url"] = request.full_url
        seen["data"] = request.data
        return _Response(json.dumps({"ok": True, "result": {"message_id": 9}}).encode())

    monkeypatch.setattr(client_module.urllib.request, "urlopen", fake_urlopen)
    token = "123456:AAH-secret-token"
    result = asyncio.run(TelegramClient(token).send_photo(1, str(photo), "OTP screenshot"))
    assert result["message_id"] == 9
    assert "sendPhoto" in seen["url"]
    assert b"png-bytes" in seen["data"]
    assert token not in seen["url"]
