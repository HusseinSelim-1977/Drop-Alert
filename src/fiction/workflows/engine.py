"""Deterministic workflow execution engine."""

from __future__ import annotations

import asyncio
import inspect
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from fiction.core.exceptions import WorkflowError
from fiction.models.events import Event

from .definitions import Step, WorkflowDefinition


class BusProtocol(Protocol):
    """Minimal event bus interface for publishing events."""

    async def publish(self, event: Event) -> int | None: ...


async def _publish(bus: BusProtocol | None, event: Event) -> None:
    if bus is None:
        return
    publisher = getattr(bus, "publish", None) or getattr(bus, "emit", None)
    if publisher is None:
        return
    result = publisher(event)
    if inspect.isawaitable(result):
        await result


@dataclass
class WorkflowResult:
    ok: bool
    final_state: str
    steps_run: int
    error: str = ""


_FAILURE_STATES = frozenset({"FAILURE", "FAILED", "CANCELLED", "TIMEOUT"})

# Canonical transition key formats tried in order.
_TRANSITION_FORMATS: tuple[str, ...] = (
    "{src}:{outcome}",
    "{src}.{outcome}",
    "{src}->{outcome}",
)


def _lookup_transition(
    transitions: dict[str, str],
    src: str,
    outcome: str,
) -> str | None:
    """Look up a transition target by trying canonical key formats."""
    for fmt in _TRANSITION_FORMATS:
        key = fmt.format(src=src, outcome=outcome)
        if key in transitions:
            return transitions[key]
    return None


