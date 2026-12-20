from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any


def _replace_match_group(match: re.Match[str], *groups: int) -> str:
    for group in groups:
        if match.group(group) is not None:
            start = match.start(group) - match.start(0)
            end = match.end(group) - match.start(0)
            return f"{match.group(0)[:start]}[REDACTED]{match.group(0)[end:]}"
    return match.group(0)


class Redaction:
    """Redact sensitive values from text and mappings."""

    _SENSITIVE_KEYS = {
        "token",
        "secret",
        "password",
        "passwd",
        "pwd",
        "authorization",
        "api_key",
        "apikey",
        "access_token",
        "refresh_token",
        "secret_key",
    }
    _PATTERNS: tuple[
        tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]],
        ...,
    ] = (
        (re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE), "Bearer [REDACTED]"),
        (
            re.compile(
                r"\b(?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|secret[_-]?key|token|secret)\b"
                r"[\"']?\s*[:=]\s*(?:([\"'])([^\n]*?)\1|([^\s,\"';]+))",
                re.IGNORECASE,
            ),
            lambda m: _replace_match_group(m, 2, 3),
        ),
        (
            re.compile(
                r"\b(?:password|passwd|pwd)\b"
                r"[\"']?\s*[:=]\s*(?:([\"'])([^\n]*?)\1|([^\s,\"';]+))",
                re.IGNORECASE,
            ),
            lambda m: _replace_match_group(m, 2, 3),
        ),
        (re.compile(r"\b\d{6}\b"), "[REDACTED-OTP]"),
        (
            re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
            "[REDACTED-EMAIL]",
        ),
    )

    @classmethod
    def redact(cls, text: str) -> str:
        if not text:
            return text
        redacted = text
        for pattern, replacement in cls._PATTERNS:
            redacted = pattern.sub(replacement, redacted)
        return redacted

    @classmethod
    def _is_sensitive_key(cls, key: Any) -> bool:
        if not isinstance(key, str):
            return False
        normalized = key.strip().lower().replace("-", "_").replace(" ", "_")
        return normalized in cls._SENSITIVE_KEYS

    @classmethod
    def redact_mapping(cls, data: Mapping[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in data.items():
            if cls._is_sensitive_key(key):
                result[key] = "[REDACTED]"
            else:
                result[key] = cls._redact_value(value)
        return result

    @classmethod
    def _redact_value(cls, value: Any) -> Any:
        if isinstance(value, Mapping):
            return cls.redact_mapping(value)
        if isinstance(value, list):
            return [cls._redact_value(v) for v in value]
        if isinstance(value, tuple):
            return tuple(cls._redact_value(v) for v in value)
        if isinstance(value, str):
            return cls.redact(value)
        return value
