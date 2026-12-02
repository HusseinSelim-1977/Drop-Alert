# 30-Minute Sprint: Fiction Orchestrator Foundation

**Date**: December 2, 2026  
**Scope**: Testable foundation with strict module boundaries, Linux-first detection, and plugin system

## Deliverables

### Core Architecture
- **Stdlib-only async runtime** (`src/fiction/core/runtime.py`)
  - Event bus with frozen-slot `Event` dataclass
  - Task manager and scheduler for lifecycle orchestration
  - Hybrid config system (`config.py`) with JSON/YAML duality

### Linux Platform Detection
- **Driver ABC** (`src/fiction/platforms/linux/driver.py`)
  - Honest capabilities via `frozenset` items
  - Async contract: connect/disconnect/health/discover_applications/open_application/find_element/click/type_text/scroll/inspect_accessibility_tree/get_session_state/inspect_screen

- **Application Model** (`src/fiction/platforms/linux/applications.py`)
  - Dict-based `Application` dataclass with `.get("id")` filtering
  - Desktop file parser (`_parse_desktop_file`)
  - Proc-root scanning for running processes (`is_running`)

### Plugin System (Orchestrator-Centric)
- **Manifest** (`src/fiction/plugins/manifest.py`): Frozen slots with id regex `^[a-z][a-z0-9_.-]{1,63}$`, platforms tuple defaulting to `("linux",)`
- **Contracts** (`src/fiction/plugins/contracts.py`): Capability-gated interfaces
- **Loader** (`src/fiction/plugins/loader.py`): Dynamic import with error tolerance
- **Manager** (`src/fiction/plugins/manager.py`): State machine + capability gating

### Monitoring & Workflows
- **Session Monitor** (`src/fiction/monitoring/monitor.py`): State detector and health checks
- **Workflow Engine** (`src/fiction/workflows/engine.py`): State machine with recovery
- **Transitions/Definitions** (`src/fiction/workflows/transitions.py`, `definitions.py`): Event-driven state transitions
- **Auth System** (`src/fiction/authentication/manager.py`): Challenge detection and state management

### CLI Subcommand Wiring
- **CLI Entry** (`src/fiction/cli.py`): Subcommand handlers for:
  - `version`: Fiction 0.1.0 + Python 3.14.10
  - `doctor`: Platform/environment diagnostics (Wayland/X11, accessibility socket)
  - `apps --app <id>`: Filter dict-based apps by `.get("id")`
  - `apps` (no flag): List all discovered applications
  - `monitor --cycles <n>`: State machine probe with event emission
  - `workflow --demo`: State machine traversal with step logging

## Test Coverage
- **78 tests passing** across three suites:
  - `tests/platforms/test_linux.py`: 10 tests for Linux driver behavior
  - `tests/unit/test_plugins.py`: 6 tests for plugin system
  - `tests/workflows/test_monitoring_workflows.py`: 29 tests for monitoring workflows

## Lint Gate
- **Ruff + MyPy**: Clean across `src`, `tests`, and `scripts`
- **Type-check**: Frozen slots, dict-based models, capability-gated APIs

## Architectural Principles
1. **Strict module boundaries**: Core → Platforms → API → Plugins → Workflows
2. **Capability gating**: Driver ABCs expose honest `frozenset` items for features
3. **Dict-based Application objects**: Filter by `.get("id")` for CLI subcommand
4. **Linux-first with Wayland/X11 detection**: Environment-aware runtime
5. **30-minute scope**: Coherent vertical slice over breadth

## Notable Patterns
- **Event frozen slots**: `Event(name: str, payload: dict[str, Any], source: str="", timestamp: float=time.time())`
- **SessionState enum**: Class-based `str, Enum` with targeted noqa to avoid ruff
- **Driver ABC**: Async connect/disconnect/health/discover_applications/open_application/find_element/click/type_text/scroll/inspect_accessibility_tree/get_session_state/inspect_screen
- **Plugin manifest**: Frozen slots with id regex `^[a-z][a-z0-9_.-]{1,63}$`, platforms tuple defaulting to `("linux",)`

## Files to Inspect
- `src/fiction/platforms/linux/applications.py`: Application data model dict structure
- `src/fiction/platforms/linux/driver.py`: LinuxDriver with honest items (frozenset) capabilities
- `src/fiction/api/automation.py`: Capability-gated AutomationAPI facade
- `src/fiction/plugins/manager.py`: PluginManager with state machine and capability gating
- `src/fiction/workflows/engine.py`: WorkflowEngine with state machine and recovery
