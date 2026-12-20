from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from fiction.security.redaction import Redaction

LOG = logging.getLogger(__name__)


class AuditLog:
    """Append-only JSONL audit log.

    If ``path`` is None, entries are kept in memory. Audit write failures are
    logged and never crash the caller.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        self._path: Path | None = Path(path) if path is not None else None
        self._memory: list[dict[str, Any]] = []
        self._file = None
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._file = self._path.open("a", encoding="utf-8")
        self._closed = False

    def record(
        self,
        action: str,
        actor: str,
        outcome: str,
        detail: Any = None,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "timestamp": time.time(),
            "action": Redaction.redact(str(action)),
            "actor": Redaction.redact(str(actor)),
            "outcome": Redaction.redact(str(outcome)),
            "detail": self._redact_detail(detail),
        }
        self._write(entry)
        return entry

    @staticmethod
    def _redact_detail(detail: Any) -> Any:
        if isinstance(detail, dict):
            return Redaction.redact_mapping(detail)
        if isinstance(detail, (list, tuple)):
            return [AuditLog._redact_detail(v) for v in detail]
        if isinstance(detail, str):
            return Redaction.redact(detail)
        return detail

    def _write(self, entry: dict[str, Any]) -> None:
        if self._closed:
            LOG.warning("Audit write ignored after close: %s", entry.get("action"))
            return
        try:
            if self._file is not None:
                self._file.write(
                    json.dumps(
                        entry,
                        separators=(",", ":"),
                        sort_keys=True,
                        default=lambda obj: Redaction.redact(str(obj)),
                    )
                    + "\n"
                )
                self._file.flush()
            else:
                self._memory.append(entry)
        except Exception:  # noqa: BLE001 - audit failures must never crash callers
            LOG.exception("Failed to write audit entry")

    def entries(self) -> list[dict[str, Any]]:
        if self._path is not None:
            if self._file is not None:
                self._file.flush()
            result: list[dict[str, Any]] = []
            try:
                with self._path.open("r", encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if line:
                            result.append(json.loads(line))
            except (OSError, ValueError):
                LOG.exception("Failed to read audit log")
            return result
        return list(self._memory)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._file is not None:
            self._file.close()
            self._file = None

    def __enter__(self) -> AuditLog:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __del__(self) -> None:
        self.close()
