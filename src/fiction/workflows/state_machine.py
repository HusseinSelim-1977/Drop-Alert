"""A tiny deterministic finite-state machine used by workflow definitions."""

from __future__ import annotations

from fiction.core.exceptions import WorkflowError


class StateMachine:
    """Deterministic state machine.

    ``history`` records every visited state, starting with ``initial`` and
    appending each successful transition target.
    """

    def __init__(self, initial: str, transitions: dict[str, tuple[str, ...]]) -> None:
        if not initial:
            raise WorkflowError("initial state must be a non-empty string")
        self._transitions = {state: tuple(targets) for state, targets in transitions.items()}
        self._state = initial
        self.history: list[str] = [initial]

    @property
    def state(self) -> str:
        return self._state

    @property
    def transitions(self) -> dict[str, tuple[str, ...]]:
        return {state: targets for state, targets in self._transitions.items()}

    def can(self, to: str) -> bool:
        """Return whether ``to`` is reachable from the current state."""

        return to in self._transitions.get(self._state, ())

    def to(self, target: str) -> str:
        """Transition to ``target`` or raise :class:`WorkflowError`."""

        if not self.can(target):
            raise WorkflowError(f"invalid transition: {self._state!r} -> {target!r}")
        self._state = target
        self.history.append(target)
        return self._state


__all__ = ["StateMachine"]
