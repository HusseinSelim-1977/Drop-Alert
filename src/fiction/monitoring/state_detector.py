"""Deterministic mapping from observed signals to a session state.

The detector deliberately separates *why* something failed from *what* it
means for the session.  In particular, a transport level failure never means
the user was logged out; it only means the current state is unknown.
"""

from __future__ import annotations

from dataclasses import dataclass

from fiction.models.sessions import SessionState


@dataclass(frozen=True)
class DetectionSignals:
    """Signals collected by a single session probe."""

    http_status: int | None = None
    auth_error: bool = False
    network_error: bool = False
    server_error: bool = False
    challenge_present: bool = False
    explicit_state: str | None = None


_TERMINAL_STATES = frozenset(
    {
        SessionState.EXPIRED,
        SessionState.LOGGED_OUT,
        SessionState.FAILED,
        SessionState.DISABLED,
    }
)


def _coerce_state(value: str | SessionState) -> SessionState | None:
    """Return a valid ``SessionState`` or ``None``.

    Accepts enum members, member names (``"ACTIVE"``) and enum values
    (``"active"``) so callers can pass whatever their probe produced.
    """

    if isinstance(value, SessionState):
        return value
    if not isinstance(value, str):
        return None

    name = value.strip().upper()
    if not name:
        return None
    try:
        return SessionState[name]
    except KeyError:
        pass
    try:
        return SessionState(value)
    except ValueError:
        return None


def classify(signals: DetectionSignals) -> SessionState:
    """Classify probe signals into a session state.

    Precedence is intentional:

    1. An explicit state supplied by a trusted probe wins.
    2. Authentication challenges and HTTP 401/403 require user action.
    3. Server errors are failures.
    4. Network errors are *unknown*, never ``LOGGED_OUT``.
    5. Successful HTTP responses are active.
    6. Anything else is unknown.
    """

    if signals.explicit_state is not None:
        explicit = _coerce_state(signals.explicit_state)
        if explicit is not None:
            return explicit

    if signals.auth_error or signals.challenge_present:
        return SessionState.AUTHENTICATION_REQUIRED

    status = signals.http_status
    if status in (401, 403):
        return SessionState.AUTHENTICATION_REQUIRED

    if signals.server_error or (status is not None and 500 <= status <= 599):
        return SessionState.FAILED

    if signals.network_error:
        return SessionState.UNKNOWN

    if status is not None and 200 <= status <= 299:
        return SessionState.ACTIVE

    return SessionState.UNKNOWN


def is_terminal(state: SessionState | str) -> bool:
    """Return ``True`` when no further automatic recovery is possible."""

    resolved = _coerce_state(state)
    return resolved in _TERMINAL_STATES


__all__ = ["DetectionSignals", "classify", "is_terminal"]
