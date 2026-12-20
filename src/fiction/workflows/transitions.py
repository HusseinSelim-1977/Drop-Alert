"""Declarative session-state transition table."""

from __future__ import annotations

from fiction.models.sessions import SessionState

# Every state lists the states it may legally move to.  The table is data, not
# behaviour, so supervisors and recovery workflows can agree on one source of
# truth.
TRANSITIONS: dict[SessionState, tuple[SessionState, ...]] = {
    SessionState.UNKNOWN: (
        SessionState.INITIALIZING,
        SessionState.ACTIVE,
        SessionState.AUTHENTICATION_REQUIRED,
        SessionState.RECOVERING,
        SessionState.FAILED,
        SessionState.DISABLED,
    ),
    SessionState.INITIALIZING: (
        SessionState.ACTIVE,
        SessionState.AUTHENTICATION_REQUIRED,
        SessionState.FAILED,
        SessionState.UNKNOWN,
        SessionState.DISABLED,
    ),
    SessionState.ACTIVE: (
        SessionState.EXPIRED,
        SessionState.LOGGED_OUT,
        SessionState.AUTHENTICATION_REQUIRED,
        SessionState.RECOVERING,
        SessionState.FAILED,
        SessionState.UNKNOWN,
        SessionState.DISABLED,
    ),
    SessionState.AUTHENTICATION_REQUIRED: (
        SessionState.RECOVERING,
        SessionState.ACTIVE,
        SessionState.EXPIRED,
        SessionState.LOGGED_OUT,
        SessionState.FAILED,
        SessionState.UNKNOWN,
        SessionState.DISABLED,
    ),
    SessionState.RECOVERING: (
        SessionState.ACTIVE,
        SessionState.AUTHENTICATION_REQUIRED,
        SessionState.EXPIRED,
        SessionState.LOGGED_OUT,
        SessionState.FAILED,
        SessionState.UNKNOWN,
        SessionState.DISABLED,
    ),
    SessionState.EXPIRED: (
        SessionState.RECOVERING,
        SessionState.AUTHENTICATION_REQUIRED,
        SessionState.LOGGED_OUT,
        SessionState.FAILED,
        SessionState.UNKNOWN,
        SessionState.DISABLED,
    ),
    SessionState.LOGGED_OUT: (
        SessionState.RECOVERING,
        SessionState.AUTHENTICATION_REQUIRED,
        SessionState.ACTIVE,
        SessionState.FAILED,
        SessionState.UNKNOWN,
        SessionState.DISABLED,
    ),
    SessionState.FAILED: (
        SessionState.RECOVERING,
        SessionState.INITIALIZING,
        SessionState.AUTHENTICATION_REQUIRED,
        SessionState.UNKNOWN,
        SessionState.DISABLED,
    ),
    # A disabled session is terminal: it must be re-enabled outside the
    # automatic recovery path.
    SessionState.DISABLED: (),
}


def _coerce(state: SessionState | str) -> SessionState | None:
    if isinstance(state, SessionState):
        return state
    if not isinstance(state, str):
        return None
    name = state.strip().upper()
    if not name:
        return None
    try:
        return SessionState[name]
    except KeyError:
        try:
            return SessionState(state.strip())
        except ValueError:
            return None


def validate_transition(src: SessionState | str, dst: SessionState | str) -> bool:
    """Return ``True`` when moving from ``src`` to ``dst`` is permitted."""

    source = _coerce(src)
    target = _coerce(dst)
    if source is None or target is None:
        return False
    return target in TRANSITIONS.get(source, ())


__all__ = ["TRANSITIONS", "validate_transition"]
