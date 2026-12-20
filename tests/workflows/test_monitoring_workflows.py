"""Contract tests for monitoring, authentication and workflow execution."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from fiction.authentication.challenge_detector import Challenge, detect_challenge
from fiction.authentication.manager import AuthenticationManager
from fiction.core.exceptions import WorkflowError
from fiction.models.events import Event
from fiction.models.sessions import SessionState
from fiction.monitoring.health import HealthMonitor
from fiction.monitoring.session_monitor import SessionMonitor
from fiction.monitoring.state_detector import DetectionSignals, classify, is_terminal
from fiction.workflows.definitions import Step, WorkflowDefinition, session_recovery_workflow
from fiction.workflows.engine import WorkflowEngine
from fiction.workflows.recovery import RecoveryPolicy
from fiction.workflows.state_machine import StateMachine
from fiction.workflows.transitions import validate_transition


class FakeBus:
    def __init__(self) -> None:
        self.events: list[Event] = []

    async def publish(self, event: Event) -> None:
        self.events.append(event)

    def names(self) -> list[str]:
        return [event.name for event in self.events]


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 1.0
        return self.now


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Signal classification
# ---------------------------------------------------------------------------
def test_classify_matrix() -> None:
    assert classify(DetectionSignals(http_status=401)) is SessionState.AUTHENTICATION_REQUIRED
    assert classify(DetectionSignals(http_status=403)) is SessionState.AUTHENTICATION_REQUIRED
    assert classify(DetectionSignals(http_status=500)) is SessionState.FAILED
    assert classify(DetectionSignals(http_status=503)) is SessionState.FAILED
    assert classify(DetectionSignals(auth_error=True)) is SessionState.AUTHENTICATION_REQUIRED
    assert (
        classify(DetectionSignals(challenge_present=True))
        is SessionState.AUTHENTICATION_REQUIRED
    )
    assert classify(DetectionSignals(network_error=True)) is SessionState.UNKNOWN
    assert classify(DetectionSignals(network_error=True)) is not SessionState.LOGGED_OUT
    assert classify(DetectionSignals(http_status=200)) is SessionState.ACTIVE
    assert classify(DetectionSignals(http_status=204)) is SessionState.ACTIVE
    assert classify(DetectionSignals()) is SessionState.UNKNOWN


def test_classify_explicit_state_wins_and_validates() -> None:
    signals = DetectionSignals(
        http_status=500, network_error=True, explicit_state="ACTIVE"
    )
    assert classify(signals) is SessionState.ACTIVE
    assert classify(DetectionSignals(explicit_state="disabled")) is SessionState.DISABLED
    # Invalid explicit values fall through to the normal rules.
    assert classify(DetectionSignals(http_status=200, explicit_state="nonsense")) is (
        SessionState.ACTIVE
    )


def test_terminal_states() -> None:
    assert is_terminal(SessionState.LOGGED_OUT)
    assert is_terminal(SessionState.DISABLED)
    assert not is_terminal(SessionState.ACTIVE)
    assert not is_terminal(SessionState.AUTHENTICATION_REQUIRED)


# ---------------------------------------------------------------------------
# Session monitor
# ---------------------------------------------------------------------------
def test_monitor_deduplicates_state_change_events() -> None:
    async def scenario() -> None:
        bus = FakeBus()
        clock = FakeClock()
        script = [
            DetectionSignals(http_status=200),
            DetectionSignals(http_status=200),
            DetectionSignals(http_status=401),
            DetectionSignals(http_status=403),
            DetectionSignals(http_status=500),
            DetectionSignals(http_status=200),
        ]
        index = 0

        async def probe() -> DetectionSignals:
            nonlocal index
            signal = script[index]
            index += 1
            return signal

        monitor = SessionMonitor(
            bus,
            session_id="s1",
            application="demo",
            probe=probe,
            clock=clock,
        )

        states = [await monitor.check_once() for _ in range(len(script))]

        assert states == [
            SessionState.ACTIVE,
            SessionState.ACTIVE,
            SessionState.AUTHENTICATION_REQUIRED,
            SessionState.AUTHENTICATION_REQUIRED,
            SessionState.FAILED,
            SessionState.ACTIVE,
        ]
        assert monitor.checks == len(script)
        assert monitor.last_checked is not None
        assert len(bus.events) == 4
        assert all(event.name == "session.state_changed" for event in bus.events)
        assert all(
            set(event.payload) == {
                "old",
                "new",
                "session_id",
                "application",
                "requires_user_action",
            }
            for event in bus.events
        )
        auth_event = bus.events[1]
        assert auth_event.payload["new"] is SessionState.AUTHENTICATION_REQUIRED
        assert auth_event.payload["requires_user_action"] is True
        assert bus.events[3].payload["requires_user_action"] is False

    run(scenario())


def test_monitor_adaptive_backoff_and_reset() -> None:
    async def scenario() -> None:
        bus = FakeBus()
        responses = [
            DetectionSignals(http_status=200),
            DetectionSignals(network_error=True),
            DetectionSignals(network_error=True),
            DetectionSignals(http_status=500),
            DetectionSignals(network_error=True),
            DetectionSignals(http_status=200),
        ]
        index = 0

        async def probe() -> DetectionSignals:
            nonlocal index
            signal = responses[index]
            index += 1
            return signal

        monitor = SessionMonitor(
            bus,
            session_id="s",
            application="app",
            probe=probe,
            poll_interval=1.0,
            max_backoff=8.0,
        )
        assert monitor.interval == 1.0

        await monitor.check_once()  # ACTIVE resets
        assert monitor.interval == 1.0
        await monitor.check_once()  # UNKNOWN doubles
        assert monitor.interval == 2.0
        await monitor.check_once()  # UNKNOWN doubles
        assert monitor.interval == 4.0
        await monitor.check_once()  # FAILED doubles
        assert monitor.interval == 8.0
        await monitor.check_once()  # capped
        assert monitor.interval == 8.0
        await monitor.check_once()  # ACTIVE resets
        assert monitor.interval == 1.0

    run(scenario())


def test_monitor_prevents_overlapping_checks_and_stops_cleanly() -> None:
    async def scenario() -> None:
        bus = FakeBus()
        entered = asyncio.Event()
        gate = asyncio.Event()
        calls = 0

        async def probe() -> DetectionSignals:
            nonlocal calls
            calls += 1
            entered.set()
            await gate.wait()
            return DetectionSignals(http_status=200)

        monitor = SessionMonitor(
            bus, session_id="s", application="app", probe=probe, poll_interval=0.01
        )

        first = asyncio.create_task(monitor.check_once())
        await entered.wait()
        second = asyncio.create_task(monitor.check_once())
        await asyncio.sleep(0)

        assert not second.done()
        assert calls == 1

        gate.set()
        await asyncio.gather(first, second)
        assert calls == 2
        assert len(bus.events) == 1  # only the first check changed state

        await monitor.start()
        await asyncio.sleep(0.03)
        await monitor.stop()
        assert monitor.running is False
        assert monitor.checks >= 3

    run(scenario())


# ---------------------------------------------------------------------------
# State machine and transition table
# ---------------------------------------------------------------------------
def test_state_machine_records_history_and_rejects_invalid() -> None:
    machine = StateMachine("A", {"A": ("B",), "B": ("C",)})
    assert machine.state == "A"
    assert machine.can("B")
    assert not machine.can("C")
    assert machine.to("B") == "B"
    assert machine.history == ["A", "B"]
    assert machine.to("C") == "C"
    assert machine.history == ["A", "B", "C"]

    with pytest.raises(WorkflowError):
        machine.to("A")


def test_transition_table_validation() -> None:
    assert validate_transition(SessionState.ACTIVE, SessionState.LOGGED_OUT)
    assert validate_transition("ACTIVE", "EXPIRED")
    assert not validate_transition(SessionState.DISABLED, SessionState.ACTIVE)
    assert not validate_transition("NOPE", "ACTIVE")


# ---------------------------------------------------------------------------
# Workflow engine
# ---------------------------------------------------------------------------
def _one_step_definition(action: str = "work", retries: int = 0, timeout: float = 5.0):
    return WorkflowDefinition(
        id=f"test:{action}:{retries}:{timeout}",
        name="test",
        initial="START",
        steps=(Step("START", action, {}, timeout=timeout, retries=retries),),
        transitions={"START": "DONE"},
    )


def test_workflow_happy_path_with_fake_handlers() -> None:
    async def scenario() -> None:
        bus = FakeBus()
        seen: list[str] = []

        async def handler(step: Step, context: dict) -> bool:
            seen.append(step.name)
            return True

        engine = WorkflowEngine(bus, handlers={"work": handler})
        result = await engine.run(_one_step_definition(), context={"application": "demo"})

        assert result.ok is True
        assert result.final_state == "DONE"
        assert result.steps_run == 1
        assert result.error == ""
        assert seen == ["START"]
        assert bus.names() == ["workflow.started", "workflow.step", "workflow.completed"]

    run(scenario())


def test_session_recovery_workflow_active_path() -> None:
    async def scenario() -> None:
        bus = FakeBus()

        async def handler(step: Step, context: dict) -> bool:
            if step.action == "check_session":
                context["outcome"] = "ACTIVE"
            return True

        handlers: dict[str, Callable[[Step, dict[str, Any]], Awaitable[bool]]] = {
            action: handler
            for action in {
                "check_session",
                "continue_monitoring",
                "retry_check",
                "open_application",
                "detect_auth_challenge",
                "wait_for_authentication",
                "verify_session",
                "recover",
            }
        }
        definition = session_recovery_workflow("demo")
        engine = WorkflowEngine(bus, handlers=handlers)
        result = await engine.run(definition, {"application": "demo"})

        assert result.ok is True
        assert result.final_state == "MONITORING"
        assert result.steps_run == 2
        assert bus.events[0].name == "workflow.started"
        assert bus.events[-1].name == "workflow.completed"

    run(scenario())


def test_workflow_retries_then_succeeds() -> None:
    async def scenario() -> None:
        attempts = 0

        async def flaky(step: Step, context: dict) -> bool:
            nonlocal attempts
            attempts += 1
            return attempts >= 2

        engine = WorkflowEngine(FakeBus(), handlers={"flaky": flaky})
        result = await engine.run(_one_step_definition("flaky", retries=1))

        assert attempts == 2
        assert result.ok is True
        assert result.steps_run == 1
        assert result.final_state == "DONE"

    run(scenario())


def test_workflow_timeout_failure() -> None:
    async def scenario() -> None:
        async def slow(step: Step, context: dict) -> bool:
            await asyncio.sleep(0.2)
            return True

        bus = FakeBus()
        engine = WorkflowEngine(bus, handlers={"slow": slow})
        result = await engine.run(_one_step_definition("slow", timeout=0.01))

        assert result.ok is False
        assert result.steps_run == 1
        assert "timed out" in result.error
        assert bus.names()[-1] == "workflow.failed"

    run(scenario())


def test_workflow_unknown_action_fails_without_crashing() -> None:
    async def scenario() -> None:
        engine = WorkflowEngine(FakeBus(), handlers={})
        result = await engine.run(_one_step_definition("missing"))
        assert result.ok is False
        assert "unknown action" in result.error

    run(scenario())


def test_workflow_duplicate_concurrent_run_raises() -> None:
    async def scenario() -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def blocking(step: Step, context: dict) -> bool:
            started.set()
            await release.wait()
            return True

        engine = WorkflowEngine(FakeBus(), handlers={"work": blocking})
        definition = _one_step_definition()

        task = asyncio.create_task(engine.run(definition))
        await started.wait()

        with pytest.raises(WorkflowError):
            await engine.run(definition)

        release.set()
        result = await task
        assert result.ok is True

    run(scenario())


def test_workflow_cancel_stops_before_next_step() -> None:
    async def scenario() -> None:
        started = asyncio.Event()

        async def handler(step: Step, context: dict) -> bool:
            started.set()
            await asyncio.sleep(0.05)
            return True

        engine = WorkflowEngine(FakeBus(), handlers={"work": handler})
        definition = _one_step_definition()
        task = asyncio.create_task(engine.run(definition))
        await started.wait()
        engine.cancel(definition.id)

        result = await task
        assert result.ok is False
        assert result.final_state == "CANCELLED"
        assert result.steps_run == 1

    run(scenario())


def test_recovery_policy_backoff_with_injected_sleep() -> None:
    async def scenario() -> None:
        bus = FakeBus()
        sleeps: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            sleeps.append(seconds)

        policy = RecoveryPolicy(bus, max_attempts=3, backoff=1.0, sleep=fake_sleep)

        assert await policy.should_retry(1) is True
        assert await policy.should_retry(2) is True
        assert await policy.should_retry(3) is False

        assert await policy.delay(1) == 1.0
        assert await policy.delay(2) == 2.0
        assert await policy.delay(3) == 4.0
        assert sleeps == [1.0, 2.0, 4.0]
        assert bus.names()
        assert all(name == "workflow.recovery" for name in bus.names())

    run(scenario())


# ---------------------------------------------------------------------------
# Authentication safety
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("text", "url", "kind"),
    [
        ("Please verify your email", "", "verification"),
        ("Enter the one-time code", "", "otp"),
        ("Your OTP is required", "", "otp"),
        ("Use 2FA to continue", "", "2fa"),
        ("Complete the captcha", "", "captcha"),
        ("Sign in to continue", "", "login"),
        ("", "https://example.test/challenge/captcha", "captcha"),
        ("Nothing to see here", "https://example.test/home", None),
        ("123456", "https://example.test/home", None),
    ],
)
def test_challenge_detection_markers(text: str, url: str, kind: str | None) -> None:
    challenge = detect_challenge(text, url)
    if kind is None:
        assert challenge is None
    else:
        assert challenge is not None
        assert challenge.kind == kind
        assert challenge.requires_user_action is True


def test_challenge_never_stores_codes() -> None:
    challenge = detect_challenge("Enter the one-time code 123456")
    assert challenge is not None
    assert {field.name for field in fields(Challenge)} == {"kind", "requires_user_action"}
    assert "123456" not in repr(challenge)
    assert not hasattr(challenge, "code")


def test_authentication_manager_emits_and_awaits_resolver() -> None:
    async def scenario() -> None:
        bus = FakeBus()
        seen: list[Challenge] = []

        async def resolver(challenge: Challenge) -> bool:
            seen.append(challenge)
            return True

        manager = AuthenticationManager(bus, resolver=resolver, timeout=1.0)
        assert await manager.handle(Challenge("otp"), session_id="s", application="app")

        assert seen == [Challenge("otp")]
        assert bus.names() == ["session.authentication_required"]
        payload = bus.events[0].payload
        assert payload["kind"] == "otp"
        assert payload["session_id"] == "s"
        assert payload["application"] == "app"
        assert "code" not in payload

    run(scenario())


def test_authentication_manager_timeout_raises_workflow_error() -> None:
    async def scenario() -> None:
        async def resolver(challenge: Challenge) -> bool:
            await asyncio.sleep(0.2)
            return True

        manager = AuthenticationManager(FakeBus(), resolver=resolver, timeout=0.01)
        with pytest.raises(WorkflowError, match="timed out"):
            await manager.handle(Challenge("captcha"))

    run(scenario())


# ---------------------------------------------------------------------------
# Health aggregation
# ---------------------------------------------------------------------------
def test_health_monitor_snapshot() -> None:
    health = HealthMonitor()
    assert health.healthy is True
    health.set("browser", True)
    health.set("network", False)
    assert health.healthy is False
    assert health.snapshot() == {"browser": True, "network": False}
    assert health.unhealthy() == ["network"]

    snapshot = health.snapshot()
    snapshot["browser"] = False
    assert health.snapshot()["browser"] is True
