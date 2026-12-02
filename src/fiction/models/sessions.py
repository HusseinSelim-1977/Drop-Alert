"""Session state models shared across platforms and workflows."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class SessionState(str, Enum):  # noqa: UP042 - contract requires str, Enum
    """Lifecycle states for a managed application session."""

    UNKNOWN = "unknown"
    INITIALIZING = "initializing"
    ACTIVE = "active"
    EXPIRED = "expired"
    LOGGED_OUT = "logged_out"
    AUTHENTICATION_REQUIRED = "authentication_required"
    RECOVERING = "recovering"
    FAILED = "failed"
    DISABLED = "disabled"


@dataclass
class Session:
    """A tracked session for one application instance."""

    id: str
    application: str
    state: SessionState = SessionState.UNKNOWN
    updated_at: float = 0.0
    detail: str = ""
