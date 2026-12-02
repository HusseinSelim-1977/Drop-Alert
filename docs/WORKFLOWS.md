# Workflows

A workflow is a **deterministic state machine**. There is no arbitrary code
execution, no hidden AI step, and no per-transition user instruction once the
workflow is configured and enabled.

## Canonical recovery flow

```
MONITORING
  └─ CHECK_SESSION
       ├─ ACTIVE ─────────────────────────► CONTINUE_MONITORING
       ├─ UNKNOWN ────────────────────────► RETRY_CHECK
       └─ LOGGED_OUT / AUTHENTICATION_REQUIRED
            └─ OPEN_APPLICATION
                 └─ DETECT_AUTH_CHALLENGE
                      └─ WAIT_FOR_AUTHENTICATION
                           └─ VERIFY_SESSION
                                ├─ SUCCESS ─► MONITORING
                                └─ FAILURE ─► RECOVERY
```

`definitions.session_recovery_workflow("app-id")` produces this definition.

## Running it

```python
import asyncio
from fiction.core.runtime import Runtime
from fiction.workflows.definitions import session_recovery_workflow
from fiction.workflows.engine import WorkflowEngine

async def main() -> None:
    runtime = Runtime()
    await runtime.start()
    engine = WorkflowEngine(runtime.bus)  # add handlers for real actions
    result = await engine.run(session_recovery_workflow("example"))
    print(result.ok, result.final_state, result.steps_run)
    await runtime.stop()

asyncio.run(main())
```

`fiction workflow --app demo --demo` runs the same definition with demo
handlers so the state machine can be observed end to end.

## Guarantees

- **No duplicate concurrent runs** of the same workflow id; the second attempt
  raises `WorkflowError`.
- **Timeouts and retries** are enforced per step.
- **Cancellation** and **pause/resume** flags are supported.
- **History** is emitted as events (`workflow.started`, `workflow.step`,
  `workflow.completed`, `workflow.failed`).
- An unknown action fails the workflow honestly; it never reports success.

## Recovery

`RecoveryPolicy` provides bounded exponential backoff (`max_attempts`,
`recovery_backoff`) and emits `workflow.recovery`. Recovery workflows for a
session are deduplicated by session id so a flapping service cannot spawn
parallel login attempts.

## Coming later

A declarative file format for custom workflows and a small set of reusable
actions ship after the Phase 1 foundation. Until then, define workflows in code
with `WorkflowDefinition` and `Step`.
