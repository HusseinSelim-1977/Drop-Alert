"""Thread bridge between the async Telegram client and the sync OTP handler."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Coroutine
from typing import Any

from .client import TelegramClient
from .otp import TelegramReply

LOG = logging.getLogger(__name__)


class TelegramOtpBridge:
    """Run Telegram I/O off-thread and feed owner replies to an OTP handler."""

    def __init__(
        self, client: TelegramClient, poll_timeout: int = 5, call_timeout: float = 20.0
    ) -> None:
        self.client = client
        self.poll_timeout = max(1, int(poll_timeout))
        self.call_timeout = max(1.0, float(call_timeout))
        self._handler: Any | None = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, name="telegram-otp", daemon=True)
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._task: Any | None = None

    def attach(self, handler: Any) -> None:
        self._handler = handler

    def start(self) -> None:
        if self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run, name="telegram-otp", daemon=True)
        self._thread.start()
        if not self._ready.wait(self.call_timeout):
            raise RuntimeError("Telegram OTP bridge did not start")
        self._task = asyncio.run_coroutine_threadsafe(self._poll(), self._loop)

    def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
        if self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=self.call_timeout)

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._ready.set()
        try:
            self._loop.run_forever()
        finally:
            pending = asyncio.all_tasks(self._loop)
            for task in pending:
                task.cancel()
            if pending:
                self._loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True)
                )
            self._loop.close()

    def _call(self, factory: Callable[[], Coroutine[Any, Any, Any]]) -> Any:
        if not self._thread.is_alive():
            raise RuntimeError("Telegram OTP bridge is not running")
        future = asyncio.run_coroutine_threadsafe(factory(), self._loop)
        return future.result(timeout=self.call_timeout)

    def send_message(self, chat_id: int | str, text: str) -> Any:
        return self._call(lambda: self.client.send_message(chat_id, text))

    def edit_message(self, chat_id: int | str, message_id: int, text: str) -> Any:
        return self._call(lambda: self.client.edit_message(chat_id, message_id, text))

    def delete_message(self, chat_id: int | str, message_id: int) -> Any:
        return self._call(lambda: self.client.delete_message(chat_id, message_id))

    def send_photo(self, chat_id: int | str, photo: str, caption: str | None = None) -> Any:
        sender = getattr(self.client, "send_photo", None)
        if callable(sender):
            return self._call(lambda: sender(chat_id, photo, caption=caption))
        return self.send_message(chat_id, caption or "OTP screenshot unavailable")

    def notify(self, text: str) -> Any:
        return self.send_message(self.client.owner_chat_id, text)

    async def _poll(self) -> None:
        offset: int | None = None
        while not self._stop.is_set():
            try:
                updates = await self.client.get_updates(
                    offset=offset, timeout=self.poll_timeout
                )
            except Exception:  # noqa: BLE001 - transport errors must not leak content
                LOG.warning("Telegram OTP poll failed")
                await asyncio.sleep(1.0)
                continue
            for update in updates:
                if not isinstance(update, dict):
                    continue
                message = update.get("message")
                if isinstance(message, dict):
                    self._submit(message)
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = max(offset or 0, update_id + 1)

    def _submit(self, message: dict) -> None:
        handler = self._handler
        if handler is None or not getattr(handler, "active", False):
            return
        chat = message.get("chat")
        sender = message.get("from")
        if not isinstance(chat, dict) or not isinstance(sender, dict):
            return
        if sender.get("is_bot"):
            return
        text = str(message.get("text") or "").strip()
        if not text:
            return
        raw_chat_id = chat.get("id")
        if raw_chat_id is None:
            return
        try:
            chat_id = int(raw_chat_id)
        except (TypeError, ValueError):
            return
        if chat_id != int(handler.owner_chat_id):
            return
        message_id = message.get("message_id")
        try:
            message_id = int(message_id) if message_id is not None else None
        except (TypeError, ValueError):
            message_id = None
        handler.submit_reply(
            TelegramReply(chat_id=chat_id, text=text, message_id=message_id)
        )
