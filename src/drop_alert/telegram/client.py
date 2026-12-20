"""Minimal Telegram Bot API client.

Only outbound long polling is used.  There is no web server and no third-party
Telegram library.  The bot token is placed in the request URL but is never
logged, stored in an exception message, or returned from this module.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

LOG = logging.getLogger(__name__)

DEFAULT_API_BASE = "https://api.telegram.org"
MAX_RETRIES = 3
MAX_TEXT = 4096


class TelegramError(RuntimeError):
    """Transport error that is safe to surface (contains no token)."""


class TelegramClient:
    """Small async wrapper around the Telegram Bot API over urllib."""

    def __init__(
        self,
        token: str,
        owner_chat_id: int | str = "",
        timeout: int = 25,
        api_base: str = DEFAULT_API_BASE,
    ) -> None:
        self._token = str(token or "")
        self.owner_chat_id = owner_chat_id
        try:
            parsed_timeout = int(timeout)
        except (TypeError, ValueError):
            parsed_timeout = 25
        self.timeout = parsed_timeout if parsed_timeout > 0 else 25
        self.api_base = str(api_base or DEFAULT_API_BASE).rstrip("/")

    def __repr__(self) -> str:  # never expose the token
        return f"TelegramClient(api_base={self.api_base!r})"

    def _scrub(self, text: str) -> str:
        """Remove the bot token from any text that might reach a log or chat."""
        value = str(text)
        if len(self._token) >= 6:
            value = value.replace(self._token, "[REDACTED]")
            quoted = urllib.parse.quote(self._token, safe="")
            if quoted != self._token:
                value = value.replace(quoted, "[REDACTED]")
        return value

    # -- low level ----------------------------------------------------
    def _post(self, url: str, payload: bytes, timeout: int | None = None) -> bytes:
        request = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        effective_timeout = self.timeout if timeout is None else max(1, int(timeout))
        with urllib.request.urlopen(request, timeout=effective_timeout) as response:
            return response.read()

    @staticmethod
    def _retry_after(exc: urllib.error.HTTPError) -> float:
        try:
            body = exc.read()
            data = json.loads(body.decode("utf-8", "replace"))
            value = float(data.get("parameters", {}).get("retry_after", 0))
        except (OSError, ValueError, TypeError, AttributeError):
            return 0.0
        return max(0.0, min(value, 30.0))

    async def call(self, method: str, **params: Any) -> Any:
        """Call one Bot API method and return its ``result`` value."""
        return await self._call(method, **params)

    async def _call(
        self, method: str, *, request_timeout: int | None = None, **params: Any
    ) -> Any:
        token = urllib.parse.quote(self._token, safe="")
        url = f"{self.api_base}/bot{token}/{method}"
        payload = json.dumps(params, separators=(",", ":")).encode("utf-8")
        delay = 1.0
        last_status = 0
        for attempt in range(MAX_RETRIES + 1):
            try:
                raw = await asyncio.to_thread(self._post, url, payload, request_timeout)
            except urllib.error.HTTPError as exc:
                try:
                    last_status = int(exc.code)
                    if exc.code == 429 and attempt < MAX_RETRIES:
                        wait = self._retry_after(exc) or delay
                        await asyncio.sleep(max(0.5, min(wait, 30.0)))
                        delay = min(delay * 2, 30.0)
                        continue
                finally:
                    exc.close()
                raise TelegramError(
                    self._scrub(f"Telegram {method} failed with HTTP {last_status}")
                ) from None
            except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
                raise TelegramError(f"Telegram {method} network error") from None
            try:
                data = json.loads(raw.decode("utf-8", "replace"))
            except ValueError as exc:
                raise TelegramError(f"Telegram {method} returned invalid JSON") from exc
            if not isinstance(data, dict) or not data.get("ok"):
                description = ""
                if isinstance(data, dict):
                    description = self._scrub(str(data.get("description", ""))[:200])
                raise TelegramError(f"Telegram {method} failed: {description}")
            return data.get("result", {})
        raise TelegramError(f"Telegram {method} failed after retries")

    @staticmethod
    def _multipart(fields: dict[str, str], photo: str) -> tuple[bytes, str]:
        boundary = "----DropAlertPhoto"
        nl = chr(13) + chr(10)
        parts: list[bytes] = []
        for key, value in fields.items():
            header = f'--{boundary}{nl}Content-Disposition: form-data; name="{key}"{nl}{nl}{value}{nl}'
            parts.append(header.encode("utf-8"))
        data = Path(photo).read_bytes()
        header = (
            f'--{boundary}{nl}Content-Disposition: form-data; name="photo"; '
            f'filename="challenge.png"{nl}Content-Type: image/png{nl}{nl}'
        )
        parts.append(header.encode("utf-8"))
        parts.append(data + nl.encode("ascii"))
        parts.append(f"--{boundary}--{nl}".encode("ascii"))
        return b"".join(parts), boundary

    def _post_multipart(self, url: str, payload: bytes, boundary: str) -> bytes:
        request = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            return response.read()

    async def send_photo(
        self, chat_id: int | str, photo: str, caption: str | None = None
    ) -> dict:
        token = urllib.parse.quote(self._token, safe="")
        url = f"{self.api_base}/bot{token}/sendPhoto"
        fields = {"chat_id": str(chat_id)}
        if caption:
            fields["caption"] = str(caption)[:1024]
        try:
            payload, boundary = self._multipart(fields, photo)
        except OSError:
            raise TelegramError("Telegram sendPhoto failed: photo unavailable") from None
        try:
            raw = await asyncio.to_thread(self._post_multipart, url, payload, boundary)
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            exc.close()
            raise TelegramError(
                self._scrub(f"Telegram sendPhoto failed with HTTP {status}")
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
            raise TelegramError("Telegram sendPhoto network error") from None
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except ValueError as exc:
            raise TelegramError("Telegram sendPhoto returned invalid JSON") from exc
        if not isinstance(data, dict) or not data.get("ok"):
            description = ""
            if isinstance(data, dict):
                description = self._scrub(str(data.get("description", ""))[:200])
            raise TelegramError(f"Telegram sendPhoto failed: {description}")
        result = data.get("result")
        return result if isinstance(result, dict) else {}

    # -- polling ------------------------------------------------------
    async def get_updates(self, offset: int | None = None, timeout: int = 25) -> list[dict]:
        poll_timeout = max(0, int(timeout))
        params: dict[str, Any] = {
            "timeout": poll_timeout,
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            params["offset"] = int(offset)
        request_timeout = max(self.timeout, poll_timeout + 10)
        result = await self._call("getUpdates", request_timeout=request_timeout, **params)
        if isinstance(result, list):
            return [item for item in result if isinstance(item, dict)]
        return []

    # -- sends --------------------------------------------------------
    async def send_message(
        self,
        chat_id: int | str,
        text: str,
        reply_markup: dict | None = None,
        parse_mode: str | None = None,
    ) -> dict | None:
        params: dict[str, Any] = {"chat_id": chat_id, "text": str(text)[:MAX_TEXT]}
        if reply_markup is not None:
            params["reply_markup"] = reply_markup
        if parse_mode:
            params["parse_mode"] = parse_mode
        try:
            result = await self.call("sendMessage", **params)
        except Exception:  # noqa: BLE001 - never log message content or URL
            LOG.warning("Telegram sendMessage failed")
            return None
        return result if isinstance(result, dict) else None

    async def edit_message(
        self,
        chat_id: int | str,
        message_id: int,
        text: str,
        reply_markup: dict | None = None,
    ) -> bool:
        params: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": int(message_id),
            "text": str(text)[:MAX_TEXT],
        }
        if reply_markup is not None:
            params["reply_markup"] = reply_markup
        try:
            await self.call("editMessageText", **params)
            return True
        except Exception:  # noqa: BLE001
            LOG.warning("Telegram editMessageText failed")
            return False

    async def answer_callback(self, callback_query_id: str, text: str = "") -> bool:
        try:
            await self.call(
                "answerCallbackQuery",
                callback_query_id=str(callback_query_id),
                text=str(text)[:200],
            )
            return True
        except Exception:  # noqa: BLE001
            LOG.warning("Telegram answerCallbackQuery failed")
            return False

    async def delete_message(self, chat_id: int | str, message_id: int) -> bool:
        try:
            await self.call(
                "deleteMessage", chat_id=chat_id, message_id=int(message_id)
            )
            return True
        except Exception:  # noqa: BLE001
            LOG.warning("Telegram deleteMessage failed")
            return False

    async def send(self, text: str) -> bool:
        """Notifier implementation: send to the configured owner chat."""
        if not self.owner_chat_id:
            LOG.warning("Telegram owner chat is not configured")
            return False
        try:
            result = await self.send_message(self.owner_chat_id, text)
        except Exception:  # noqa: BLE001
            LOG.warning("Telegram send failed")
            return False
        return result is not None
