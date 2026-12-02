# Cross-Platform Expansion Milestone

**Date:** December 2, 2026  
**Scope:** Platform abstraction layer with 5 drivers (Linux, Windows, MacOS, iOS, Android)  
**Goal:** Coherent testable foundation with platform-specific heuristics

## Architecture

### Core Runtime (`src/fiction/core/runtime.py`)

The runtime auto-detects the platform and wires the appropriate driver class:

```python
platform_map: dict[str, type] = {
    "linux": LinuxDriver,
    "windows": WindowsDriver,
    "darwin": MacOSDriver,  # macOS reports as "darwin"
    "ios": IOSDriver,
    "android": AndroidDriver,
}
```

### Driver ABC (`src/fiction/platforms/base/driver.py`)

The abstract base contract with 11 async methods:

- `connect()` / `disconnect()`
- `health()`
- `discover_applications()`
- `open_application(app_id)`
- `find_element()`
- `click()`
- `type_text()`
- `scroll()`
- `inspect_accessibility_tree()`
- `get_session_state()`
- `inspect_screen()`

### Capability Gating (`src/fiction/platforms/base/capabilities.py`)

Each driver exposes honest features via `CapabilitySet` with a `_compute_capabilities()` method that inspects available tools:

```python
capabilities = CapabilitySet(frozenset())  # Base class
# Driver subclasses override with platform-specific heuristics
```

## Platform Drivers

### Linux (`src/fiction/platforms/linux/driver.py`)

**Capabilities:**
- `evdev` input via `LinuxInputBackend`
- `wayland` or `x11` accessibility via `LinuxAccessibilityBackend`
- `xdo` screen inspection via `LinuxScreenBackend`

**Heuristics:**
- Detects `wayland` or `x11` via `which("wayland")` or `which("x11")`
- Composes capabilities from backend availability

### Windows (`src/fiction/platforms/windows/driver.py`)

**Capabilities:**
- `uia` automation via `pywin32`
- `win32gui` screen inspection
- `shutil` for file operations

**Heuristics:**
- Detects `pywin32` and `pynput` availability
- Maps to `uia` and `win32gui` capabilities

### MacOS (`src/fiction/platforms/macos/driver.py`)

**Capabilities:**
- `cocoa` automation via `PyObjC`
- `quartz` screen inspection
- `nsapplication` app discovery

**Heuristics:**
- Detects `PyObjC` availability
- Maps to `cocoa` and `quartz` capabilities

### iOS (`src/fiction/platforms/ios/driver.py`)

**Capabilities:**
- `uiautomation2` via Uiautomator2 (iOS support)
- Touch-based input
- `xctest` for native app control

**Heuristics:**
- Detects `uiautomator2` availability
- Maps to `uiautomation2` capability

### Android (`src/fiction/platforms/android/driver.py`)

**Capabilities:**
- `uiautomation2` via Uiautomator2
- Touch-based input
- `adb` for shell access

**Heuristics:**
- Detects `uiautomator2` and `adb` availability
- Maps to `uiautomation2` and `adbshell` capabilities

## Test Coverage

### Linux Driver Tests (`tests/platforms/test_linux.py`)

- **10 tests** covering:
  - Capability honesty without tools
  - Backend composition
  - Platform detection
  - Application discovery
  - Element interaction

### Plugin System Tests (`tests/unit/test_plugins.py`)

- **6 tests** for manifest, contracts, loader, and manager

### Total Suite: 78 tests passing**

## CLI Entry Point

The CLI (`src/fiction/cli.py`) provides subcommands:

- `fiction version` — Runtime version
- `fiction doctor` — Platform-aware health report
- `fiction apps --app <id>` — Dict-based app filtering

## File Structure

```
src/fiction/
├── core/
│   ├── runtime.py          # Platform auto-detection
│   ├── config.py           # FictionConfig
│   ├── event_bus.py        # Event system
│   ├── lifecycle.py        # Lifecycle hooks
│   ├── registry.py         # Registry pattern
│   ├── task_manager.py     # Async task orchestration
│   └── exceptions.py        # FictionError
├── platforms/
│   ├── base/
│   │   ├── driver.py       # Driver ABC
│   │   ├── capabilities.py # CapabilitySet
│   │   ├── input.py        # InputBackend
│   │   ├── accessibility.py# AccessibilityBackend
│   │   └── screen.py       # ScreenBackend
│   ├── linux/
│   │   ├── driver.py       # LinuxDriver
│   │   ├── applications.py # Linux app discovery
│   │   ├── environment.py  # Env wiring
│   │   ├── input.py        # LinuxInputBackend
│   │   ├── accessibility.py
│   │   └── screen.py
│   ├── windows/
│   │   ├── driver.py       # WindowsDriver
│   │   └── applications.py
│   ├── macos/
│   │   ├── driver.py       # MacOSDriver
│   │   └── applications.py
│   ├── ios/
│   │   └── driver.py       # IOSDriver
│   └── android/
│       ├── driver.py       # AndroidDriver
│       └── applications.py
├── plugins/
│   ├── manifest.py
│   ├── contracts.py
│   ├── loader.py
│   └── manager.py
├── monitoring/
│   ├── monitor.py
│   ├── session_monitor.py
│   ├── state_detector.py
│   └── health.py
├── workflows/
│   ├── state_machine.py
│   ├── engine.py
│   ├── transitions.py
│   ├── definitions.py
│   └── recovery.py
└── authentication/
    ├── challenge_detector.py
    └── manager.py

tests/
├── platforms/
│   └── test_linux.py       # 10 tests
└── unit/
    └── test_plugins.py     # 6 tests
```

## Key Design Decisions

### 1. Dict-Based Application Objects

Applications are discovered as dicts from `_apps_async`, filtered by `.get("id")` for CLI subcommands:

```python
apps = await driver.discover_applications()
app = apps.get("btop")  # Dict-based filtering
```

### 2. Plugin System by Orchestrator

A manifest-driven plugin system avoids file overlap:

- **Manifest:** Registry of platform-specific drivers
- **Contracts:** Frozen-slot dataclasses for shared events
- **Loader:** Dynamic class instantiation
- **Manager:** Lifecycle orchestration

### 3. Event Frozen Slots

Shared contracts use frozen slots with defaults:

```python
Event(
    name: str,
    payload: dict[str, Any],
    source: str = "",
    timestamp: float = time.time()
)
```

### 4. Runtime Auto-Detection

The runtime wires platform detection to auto-select the driver:

```python
runtime = Runtime()
runtime._select_driver()  # Auto-selects based on `platform.system()`
```

### 5. Platform Map

A dict mapping OS names (including `"darwin"` for MacOS) to driver classes:

```python
platform_map: dict[str, type] = {
    "linux": LinuxDriver,
    "windows": WindowsDriver,
    "darwin": MacOSDriver,
    "ios": IOSDriver,
    "android": AndroidDriver,
}
```

## Milestone Deliverables

- **5 platform drivers** with honest capability exposure
- **3 backend modules** (input, accessibility, screen) for Linux composition
- **Plugin system** for orchestrator-driven discovery
- **Event system** with frozen slots
- **Runtime wiring** for auto-detection
- **CLI subcommands** (`version`, `doctor`, `apps`)
- **78 passing tests** with clean lint

## Next Steps

1. **Expand test coverage** for Windows and MacOS platforms
2. **Add platform-specific application discovery** heuristics
3. **Wire CLI subcommands** for cross-platform smoke tests
4. **Document platform-specific quirks** in `docs/PLATFORMS.md`

---

*Generated from 30-minute sprint foundation*
