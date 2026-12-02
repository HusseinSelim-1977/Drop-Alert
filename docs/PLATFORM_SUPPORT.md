# Platform support

Capabilities are declared by each driver from the **real** environment. A
driver that cannot perform an operation raises `UnsupportedCapability` instead
of pretending.

## Linux (implemented, first-class)

- Detects X11 vs Wayland from `XDG_SESSION_TYPE`, `WAYLAND_DISPLAY`, `DISPLAY`.
- Detects desktop (`XDG_CURRENT_DESKTOP`) and distribution (`/etc/os-release`).
- Discovers applications from `.desktop` files and reports running state via
  `/proc`.
- Detects accessibility bus availability **without** importing `pyatspi`.
- Reports input/screen capabilities only when a suitable backend exists
  (`ydotool`, `wtype`, `xdotool`, `grim`, `scrot`, `import`).
- Never assumes `xdotool` works on Wayland; never requires root.

Backends that are not present remain unavailable. This is deliberate honesty,
not a missing feature hidden behind a fake success.

## Windows (planned, Phase 10)

UI Automation via `pywinauto`. Separate driver with its own capability set.

## Android (planned, Phase 10)

ADB + UIAutomator2/Appium. Separate driver, device metadata in storage.

## macOS / iOS (planned, Phase 10)

macOS via Accessibility APIs; iOS via XCTest/XCUITest and officially supported
mechanisms only. Apple restrictions are respected; unsupported operations are
declared unsupported.

## Adding a driver

1. Subclass `fiction.platforms.base.driver.Driver`.
2. Set `id`, `name`, and a `CapabilitySet` derived from detection.
3. Implement the async contract; raise `UnsupportedCapability` for anything the
   platform cannot do.
4. Add platform tests with injected environment values.

## Capability matrix

| Capability | Linux | Windows | Android | macOS | iOS |
| --- | --- | --- | --- | --- | --- |
| Application discovery | yes | planned | planned | planned | planned |
| Window management | partial | planned | n/a | planned | n/a |
| Accessibility tree | if bus | planned | planned | planned | planned |
| Input | if tool | planned | planned | planned | planned |
| Screen capture | if tool | planned | planned | planned | planned |
| Browser automation | Phase 4 | Phase 10 | Phase 10 | Phase 10 | Phase 10 |
| Session state | yes | planned | planned | planned | planned |
