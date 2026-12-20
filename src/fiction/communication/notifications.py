from __future__ import annotations

import json
import time
from typing import Any

from fiction.communication.transport import Transport
from fiction.models.events import Event
from fiction.security.redaction import Redaction


class NotificationService:
    def __init__(
        self,
        transport: Transport | None = None,
        max_length: int = 2000,
        dedup_window: float = 5.0,
    ) -> None:
        self.transport = transport
        self.max_length = max_length
        self.dedup_window = dedup_window
        self._recent: dict[str, float] = {}

    @classmethod
    def _redact_value(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return Redaction.redact_mapping(value)
        if isinstance(value, (list, tuple)):
            return [cls._redact_value(item) for item in value]
        if isinstance(value, str):
            return Redaction.redact(value)
        return value

    def _event_data(self, event: Event) -> dict[str, Any]:
        return {
            "name": getattr(event, "name", ""),
            "source": getattr(event, "source", ""),
            "payload": self._redact_value(getattr(event, "payload", None)),
        }

    def _is_duplicate(self, key: str, now: float) -> bool:
        cutoff = now - self.dedup_window
        if any(ts < cutoff for ts in self._recent.values()):
            self._recent = {k: ts for k, ts in self._recent.items() if ts >= cutoff}
        previous = self._recent.get(key)
        self._recent[key] = now
        return previous is not None and (now - previous) < self.dedup_window

    def _format_data(self, data: dict[str, Any]) -> str:
        text = json.dumps(
            data,
            separators=(",", ":"),
            sort_keys=True,
            default=lambda obj: Redaction.redact(str(obj)),
        )
        if len(text) > self.max_length:
            if self.max_length <= 3:
                text = text[: max(0, self.max_length)]
            else:
                text = text[: self.max_length - 3] + "..."
        return text

    def _format(self, event: Event) -> str:
        return self._format_data(self._event_data(event))

    async def notify(self, event: Event) -> bool:
        if self.transport is None:
            return False
        data = self._event_data(event)
        formatted = self._format_data(data)
        dedup_key = json.dumps(
            data,
            separators=(",", ":"),
            sort_keys=True,
            default=lambda obj: Redaction.redact(str(obj)),
        )
        previous_ts = self._recent.get(dedup_key)
        if self._is_duplicate(dedup_key, time.monotonic()):
            return False
        payload = {
            "type": "notification",
            "message": formatted,
        }
        try:
            sent = bool(await self.transport.send(payload))
        except Exception:
            sent = False
        if not sent:
            if previous_ts is None:
                self._recent.pop(dedup_key, None)
            else:
                self._recent[dedup_key] = previous_ts
        return sent
