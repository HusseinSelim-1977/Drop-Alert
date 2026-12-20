"""Small immutable-ish domain models used by the SDK and service."""

from __future__ import annotations

import hashlib
import hmac
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Role(str, Enum):
    OWNER = "owner"
    ADMIN = "admin"
    VIEWER = "viewer"

    @classmethod
    def parse(cls, value: Role | str) -> Role:
        if isinstance(value, Role):
            return value
        try:
            return cls(str(value).strip().lower())
        except ValueError as exc:
            raise ValueError("role must be owner, admin, or viewer") from exc


class DeliveryStatus(str, Enum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"
    NEEDS_HUMAN = "NEEDS_HUMAN"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    UNKNOWN = "UNKNOWN"

    @property
    def terminal(self) -> bool:
        return self in {
            DeliveryStatus.DELIVERED,
            DeliveryStatus.FAILED,
            DeliveryStatus.NEEDS_REVIEW,
        }


class ChallengeKind(str, Enum):
    OTP = "otp"
    CAPTCHA = "captcha"
    EMAIL = "email"
    SMS = "sms"
    OTHER = "other"


@dataclass(frozen=True)
class AppSpec:
    """Static configuration for one supported Android application."""

    app_id: str
    name: str
    package: str
    automation: str
    poll_url: str = ""
    idle_seconds: int = 300
    cpu_limit: float = 1.5
    memory_mb: int = 1536
    enabled: bool = True
    image: str = "redroid/redroid:11.0.0-latest"
    active_poll_seconds: int = 5
    idle_poll_seconds: int = 60
    version: str = "1"

    def validate(self) -> None:
        if not self.app_id or not all(c.isalnum() or c in "-_" for c in self.app_id):
            raise ValueError("app_id must contain only letters, digits, '-' and '_'")
        if not self.name or not self.package:
            raise ValueError("application name and package are required")
        if not self.automation:
            raise ValueError("application automation script is required")
        if self.idle_seconds < 30:
            raise ValueError("idle_seconds must be at least 30")
        if not (0.1 <= self.cpu_limit <= 4.0):
            raise ValueError("cpu_limit must be between 0.1 and 4.0")
        if self.memory_mb < 512:
            raise ValueError("memory_mb must be at least 512")


@dataclass(frozen=True)
class Order:
    order_id: str
    application_id: str
    buyer_user_id: str
    token_amount: int
    confirmed: bool
    created_at: float = field(default_factory=time.time)
    expires_at: float | None = None
    signature: str = ""
    payload: Mapping[str, Any] = field(default_factory=dict)

    def validate(self, now: float | None = None) -> None:
        if not self.order_id or len(self.order_id) > 200:
            raise ValueError("order_id is required and must be at most 200 characters")
        if not self.application_id:
            raise ValueError("application_id is required")
        if not self.buyer_user_id or len(self.buyer_user_id) > 200:
            raise ValueError("buyer_user_id is required")
        if isinstance(self.token_amount, bool) or not isinstance(self.token_amount, int) or self.token_amount <= 0:
            raise ValueError("token_amount must be a positive integer")
        if self.token_amount > 1_000_000_000:
            raise ValueError("token_amount is unreasonably large")
        current_time = now if now is not None else time.time()
        if self.expires_at is not None and current_time >= self.expires_at:
            raise ValueError("order expired")
        if not self.confirmed:
            raise ValueError("order is not confirmed by the third party")

    @property
    def idempotency_key(self) -> str:
        return self.order_id

    def canonical(self) -> bytes:
        """Canonical bytes used to verify an HMAC signature."""
        parts = [
            self.order_id,
            self.application_id,
            self.buyer_user_id,
            str(self.token_amount),
            "1" if self.confirmed else "0",
            str(int(self.expires_at or 0)),
        ]
        return "|".join(parts).encode("utf-8")

    def verify_hmac(self, secret: str, signature: str | None = None) -> bool:
        if not secret:
            return False
        expected = hmac.new(secret.encode("utf-8"), self.canonical(), hashlib.sha256).hexdigest()
        received = (signature if signature is not None else self.signature) or ""
        return hmac.compare_digest(expected, received.strip().lower())

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any], application_id: str = "") -> Order:
        """Parse an order without trusting any value.

        The parser accepts the documented JSON field names and nothing else.
        Unknown fields are retained in ``payload`` for audit only.
        """
        raw_amount = data.get("token_amount", data.get("amount"))
        if isinstance(raw_amount, (bool, float)):
            raise ValueError("token_amount must be an integer")
        try:
            amount = int(raw_amount)
        except (TypeError, ValueError) as exc:
            raise ValueError("token_amount must be an integer") from exc
        app_id = str(data.get("application_id") or application_id)
        raw_exp = data.get("expires_at")
        expires_at: float | None
        if raw_exp in (None, ""):
            expires_at = None
        else:
            try:
                expires_at = float(raw_exp)
            except (TypeError, ValueError) as exc:
                raise ValueError("expires_at must be a Unix timestamp") from exc
        raw_created = data.get("created_at")
        try:
            created_at = float(raw_created) if raw_created not in (None, "") else time.time()
        except (TypeError, ValueError) as exc:
            raise ValueError("created_at must be a Unix timestamp") from exc
        confirmed = data.get("confirmed")
        if isinstance(confirmed, str):
            confirmed = confirmed.strip().lower() in {"1", "true", "yes", "confirmed"}
        order = cls(
            order_id=str(data.get("order_id") or data.get("id") or ""),
            application_id=app_id,
            buyer_user_id=str(data.get("buyer_user_id") or data.get("user_id") or ""),
            token_amount=amount,
            confirmed=bool(confirmed),
            created_at=created_at,
            expires_at=expires_at,
            signature=str(data.get("signature") or data.get("hmac") or ""),
            payload=dict(data),
        )
        order.validate()
        return order


@dataclass(frozen=True)
class DeliveryResult:
    status: DeliveryStatus
    error_code: int = 0
    detail: str = ""
    screenshot_path: str = ""

    @classmethod
    def delivered(cls) -> DeliveryResult:
        return cls(DeliveryStatus.DELIVERED)

    @classmethod
    def failed(cls, code: int, detail: str = "") -> DeliveryResult:
        return cls(DeliveryStatus.FAILED, int(code), detail)

    @classmethod
    def needs_human(cls, code: int, detail: str = "") -> DeliveryResult:
        return cls(DeliveryStatus.NEEDS_HUMAN, int(code), detail)

    @classmethod
    def unknown(cls, code: int = 1028, detail: str = "") -> DeliveryResult:
        return cls(DeliveryStatus.UNKNOWN, int(code), detail)

    @classmethod
    def needs_review(cls, code: int = 1028, detail: str = "") -> DeliveryResult:
        return cls(DeliveryStatus.NEEDS_REVIEW, int(code), detail)


@dataclass(frozen=True)
class ChallengeRequest:
    code: int
    kind: ChallengeKind
    prompt: str
    order_id: str
    application_id: str
    timeout_seconds: int = 900


@dataclass(frozen=True)
class User:
    telegram_id: int
    role: Role
    name: str = ""
    created_at: float = 0.0
