"""Telegram control bot built on outbound long polling only.

The bot keeps all transient state (pending secret entry, challenge answers and
confirmation tokens) in memory.  It never writes a secret to a Telegram message
and never logs message contents.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from drop_alert.models import Role

from .client import TelegramClient
from .otp import TelegramReply

LOG = logging.getLogger(__name__)

DANGEROUS_ACTIONS = {"restart", "rollback", "uninstall"}
MAX_CALLBACK_BYTES = 64
CONFIRM_TTL = 120.0
SECRET_TTL = 300.0
MAX_COMMANDS = 20
COMMAND_WINDOW = 60.0
MAX_INVALID = 5
INVALID_WINDOW = 300.0
LOCKOUT_SECONDS = 600.0
MAX_TEXT = 3900


@dataclass
class _PendingSecret:
    kind: str
    app_id: str
    username: str = ""
    created_at: float = field(default_factory=time.monotonic)


@dataclass
class _Confirmation:
    tg_id: int
    chat_id: int
    action: str
    expires_at: float


def _button(text: str, data: str) -> dict | None:
    encoded = data.encode("utf-8")
    if len(encoded) > MAX_CALLBACK_BYTES:
        return None
    return {"text": text, "callback_data": data}


def _keyboard(rows: list[list[dict | None]]) -> dict:
    return {
        "inline_keyboard": [
            [button for button in row if button is not None]
            for row in rows
            if any(button is not None for button in row)
        ]
    }


class TelegramBot:
    def __init__(
        self,
        client: TelegramClient,
        control: Any,
        maintenance: Callable[[str], Awaitable[str]] | None = None,
    ) -> None:
        self.client = client
        self.control = control
        self.maintenance = maintenance
        self._pending: dict[int, _PendingSecret] = {}
        self._pending_challenge: dict[int, int] = {}
        self._confirmations: dict[str, _Confirmation] = {}
        self._command_times: dict[int, list[float]] = {}
        self._invalid_times: dict[int, list[float]] = {}
        self._lockout_until: dict[int, float] = {}
        self._limited_notice: dict[int, float] = {}
        self._otp_handler: Any | None = None

    # -- public API ---------------------------------------------------
    def set_otp_handler(self, handler: Any | None) -> None:
        self._otp_handler = handler

    async def run(self, stop_event: asyncio.Event) -> None:
        self._bootstrap_owner()
        offset: int | None = None
        backoff = 1.0
        while not stop_event.is_set():
            poll_timeout = self._poll_timeout()
            try:
                updates = await self._poll_updates(stop_event, offset, poll_timeout)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - do not log URL or payload
                LOG.warning("Telegram polling failed")
                await self._wait(stop_event, backoff)
                backoff = min(backoff * 2, 60.0)
                continue
            backoff = 1.0
            for update in updates:
                if stop_event.is_set():
                    return
                update_id = update.get("update_id")
                if isinstance(update_id, int) and not isinstance(update_id, bool):
                    offset = update_id + 1
                try:
                    await self.handle_update(update)
                except Exception:  # noqa: BLE001
                    LOG.warning("Telegram update handling failed")

    async def _poll_updates(
        self, stop_event: asyncio.Event, offset: int | None, poll_timeout: int
    ) -> list[dict]:
        poll_task = asyncio.create_task(
            self.client.get_updates(offset=offset, timeout=poll_timeout)
        )
        stop_task = asyncio.create_task(stop_event.wait())
        try:
            done, pending = await asyncio.wait(
                {poll_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if stop_event.is_set() and poll_task not in done:
                return []
            return await poll_task
        except BaseException:
            for task in (poll_task, stop_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(poll_task, stop_task, return_exceptions=True)
            raise

    async def handle_update(self, update: dict) -> None:
        if not isinstance(update, dict):
            return
        message = update.get("message")
        if isinstance(message, dict):
            await self._on_message(message)
            return
        callback = update.get("callback_query")
        if isinstance(callback, dict):
            await self._on_callback(callback)

    async def notify(self, text: str) -> bool:
        try:
            return bool(await self.client.send(text))
        except Exception:  # noqa: BLE001
            LOG.warning("Telegram notification failed")
            return False

    # -- helpers ------------------------------------------------------
    def _poll_timeout(self) -> int:
        value = getattr(self.control.settings, "telegram_poll_timeout", 25)
        try:
            return max(1, int(value))
        except (TypeError, ValueError):
            return 25

    def _bootstrap_owner(self) -> None:
        owner = getattr(self.control.settings, "owner_telegram_id", 0)
        if not owner:
            return
        try:
            self.control.bootstrap_owner(int(owner))
        except Exception:  # noqa: BLE001
            LOG.warning("Owner bootstrap failed")

    async def _wait(self, stop_event: asyncio.Event, seconds: float) -> None:
        with contextlib.suppress(asyncio.TimeoutError):  # noqa: UP041 - Python 3.9
            await asyncio.wait_for(stop_event.wait(), timeout=seconds)

    def _audit(self, tg_id: int, action: str, outcome: str, detail: str = "") -> None:
        try:
            self.control.store.audit(str(tg_id), action, outcome, detail)
        except Exception:  # noqa: BLE001
            LOG.warning("Audit write failed")

    def _apps(self) -> dict[str, Any]:
        value = getattr(self.control.settings, "apps", {})
        return value if isinstance(value, dict) else {}

    def _app_name(self, app_id: str) -> str:
        app = self._apps().get(app_id)
        name = getattr(app, "name", "") if app is not None else ""
        return str(name or app_id)

    def _allowed(self, tg_id: int, minimum: Role = Role.VIEWER) -> bool:
        try:
            return bool(self.control.authorize(tg_id, minimum))
        except Exception:  # noqa: BLE001
            return False

    async def _need(self, tg_id: int, chat_id: int, minimum: Role) -> bool:
        if self._allowed(tg_id, minimum):
            return True
        self._audit(tg_id, "authorization", "denied", minimum.value)
        await self._reply(chat_id, "You do not have permission to do that.")
        return False

    async def _callback_role(self, tg_id: int, minimum: Role) -> bool:
        if self._allowed(tg_id, minimum):
            return True
        self._audit(tg_id, "authorization", "denied", minimum.value)
        return False

    def _rate_limited(self, tg_id: int) -> bool:
        now = time.monotonic()
        if self._lockout_until.get(tg_id, 0.0) > now:
            return True
        times = [stamp for stamp in self._command_times.get(tg_id, []) if now - stamp < COMMAND_WINDOW]
        self._command_times[tg_id] = times
        if len(times) >= MAX_COMMANDS:
            return True
        times.append(now)
        return False

    def _limited_message(self, tg_id: int) -> bool:
        now = time.monotonic()
        last = self._limited_notice.get(tg_id, 0.0)
        if now - last < COMMAND_WINDOW:
            return False
        self._limited_notice[tg_id] = now
        return True

    def _record_invalid(self, tg_id: int) -> None:
        now = time.monotonic()
        times = [stamp for stamp in self._invalid_times.get(tg_id, []) if now - stamp < INVALID_WINDOW]
        times.append(now)
        self._invalid_times[tg_id] = times
        if len(times) >= MAX_INVALID:
            self._lockout_until[tg_id] = now + LOCKOUT_SECONDS
            self._invalid_times[tg_id] = []

    def _trim(self, text: str) -> str:
        value = str(text or "").strip()
        if not value:
            return "Done."
        return value if len(value) <= MAX_TEXT else value[: MAX_TEXT - 1] + "…"

    async def _reply(self, chat_id: int, text: str, keyboard: dict | None = None) -> None:
        try:
            await self.client.send_message(chat_id, self._trim(text), reply_markup=keyboard)
        except Exception:  # noqa: BLE001
            LOG.warning("Telegram reply failed")

    async def _show(
        self, chat_id: int, message_id: int | None, text: str, keyboard: dict | None = None
    ) -> None:
        if message_id is not None:
            try:
                edited = await self.client.edit_message(
                    chat_id, int(message_id), self._trim(text), reply_markup=keyboard
                )
            except Exception:  # noqa: BLE001
                edited = False
            if edited:
                return
        await self._reply(chat_id, text, keyboard)

    async def _answer(self, callback_id: str, text: str = "") -> None:
        if not callback_id:
            return
        try:
            await self.client.answer_callback(callback_id, text)
        except Exception:  # noqa: BLE001
            LOG.warning("Telegram callback answer failed")

    async def _delete(self, chat_id: int, message_id: int | None) -> bool:
        if message_id is None:
            return True
        try:
            return bool(await self.client.delete_message(chat_id, int(message_id)))
        except Exception:  # noqa: BLE001
            LOG.warning("Telegram message delete failed")
            return False

    # -- keyboards ----------------------------------------------------
    def _main_keyboard(self) -> dict:
        return _keyboard(
            [
                [_button("Status", "status"), _button("Applications", "apps")],
                [_button("ORDER_API_KEY", "orderkey"), _button("Transactions", "tx")],
                [_button("Security challenges", "security"), _button("Server", "server")],
                [_button("Alert settings", "alerts"), _button("Users", "users")],
            ]
        )

    def _back_row(self) -> list[dict | None]:
        return [_button("Back", "menu")]

    def _apps_keyboard(self, back: str = "menu", prefix: str = "app:") -> dict:
        rows: list[list[dict | None]] = []
        for app_id in list(self._apps())[:20]:
            rows.append([_button(self._app_name(app_id), f"{prefix}{app_id}")])
        rows.append([_button("Back", back)])
        return _keyboard(rows)

    def _tx_keyboard(self) -> dict:
        rows: list[list[dict | None]] = [
            [_button("All", "tx:all"), _button("Success", "tx:success")],
            [_button("Failed", "tx:failed"), _button("Needs review", "tx:review")],
        ]
        app_buttons: list[dict | None] = []
        for app_id in list(self._apps())[:10]:
            app_buttons.append(_button(self._app_name(app_id), f"tx:app:{app_id}"))
        for index in range(0, len(app_buttons), 2):
            rows.append(app_buttons[index : index + 2])
        rows.append(self._back_row())
        return _keyboard(rows)

    def _security_keyboard(self) -> dict:
        rows: list[list[dict | None]] = []
        try:
            pending = self.control.store.pending_challenges()
        except Exception:  # noqa: BLE001
            pending = []
        for row in pending:
            try:
                challenge_id = int(row["id"])
            except (KeyError, TypeError, ValueError):
                continue
            rows.append([_button(f"Challenge #{challenge_id}", f"challenge:{challenge_id}")])
        rows.append(self._back_row())
        return _keyboard(rows)

    def _server_keyboard(self, tg_id: int) -> dict:
        rows: list[list[dict | None]] = []
        if self._allowed(tg_id, Role.ADMIN):
            rows.append([_button("Usage", "usage"), _button("Logs", "logs")])
        if self._allowed(tg_id, Role.OWNER):
            rows.append([_button("Restart", "restart"), _button("Rollback", "rollback")])
        rows.append(self._back_row())
        return _keyboard(rows)

    def _alerts_keyboard(self) -> dict:
        return _keyboard(
            [
                [_button("All alerts", "alert:all"), _button("Failures only", "alert:failures")],
                self._back_row(),
            ]
        )

    def _app_keyboard(self, app_id: str, tg_id: int) -> dict:
        rows: list[list[dict | None]] = []
        if self._allowed(tg_id, Role.ADMIN):
            rows.append([_button("Pause", f"pause:{app_id}"), _button("Resume", f"resume:{app_id}")])
            rows.append(
                [_button("Session", f"session:{app_id}"), _button("Login", f"login:{app_id}")]
            )
            rows.append([_button("Logout", f"logout:{app_id}")])
        rows.append([_button("Back", "apps")])
        return _keyboard(rows)

    # -- menu rendering ----------------------------------------------
    def _menu(self, tg_id: int, name: str) -> tuple[str, dict]:
        if name == "status":
            return str(self.control.status()), _keyboard([self._back_row()])
        if name == "apps":
            return str(self.control.apps_text()), self._apps_keyboard()
        if name == "tx":
            return str(self.control.transactions(limit=10)), self._tx_keyboard()
        if name == "security":
            if not self._allowed(tg_id, Role.ADMIN):
                return "Only an owner or admin can view security challenges.", _keyboard(
                    [self._back_row()]
                )
            return str(self.control.challenges_text()), self._security_keyboard()
        if name == "server":
            if not self._allowed(tg_id, Role.ADMIN):
                return "Only an owner or admin can view server details.", _keyboard(
                    [self._back_row()]
                )
            return str(self.control.usage()), self._server_keyboard(tg_id)
        if name == "alerts":
            mode = self.control.store.get_setting("alert_mode", "all")
            return f"Alerts are set to {mode}.", self._alerts_keyboard()
        if name == "users":
            if not self._allowed(tg_id, Role.OWNER):
                return "Only the owner can manage users.", _keyboard([self._back_row()])
            return str(self.control.list_users()), _keyboard([self._back_row()])
        return "Drop-Alert control. Choose an action below.", self._main_keyboard()

    async def _show_menu(
        self, tg_id: int, chat_id: int, message_id: int | None, name: str
    ) -> None:
        text, keyboard = self._menu(tg_id, name)
        await self._show(chat_id, message_id, text, keyboard)

    # -- incoming messages -------------------------------------------
    async def _on_message(self, message: dict) -> None:
        chat = message.get("chat")
        sender = message.get("from")
        if not isinstance(chat, dict) or not isinstance(sender, dict):
            return
        if sender.get("is_bot"):
            return
        chat_id = chat.get("id")
        tg_id = sender.get("id")
        if chat_id is None or tg_id is None:
            return
        try:
            chat_id = int(chat_id)
            tg_id = int(tg_id)
        except (TypeError, ValueError):
            return
        text = str(message.get("text") or "").strip()
        message_id = message.get("message_id")
        if not text:
            return

        parts = text.split()
        command = parts[0].split("@")[0].lower() if parts else ""
        args = parts[1:]

        if self.control.user(tg_id) is None:
            if (
                command == "/start"
                and args
                and self._lockout_until.get(tg_id, 0.0) <= time.monotonic()
            ):
                try:
                    result = self.control.redeem_invite(tg_id, args[0])
                except Exception:  # noqa: BLE001 - invite text must not leak
                    LOG.warning("Invite redemption failed")
                    result = "That invite code is invalid, used, or expired."
                if str(result).startswith("Invite accepted"):
                    self._invalid_times.pop(tg_id, None)
                    self._lockout_until.pop(tg_id, None)
                    await self._reply(
                        chat_id, f"{result}\n\n{self._greeting()}", self._main_keyboard()
                    )
                    return
            self._record_invalid(tg_id)
            self._audit(tg_id, "unauthorized", "denied", "")
            return

        otp_handler = self._otp_handler
        if otp_handler is not None and getattr(otp_handler, "active", False):
            try:
                otp_chat_id = int(otp_handler.owner_chat_id)
            except (TypeError, ValueError):
                otp_chat_id = -1
            if chat_id == otp_chat_id:
                try:
                    otp_message_id = int(message_id) if message_id is not None else None
                except (TypeError, ValueError):
                    otp_message_id = None
                otp_handler.submit_reply(
                    TelegramReply(chat_id=chat_id, text=text, message_id=otp_message_id)
                )
                return

        if tg_id in self._pending or tg_id in self._pending_challenge:
            if command == "/cancel":
                self._pending.pop(tg_id, None)
                self._pending_challenge.pop(tg_id, None)
                await self._reply(chat_id, "Cancelled.")
                return
            await self._consume_pending(tg_id, chat_id, message_id, text)
            return

        if not command.startswith("/"):
            if self._rate_limited(tg_id):
                if self._limited_message(tg_id):
                    await self._reply(
                        chat_id, "Too many requests. Please wait a minute and try again."
                    )
                return
            self._record_invalid(tg_id)
            await self._reply(chat_id, "Please use /help to see what I can do.")
            return

        if self._rate_limited(tg_id):
            if self._limited_message(tg_id):
                await self._reply(
                    chat_id, "Too many requests. Please wait a minute and try again."
                )
            return

        await self._dispatch_command(tg_id, chat_id, command[1:], args)

    def _greeting(self) -> str:
        return (
            "👋 Drop-Alert control.\n"
            "Use the buttons below. Viewers can look, admins can operate, "
            "owners can change settings."
        )

    async def _dispatch_command(
        self, tg_id: int, chat_id: int, command: str, args: list[str]
    ) -> None:
        if command in {"start", "help"}:
            await self._reply(chat_id, self._greeting(), self._main_keyboard())
            return
        if command == "status":
            await self._reply(chat_id, self._menu(tg_id, "status")[0], self._menu_keyboard("status"))
            return
        if command == "apps":
            await self._reply(chat_id, self._menu(tg_id, "apps")[0], self._apps_keyboard())
            return
        if command == "transactions":
            status = self._transaction_status(args[0] if args else "")
            text = str(self.control.transactions(status=status, limit=10))
            await self._reply(chat_id, text, self._tx_keyboard())
            return
        if command == "challenges":
            if not await self._need(tg_id, chat_id, Role.ADMIN):
                return
            text, keyboard = self._menu(tg_id, "security")
            await self._reply(chat_id, text, keyboard)
            return
        if command == "server":
            if not await self._need(tg_id, chat_id, Role.ADMIN):
                return
            text, keyboard = self._menu(tg_id, "server")
            await self._reply(chat_id, text, keyboard)
            return
        if command == "alerts":
            text, keyboard = self._menu(tg_id, "alerts")
            await self._reply(chat_id, text, keyboard)
            return
        if command == "users":
            if not await self._need(tg_id, chat_id, Role.OWNER):
                return
            text, keyboard = self._menu(tg_id, "users")
            await self._reply(chat_id, text, keyboard)
            return
        if command == "adduser":
            if not await self._need(tg_id, chat_id, Role.OWNER):
                return
            if not await self._need_args(tg_id, chat_id, args, "Usage: /adduser <telegram_id> <role>"):
                return
            try:
                target = int(args[0])
            except ValueError:
                self._record_invalid(tg_id)
                await self._reply(chat_id, "The Telegram id must be a number.")
                return
            role = args[1] if len(args) > 1 else "viewer"
            try:
                result = self.control.add_user(tg_id, target, role)
            except ValueError:
                result = "Role must be owner, admin, or viewer."
            await self._reply(chat_id, str(result))
            return
        if command == "removeuser":
            if not await self._need(tg_id, chat_id, Role.OWNER):
                return
            if not await self._need_args(tg_id, chat_id, args, "Usage: /removeuser <telegram_id>"):
                return
            try:
                target = int(args[0])
            except ValueError:
                self._record_invalid(tg_id)
                await self._reply(chat_id, "The Telegram id must be a number.")
                return
            await self._reply(chat_id, str(self.control.remove_user(tg_id, target)))
            return
        if command == "invite":
            if not await self._need(tg_id, chat_id, Role.OWNER):
                return
            role = args[0] if args else "viewer"
            try:
                result = self.control.create_invite(tg_id, role)
            except ValueError:
                result = "Role must be owner, admin, or viewer."
            await self._reply(chat_id, str(result))
            return
        if command in {"pause", "resume"}:
            if not await self._need(tg_id, chat_id, Role.ADMIN):
                return
            if not await self._need_args(
                tg_id, chat_id, args, f"Usage: /{command} <application_id>"
            ):
                return
            await self._reply(
                chat_id, str(self.control.pause(tg_id, args[0], command == "pause"))
            )
            return
        if command == "health":
            if not await self._need(tg_id, chat_id, Role.ADMIN):
                return
            await self._reply(chat_id, str(self.control.usage()), _keyboard([self._back_row()]))
            return
        if command == "session":
            if not await self._need(tg_id, chat_id, Role.ADMIN):
                return
            if not await self._need_args(tg_id, chat_id, args, "Usage: /session <application_id>"):
                return
            await self._reply(chat_id, str(self.control.session_state(args[0])))
            return
        if command == "logout":
            if not await self._need(tg_id, chat_id, Role.ADMIN):
                return
            if not await self._need_args(tg_id, chat_id, args, "Usage: /logout <application_id>"):
                return
            await self._reply(chat_id, str(self.control.logout(tg_id, args[0])))
            return
        if command in {"orderkey", "setkey"}:
            if not await self._need(tg_id, chat_id, Role.OWNER):
                return
            if not await self._need_args(
                tg_id, chat_id, args, f"Usage: /{command} <application_id>"
            ):
                return
            await self._start_order_key(tg_id, chat_id, args[0])
            return
        if command == "login":
            if not await self._need(tg_id, chat_id, Role.ADMIN):
                return
            if not await self._need_args(tg_id, chat_id, args, "Usage: /login <application_id>"):
                return
            login_mgr = getattr(self.control, "login", None)
            if login_mgr is None:
                await self._reply(chat_id, "Login is not available.")
                return
            await self._reply(chat_id, str(await login_mgr.login(args[0])))
            return
        if command == "password":
            if not await self._need(tg_id, chat_id, Role.OWNER):
                return
            if not await self._need_args(tg_id, chat_id, args, "Usage: /password <application_id>"):
                return
            await self._start_credentials(tg_id, chat_id, args[0])
            return
        if command == "mode":
            if not await self._need(tg_id, chat_id, Role.OWNER):
                return
            if not await self._need_args(tg_id, chat_id, args, "Usage: /mode <all|failures>"):
                return
            await self._reply(chat_id, str(self.control.set_alert_mode(tg_id, args[0])))
            return

        self._record_invalid(tg_id)
        await self._reply(chat_id, "I do not know that command. Try /help.")

    def _menu_keyboard(self, name: str) -> dict:
        if name == "status":
            return _keyboard([self._back_row()])
        return self._main_keyboard()

    async def _need_args(
        self, tg_id: int, chat_id: int, args: list[str], usage: str
    ) -> bool:
        if args:
            return True
        self._record_invalid(tg_id)
        await self._reply(chat_id, usage)
        return False

    @staticmethod
    def _transaction_status(value: str) -> str | None:
        mapping = {
            "success": "DELIVERED",
            "failed": "FAILED",
            "review": "NEEDS_REVIEW",
            "needs_review": "NEEDS_REVIEW",
        }
        return mapping.get(value.strip().lower())

    # -- pending secret entry ----------------------------------------
    def _warning(self) -> str:
        return (
            "⚠️ Telegram chats are not end-to-end encrypted. "
            "Send the value in the next message; I will delete it right away."
        )

    async def _start_order_key(self, tg_id: int, chat_id: int, app_id: str) -> None:
        if app_id not in self._apps():
            self._record_invalid(tg_id)
            await self._reply(chat_id, "Unknown application.")
            return
        self._pending_challenge.pop(tg_id, None)
        self._pending[tg_id] = _PendingSecret("order_key", app_id)
        await self._reply(
            chat_id,
            f"Send the ORDER_API_KEY for {self._app_name(app_id)}.\n{self._warning()}",
        )

    async def _start_credentials(self, tg_id: int, chat_id: int, app_id: str) -> None:
        if app_id not in self._apps():
            self._record_invalid(tg_id)
            await self._reply(chat_id, "Unknown application.")
            return
        self._pending_challenge.pop(tg_id, None)
        self._pending[tg_id] = _PendingSecret("credentials_username", app_id)
        await self._reply(
            chat_id,
            f"Send the seller username for {self._app_name(app_id)}.\n{self._warning()}",
        )

    async def _consume_pending(
        self, tg_id: int, chat_id: int, message_id: int | None, text: str
    ) -> None:
        minimum = Role.ADMIN if tg_id in self._pending_challenge else Role.OWNER
        if not self._allowed(tg_id, minimum):
            self._pending.pop(tg_id, None)
            self._pending_challenge.pop(tg_id, None)
            self._audit(tg_id, "authorization", "denied", minimum.value)
            await self._delete(chat_id, message_id)
            await self._reply(chat_id, "You do not have permission to do that.")
            return

        deleted = await self._delete(chat_id, message_id)
        if not deleted:
            self._pending.pop(tg_id, None)
            self._pending_challenge.pop(tg_id, None)
            await self._reply(
                chat_id,
                "I could not delete that message. Please delete it yourself and start again.",
            )
            return

        if tg_id in self._pending_challenge:
            challenge_id = self._pending_challenge.pop(tg_id)
            try:
                result = await self.control.answer_challenge(tg_id, challenge_id, text)
            except Exception:  # noqa: BLE001 - never log the answer
                LOG.warning("Challenge answer failed")
                result = "The answer could not be submitted."
            await self._reply(chat_id, str(result))
            return

        pending = self._pending.get(tg_id)
        if pending is None:
            return
        expired = time.monotonic() - pending.created_at > SECRET_TTL
        self._pending.pop(tg_id, None)
        if expired:
            await self._reply(chat_id, "That request expired. Start again.")
            return
        try:
            if pending.kind == "credentials_username":
                pending.kind = "credentials_password"
                pending.username = text
                pending.created_at = time.monotonic()
                self._pending[tg_id] = pending
                await self._reply(
                    chat_id,
                    f"Now send the seller password for {self._app_name(pending.app_id)}.\n"
                    f"{self._warning()}",
                )
                return
            if pending.kind == "order_key":
                result = self.control.store_order_key(tg_id, pending.app_id, text)
            else:
                result = self.control.store_credentials(
                    tg_id, pending.app_id, pending.username, text
                )
        except Exception:  # noqa: BLE001 - never log the value
            LOG.warning("Storing a Telegram secret failed")
            result = "The value could not be saved."
        await self._reply(chat_id, str(result))

    # -- incoming callbacks ------------------------------------------
    async def _on_callback(self, callback: dict) -> None:
        sender = callback.get("from")
        if not isinstance(sender, dict) or sender.get("is_bot"):
            return
        tg_id = sender.get("id")
        if tg_id is None:
            return
        try:
            tg_id = int(tg_id)
        except (TypeError, ValueError):
            return
        callback_id = str(callback.get("id") or "")
        data = str(callback.get("data") or "")
        raw_message = callback.get("message")
        message = raw_message if isinstance(raw_message, dict) else {}
        raw_chat = message.get("chat")
        chat = raw_chat if isinstance(raw_chat, dict) else {}
        try:
            chat_id = int(chat.get("id", tg_id))
        except (TypeError, ValueError):
            chat_id = tg_id
        message_id = message.get("message_id")

        if self.control.user(tg_id) is None:
            self._record_invalid(tg_id)
            self._audit(tg_id, "unauthorized", "denied", "")
            await self._answer(callback_id, "")
            return

        if self._rate_limited(tg_id):
            notice = "Too many requests. Please wait a minute."
            await self._answer(callback_id, notice if self._limited_message(tg_id) else "")
            return

        answer = ""
        try:
            answer = await self._dispatch_callback(tg_id, chat_id, message_id, data)
        except Exception:  # noqa: BLE001
            LOG.warning("Telegram callback handling failed")
            answer = "Something went wrong."
        await self._answer(callback_id, answer)

    async def _dispatch_callback(
        self, tg_id: int, chat_id: int, message_id: int | None, data: str
    ) -> str:
        if data == "menu":
            self._pending.pop(tg_id, None)
            self._pending_challenge.pop(tg_id, None)
            await self._show_menu(tg_id, chat_id, message_id, "")
            return ""
        if data in {"status", "apps", "tx", "security", "server", "alerts", "users"}:
            name = "tx" if data == "tx" else data
            await self._show_menu(tg_id, chat_id, message_id, name)
            return ""
        if data == "orderkey":
            if not await self._callback_role(tg_id, Role.OWNER):
                return "Only the owner can change order keys."
            await self._show(
                chat_id,
                message_id,
                "Choose an application for its ORDER_API_KEY.",
                self._apps_keyboard(prefix="keyapp:"),
            )
            return ""
        if data.startswith("keyapp:"):
            if not await self._callback_role(tg_id, Role.OWNER):
                return "Only the owner can change order keys."
            await self._start_order_key(tg_id, chat_id, data[7:])
            return "Send the key in the next message."
        if data.startswith("app:"):
            return await self._show_app(tg_id, chat_id, message_id, data[4:])
        if data.startswith("tx:"):
            return await self._show_transactions(tg_id, chat_id, message_id, data[3:])
        if data.startswith("challenge:"):
            return await self._select_challenge(tg_id, chat_id, message_id, data[10:])
        if data.startswith("alert:"):
            return await self._set_alert(tg_id, chat_id, message_id, data[6:])
        if data.startswith("pause:") or data.startswith("resume:"):
            action, _, app_id = data.partition(":")
            return await self._change_pause(tg_id, chat_id, app_id, action == "pause")
        if data.startswith("session:"):
            if not self._allowed(tg_id, Role.ADMIN):
                self._audit(tg_id, "authorization", "denied", "admin")
                return "Only an owner or admin can view the session."
            app_id = data[8:]
            return str(self.control.session_state(app_id))
        if data.startswith("login:"):
            app_id = data[6:]
            if not self._allowed(tg_id, Role.ADMIN):
                self._audit(tg_id, "authorization", "denied", "admin")
                return "Only an owner or admin can log in."
            login_mgr = getattr(self.control, "login", None)
            if login_mgr is None:
                return "Login is not available."
            return str(await login_mgr.login(app_id))
        if data.startswith("logout:"):
            app_id = data[7:]
            if not self._allowed(tg_id, Role.ADMIN):
                self._audit(tg_id, "authorization", "denied", "admin")
                return "Only an owner or admin can log out."
            return str(self.control.logout(tg_id, app_id))
        if data in {"usage", "logs"}:
            if not self._allowed(tg_id, Role.ADMIN):
                self._audit(tg_id, "authorization", "denied", "admin")
                return "Only an owner or admin can do that."
            return await self._run_maintenance(tg_id, chat_id, data)
        if data in DANGEROUS_ACTIONS:
            if not self._allowed(tg_id, Role.OWNER):
                self._audit(tg_id, "authorization", "denied", "owner")
                return "Only the owner can do that."
            await self._issue_confirmation(tg_id, chat_id, message_id, data)
            return ""
        if data.startswith("confirm:"):
            return await self._confirm(tg_id, chat_id, data)
        if data.startswith("cancel:"):
            return self._cancel(tg_id, chat_id, data[7:])
        self._record_invalid(tg_id)
        return "Unknown action."

    async def _show_app(
        self, tg_id: int, chat_id: int, message_id: int | None, app_id: str
    ) -> str:
        if app_id not in self._apps():
            return "Unknown application."
        text = f"Application: {self._app_name(app_id)} ({app_id})\n"
        if self._allowed(tg_id, Role.ADMIN):
            text += str(self.control.session_state(app_id))
        else:
            text += "Use the buttons below to go back."
        await self._show(chat_id, message_id, text, self._app_keyboard(app_id, tg_id))
        return ""

    async def _show_transactions(
        self, tg_id: int, chat_id: int, message_id: int | None, selector: str
    ) -> str:
        status: str | None = None
        app_id: str | None = None
        if selector.startswith("app:"):
            app_id = selector[4:]
        elif selector == "success":
            status = "DELIVERED"
        elif selector == "failed":
            status = "FAILED"
        elif selector == "review":
            status = "NEEDS_REVIEW"
        text = str(self.control.transactions(status=status, app_id=app_id, limit=10))
        await self._show(chat_id, message_id, text, self._tx_keyboard())
        return ""

    async def _select_challenge(
        self, tg_id: int, chat_id: int, message_id: int | None, raw_id: str
    ) -> str:
        if not self._allowed(tg_id, Role.ADMIN):
            self._audit(tg_id, "authorization", "denied", "admin")
            return "Only an owner or admin can answer challenges."
        try:
            challenge_id = int(raw_id)
        except (TypeError, ValueError):
            return "That challenge is not valid."
        getter = getattr(self.control.store, "get_challenge", None)
        if callable(getter):
            row = getter(challenge_id)
            if row is None:
                return "That challenge is no longer available."
            status = row.get("status") if hasattr(row, "get") else None
            if isinstance(status, str) and status != "pending":
                return "That challenge was already answered."
            expires = row.get("expires_at") if hasattr(row, "get") else None
            if (
                isinstance(expires, (int, float))
                and float(expires) > 0
                and float(expires) <= time.time()
            ):
                return "That challenge expired. A new one will appear if needed."
        self._pending.pop(tg_id, None)
        self._pending_challenge[tg_id] = challenge_id
        await self._reply(
            chat_id,
            f"Send the answer for challenge #{challenge_id}. I will delete your message.",
            _keyboard([self._back_row()]),
        )
        return ""

    async def _change_pause(
        self, tg_id: int, chat_id: int, app_id: str, paused: bool
    ) -> str:
        if not self._allowed(tg_id, Role.ADMIN):
            self._audit(tg_id, "authorization", "denied", "admin")
            return "Only an owner or admin can do that."
        return str(self.control.pause(tg_id, app_id, paused))

    async def _set_alert(
        self, tg_id: int, chat_id: int, message_id: int | None, mode: str
    ) -> str:
        if not self._allowed(tg_id, Role.OWNER):
            self._audit(tg_id, "authorization", "denied", "owner")
            return "Only the owner can change alerts."
        if mode not in {"all", "failures"}:
            return "Alert mode must be all or failures."
        result = str(self.control.set_alert_mode(tg_id, mode))
        text, keyboard = self._menu(tg_id, "alerts")
        await self._show(chat_id, message_id, f"{result}\n\n{text}", keyboard)
        return ""

    async def _issue_confirmation(
        self, tg_id: int, chat_id: int, message_id: int | None, action: str
    ) -> None:
        now = time.monotonic()
        for key, record in list(self._confirmations.items()):
            if record.expires_at < now:
                self._confirmations.pop(key, None)
        nonce = secrets.token_urlsafe(6)
        self._confirmations[nonce] = _Confirmation(
            tg_id=tg_id,
            chat_id=chat_id,
            action=action,
            expires_at=time.monotonic() + CONFIRM_TTL,
        )
        keyboard = _keyboard(
            [
                [
                    _button("Confirm", f"confirm:{action}:{nonce}"),
                    _button("Cancel", f"cancel:{nonce}"),
                ]
            ]
        )
        await self._show(
            chat_id,
            message_id,
            f"Are you sure you want to {action}? This can interrupt service.",
            keyboard,
        )

    def _cancel(self, tg_id: int, chat_id: int, nonce: str) -> str:
        record = self._confirmations.get(nonce)
        if record is None or record.tg_id != tg_id or record.chat_id != chat_id:
            return "That confirmation is not valid."
        self._confirmations.pop(nonce, None)
        return "Cancelled."

    async def _confirm(self, tg_id: int, chat_id: int, data: str) -> str:
        parts = data.split(":", 2)
        if len(parts) != 3:
            return "That confirmation is not valid."
        _, action, nonce = parts
        record = self._confirmations.get(nonce)
        if (
            record is None
            or record.expires_at < time.monotonic()
            or record.tg_id != tg_id
            or record.chat_id != chat_id
            or record.action != action
        ):
            self._confirmations.pop(nonce, None)
            return "This confirmation expired. Start again."
        self._confirmations.pop(nonce, None)
        await self._run_maintenance(tg_id, chat_id, action)
        return ""

    async def _run_maintenance(self, tg_id: int, chat_id: int, action: str) -> str:
        if self.maintenance is None:
            result = "That action is not available."
        else:
            try:
                result = await self.maintenance(action)
            except Exception:  # noqa: BLE001 - do not leak command output or secrets
                LOG.warning("Maintenance action failed")
                result = "The action failed."
                self._audit(tg_id, action, "failed", "")
            else:
                self._audit(tg_id, action, "ok", "")
        await self._reply(chat_id, str(result))
        return ""