class WorkflowEngine:
    """Run :class:`WorkflowDefinition` objects step by step.

    The engine is intentionally in-memory: it holds no durable state and makes
    no assumptions about handlers beyond ``await handler(step, context)``
    returning a truthy value on success.
    """

    def __init__(
        self,
        bus: BusProtocol | None,
        handlers: dict[str, Callable[[Step, dict], Awaitable[bool]]] | None = None,
        clock: Callable[[], float] | None = None,
        max_transitions: int = 1000,
    ) -> None:
        self.bus = bus
        self.handlers = dict(handlers or {})
        self.clock = clock or time.monotonic
        self.max_transitions = max(1, int(max_transitions))

        self._locks: dict[str, asyncio.Lock] = {}
        self._cancel: set[str] = set()
        self._paused: set[str] = set()
        self._resume_events: dict[str, asyncio.Event] = {}

    # ------------------------------------------------------------------ control
    def pause(self, workflow_id: str) -> None:
        """Pause a running workflow before its next step."""

        self._paused.add(workflow_id)
        event = self._resume_events.get(workflow_id)
        if event is not None:
            event.clear()

    def resume(self, workflow_id: str) -> None:
        """Resume a paused workflow."""

        self._paused.discard(workflow_id)
        event = self._resume_events.get(workflow_id)
        if event is not None:
            event.set()

    def cancel(self, workflow_id: str) -> None:
        """Request cancellation; it takes effect before the next step."""

        self._cancel.add(workflow_id)
        self._paused.discard(workflow_id)
        event = self._resume_events.get(workflow_id)
        if event is not None:
            event.set()

    def is_running(self, workflow_id: str) -> bool:
        lock = self._locks.get(workflow_id)
        return bool(lock and lock.locked())

    # ---------------------------------------------------------------------- run
    async def run(
        self,
        defn: WorkflowDefinition,
        context: dict[str, object] | None = None,
    ) -> WorkflowResult:
        """Execute ``defn`` exactly once at a time per workflow id."""

        if not defn.id:
            raise WorkflowError("workflow definition requires a non-empty id")

        lock = self._locks.setdefault(defn.id, asyncio.Lock())
        if lock.locked():
            raise WorkflowError(f"workflow {defn.id!r} is already running")

        async with lock:
            resume_event = asyncio.Event()
            if defn.id not in self._paused:
                resume_event.set()
            self._resume_events[defn.id] = resume_event

            try:
                await self._emit(
                    "workflow.started",
                    {
                        "workflow_id": defn.id,
                        "name": defn.name,
                        "initial": defn.initial,
                        "at": self.clock(),
                    },
                )

                try:
                    result = await self._execute(defn, dict(context or {}))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - engine boundary
                    result = WorkflowResult(
                        False, "FAILED", 0, f"{type(exc).__name__}: {exc}"
                    )

                name = "workflow.completed" if result.ok else "workflow.failed"
                await self._emit(
                    name,
                    {
                        "workflow_id": defn.id,
                        "final_state": result.final_state,
                        "steps_run": result.steps_run,
                        "error": result.error,
                        "at": self.clock(),
                    },
                )
                return result
            finally:
                self._resume_events.pop(defn.id, None)
                self._cancel.discard(defn.id)
                self._paused.discard(defn.id)

    # ----------------------------------------------------------------- execution
    async def _execute(
        self,
        defn: WorkflowDefinition,
        context: dict[str, object],
    ) -> WorkflowResult:
        step_map = {step.name: step for step in defn.steps}
        transitions = defn.transitions
        current = defn.initial
        steps_run = 0
        last_error = ""

        for _ in range(self.max_transitions):
            if defn.id in self._cancel:
                return WorkflowResult(False, "CANCELLED", steps_run, "workflow cancelled")

            event = self._resume_events.get(defn.id)
            if event is not None:
                await event.wait()
            if defn.id in self._cancel:
                return WorkflowResult(False, "CANCELLED", steps_run, "workflow cancelled")

            step = step_map.get(current)
            if step is None:
                if current in _FAILURE_STATES:
                    return WorkflowResult(
                        False,
                        current,
                        steps_run,
                        last_error or f"workflow ended in {current}",
                    )

                following = transitions.get(current)
                if following is None:
                    return WorkflowResult(True, current, steps_run)
                if following == defn.initial:
                    # A successful branch returned to the monitoring entry
                    # point: the workflow is done, not looping forever.
                    return WorkflowResult(True, following, steps_run)
                if steps_run == 0 or current == defn.initial:
                    current = following
                    continue
                return WorkflowResult(True, current, steps_run)

            await self._emit(
                "workflow.step",
                {
                    "workflow_id": defn.id,
                    "step": step.name,
                    "action": step.action,
                    "index": steps_run + 1,
                    "at": self.clock(),
                },
            )

            ok, error = await self._attempt_step(step, context, defn.id)
            steps_run += 1
            outcome = self._take_outcome(context)

            if not ok:
                last_error = error
                error_outcome = context.pop("error_outcome", None)
                following = self._next_state(
                    transitions,
                    current,
                    str(error_outcome) if error_outcome is not None else "FAILURE",
                    success=False,
                    context=context,
                )
                if following is None or following in _FAILURE_STATES:
                    return WorkflowResult(
                        False,
                        following or "FAILED",
                        steps_run,
                        error,
                    )
                current = following
                continue

            following = self._next_state(
                transitions, current, outcome or "SUCCESS", success=True, context=context
            )
            if following is None:
                return WorkflowResult(True, "SUCCESS", steps_run)
            current = following

        return WorkflowResult(
            False,
            "FAILED",
            steps_run,
            f"workflow exceeded maximum transitions ({self.max_transitions})",
        )

    async def _attempt_step(
        self,
        step: Step,
        context: dict[str, object],
        workflow_id: str,
    ) -> tuple[bool, str]:
        handler = self.handlers.get(step.action)
        if handler is None:
            return False, f"unknown action: {step.action!r}"

        last_error = ""
        attempts = max(0, step.retries) + 1
        for _ in range(attempts):
            if workflow_id in self._cancel:
                return False, "workflow cancelled"
            try:
                ok = await asyncio.wait_for(
                    self._invoke(handler, step, context), timeout=step.timeout
                )
            except TimeoutError:
                last_error = f"step {step.name!r} timed out after {step.timeout}s"
                continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - handlers are untrusted
                last_error = f"step {step.name!r} failed: {type(exc).__name__}: {exc}"
                continue
            if ok:
                return True, ""
            last_error = f"step {step.name!r} returned unsuccessful"

        return False, last_error

    async def _invoke(
        self,
        handler: Callable[[Step, dict], Awaitable[bool]],
        step: Step,
        context: dict[str, object],
    ) -> bool:
        outcome: object = handler(step, context)
        if inspect.isawaitable(outcome):
            outcome = await outcome
        return bool(outcome)

    def _next_state(
        self,
        transitions: dict[str, str],
        current: str,
        outcome: str,
        *,
        success: bool,
        context: dict[str, object],
    ) -> str | None:
        normalized = str(outcome).strip().upper()

        # 1. Try canonical key formats: "SRC:OUTCOME", "SRC.OUTCOME", "SRC->OUTCOME"
        target = _lookup_transition(transitions, current, normalized)
        if target is not None:
            return target

        # 2. On failure, try error_outcome from context (non-destructive)
        if not success:
            error_outcome = context.get("error_outcome")
            if error_outcome is not None:
                error_key = str(error_outcome).strip().upper()
                target = _lookup_transition(transitions, current, error_key)
                if target is not None:
                    return target
            # 3. Hardcoded failure fallback keys
            for failure_key in ("FAILED", "FAILURE"):
                target = _lookup_transition(transitions, current, failure_key)
                if target is not None:
                    return target
            # 4. Bare transition keys
            if "FAILURE" in transitions:
                return transitions["FAILURE"]
            if "FAILED" in transitions:
                return transitions["FAILED"]

        # 5. Bare current-state key (unconditional next step) — only on success.
        #    On failure, an implicit fallback to the current state's bare key
        #    would silently turn an error into a success, which is wrong.
        if success and current in transitions:
            return transitions[current]
        return None

    @staticmethod
    def _take_outcome(context: dict[str, object]) -> str | None:
        """Consume an outcome hint from the internal context copy."""
        found: str | None = None
        for key in ("outcome", "result", "state"):
            value = context.pop(key, None)
            if found is None and value is not None:
                found = str(value)
        return found

    async def _emit(self, name: str, payload: dict[str, object]) -> None:
        await _publish(self.bus, Event(name, payload))


__all__ = ["BusProtocol", "WorkflowEngine", "WorkflowResult"]
