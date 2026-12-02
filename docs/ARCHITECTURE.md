# Architecture

Fiction is a **modular monolith with strict internal boundaries** plus a
**plugin-based driver system**. There are no microservices and no giant
god-module.

```
CLI / future GUI
        │
   Automation API          (platform-independent contracts)
        │
   Runtime ── EventBus ── TaskManager ── Scheduler ── Registry
        │
   Workflow Engine ── Session Monitor ── Auth Challenge Detector
        │
   Driver contract (capability-gated)
        │
   Linux driver ─ Accessibility / Input / Screen backends
        │
   Optional plugins: browser, vision, AI, other platforms
```

## Layers

### Core (`fiction.core`)

- `runtime.Runtime` owns lifecycle, bus, tasks, registry and health.
- `event_bus.EventBus` delivers typed `Event`s to bounded async queues,
  suppresses duplicates in a short window, and isolates subscriber failures.
- `task_manager.TaskManager` tracks background tasks and cancels them cleanly.
- `scheduler.Scheduler` runs periodic async callbacks.
- `config.FictionConfig` loads defaults plus an optional file (JSON or a small
  YAML subset) and applies `FICTION_*` environment overrides.
- `lifecycle.Lifecycle` runs start hooks in order and stop hooks in reverse.

### Models (`fiction.models`)

Frozen dataclasses for events, sessions, applications and accessibility
elements. `SessionState` is the canonical session vocabulary:

`UNKNOWN`, `INITIALIZING`, `ACTIVE`, `EXPIRED`, `LOGGED_OUT`,
`AUTHENTICATION_REQUIRED`, `RECOVERING`, `FAILED`, `DISABLED`.

### Universal API (`fiction.api`)

`AutomationAPI` is the only surface callers should use. It checks capabilities
before delegating to the active driver and raises `UnsupportedCapability` when
an operation cannot be honoured. It never exposes raw third-party methods.

### Drivers (`fiction.platforms`)

`platforms.base.driver.Driver` defines the contract: connect/disconnect,
application discovery, accessibility inspection, element search, click, type,
scroll, screen inspection, session state, health. Each driver declares a
`CapabilitySet` derived from the real environment. Unsupported operations raise
rather than return fake success.

The Linux driver detects session protocol (X11/Wayland), desktop, distro,
accessibility bus presence, and available input/screenshot tools. It prefers
accessibility tree > native APIs > DOM > OCR > computer vision, and never
assumes `xdotool` works on Wayland.

### Monitoring (`fiction.monitoring`)

`state_detector.classify` maps signals to a session state with strict
distinctions: network failures are `UNKNOWN`, not `LOGGED_OUT`; 401/403 and
detected challenges are `AUTHENTICATION_REQUIRED`; 5xx is `FAILED`.

`session_monitor.SessionMonitor` polls a probe with adaptive exponential
backoff, deduplicates unchanged states, prevents overlapping checks, and emits
`session.state_changed` only on real transitions.

### Workflows (`fiction.workflows`)

A deterministic state machine. `definitions.session_recovery_workflow` encodes
the canonical recovery path. `engine.WorkflowEngine` runs steps with retries and
timeouts, prevents duplicate concurrent runs of the same workflow, and emits
lifecycle events. `recovery.RecoveryPolicy` provides bounded exponential retry.

### Authentication (`fiction.authentication`)

`challenge_detector` identifies OTP/MFA/captcha/login challenges and always sets
`requires_user_action`. `manager.AuthenticationManager` notifies the user and
waits for an injected resolver. It never extracts, stores, or transmits codes.

### Storage (`fiction.storage`)

SQLite only. Versioned schema with idempotent migrations. Repositories persist
sessions, events and workflow state. There are deliberately no columns for
passwords, OTPs, cookies or secrets.

### Security (`fiction.security`)

Redaction, environment-only secret access, default-deny permissions, and a
JSONL audit log. `communication` adapters reuse a bounded retry policy and
redaction; the SSH gateway refuses unknown hosts and offers no arbitrary command
execution.

## Boundaries that matter

- Core must import and run with no optional packages installed.
- Drivers never import the workflow engine or UI.
- The workflow engine depends on contracts, not on a specific driver.
- Optional AI/vision/browser features sit behind interfaces and degrade to
  `UnsupportedCapability` or a disabled state.

## Deliberate non-goals (for now)

Microservices, a workflow DSL with arbitrary code execution, continuous
screenshots, per-click AI inference, automatic model/browser downloads, and
claims of platform support that are not implemented.
