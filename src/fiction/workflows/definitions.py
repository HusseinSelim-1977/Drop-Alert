"""Workflow definitions are inert data consumed by :mod:`fiction.workflows.engine`."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Step:
    """One unit of work inside a workflow."""

    name: str
    action: str
    params: dict = field(default_factory=dict)
    timeout: float = 30.0
    retries: int = 0


@dataclass(frozen=True)
class WorkflowDefinition:
    """A deterministic workflow graph.

    ``transitions`` keys are either a bare step name (unconditional next step)
    or ``"STEP_NAME:OUTCOME"`` for an outcome-specific branch.  Plain outcome
    states such as ``"SUCCESS"`` and ``"FAILURE"`` may also be keys.
    """

    id: str
    name: str
    initial: str
    steps: tuple[Step, ...] = ()
    transitions: dict[str, str] = field(default_factory=dict)


def session_recovery_workflow(app_id: str) -> WorkflowDefinition:
    """Build the standard session recovery workflow for ``app_id``."""

    steps = (
        Step("CHECK_SESSION", "check_session", {"application": app_id}, retries=1),
        Step("CONTINUE_MONITORING", "continue_monitoring", {"application": app_id}),
        Step("RETRY_CHECK", "retry_check", {"application": app_id}, retries=1),
        Step("OPEN_APPLICATION", "open_application", {"application": app_id}),
        Step("DETECT_AUTH_CHALLENGE", "detect_auth_challenge", {"application": app_id}),
        Step(
            "WAIT_FOR_AUTHENTICATION",
            "wait_for_authentication",
            {"application": app_id},
            timeout=300.0,
        ),
        Step("VERIFY_SESSION", "verify_session", {"application": app_id}, retries=2),
        Step("RECOVERY", "recover", {"application": app_id}, retries=1),
    )

    transitions = {
        # Entry: the initial state is not a runnable step.
        "MONITORING": "CHECK_SESSION",
        # Healthy session: keep monitoring and finish successfully.
        "CHECK_SESSION:ACTIVE": "CONTINUE_MONITORING",
        "CHECK_SESSION:SUCCESS": "CONTINUE_MONITORING",
        "CONTINUE_MONITORING": "SUCCESS",
        # Transient failure: probe again.
        "CHECK_SESSION:UNKNOWN": "RETRY_CHECK",
        "RETRY_CHECK": "CHECK_SESSION",
        # Logged out, expired or challenged: open the app and authenticate.
        "CHECK_SESSION:LOGGED_OUT": "OPEN_APPLICATION",
        "CHECK_SESSION:AUTHENTICATION_REQUIRED": "OPEN_APPLICATION",
        "CHECK_SESSION:EXPIRED": "OPEN_APPLICATION",
        "OPEN_APPLICATION": "DETECT_AUTH_CHALLENGE",
        "DETECT_AUTH_CHALLENGE:NO_CHALLENGE": "VERIFY_SESSION",
        "DETECT_AUTH_CHALLENGE:CHALLENGE": "WAIT_FOR_AUTHENTICATION",
        "DETECT_AUTH_CHALLENGE": "WAIT_FOR_AUTHENTICATION",
        "WAIT_FOR_AUTHENTICATION": "VERIFY_SESSION",
        "VERIFY_SESSION:ACTIVE": "SUCCESS",
        "VERIFY_SESSION:SUCCESS": "SUCCESS",
        "VERIFY_SESSION:LOGGED_OUT": "RECOVERY",
        "VERIFY_SESSION:AUTHENTICATION_REQUIRED": "RECOVERY",
        "VERIFY_SESSION:FAILED": "RECOVERY",
        "VERIFY_SESSION:FAILURE": "RECOVERY",
        # Hard failures run the recovery action once, then fail.
        "CHECK_SESSION:FAILED": "RECOVERY",
        "CHECK_SESSION:FAILURE": "RECOVERY",
        "RECOVERY": "FAILURE",
        # SUCCESS loops back to the monitoring entry point; the engine treats
        # reaching the initial state after work as a successful stop.
        "SUCCESS": "MONITORING",
        "FAILURE": "FAILURE",
    }

    return WorkflowDefinition(
        id=f"session_recovery:{app_id}",
        name="Session recovery",
        initial="MONITORING",
        steps=steps,
        transitions=transitions,
    )


__all__ = ["Step", "WorkflowDefinition", "session_recovery_workflow"]
