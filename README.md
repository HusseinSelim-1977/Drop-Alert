# Fiction

**A lightweight, event-driven, plugin-based automation platform.**

## Drop-Alert

This repository also contains **Drop-Alert**, an event-driven SDK and 24/7
control service that delivers tokens from seller accounts running in headless
Redroid containers. It is controlled by Telegram long polling and deployed over
SSH. Drop-Alert runs on Python 3.9 or newer.

```bash
python -m pip install -e .
drop-alert doctor                 # refuses VGA/GPU/display hosts
drop-alert run                    # event-driven control service
drop-alert deploy HOST --user root --key ~/.ssh/id_ed25519
drop-alert status HOST
```

Hard rules enforced in code and preflight:

- **No VGA, GPU, display adapter, X server, or desktop.** Redroid uses CPU
  SwiftShader only. Any display device is a hard refusal.
- Redroid is the only Android runtime; no Android Emulator, QEMU, or VM.
- Debian 11/12 and Ubuntu 22.04 era packages, 4 KB pages, Binder/Binderfs,
  ashmem/memfd, DMA-BUF/ION, IPv6, Docker/Podman, 2 vCPU / 4 GB / 25 GB minimum.
- Outbound only: Telegram long polling and order polling. No inbound ports.
- SQLite only; no database server, web frontend, or tunnel.
- One isolated Redroid per application, 1.5 vCPU / 1.5 GB, stopped when idle.
- Deterministic versioned UI Automator scripts; UI drift pauses the app.
- 30-second delivery bound; UNKNOWN or timeout becomes NEEDS_REVIEW and is
  never retried automatically.
- Encrypted credentials and order keys; no secrets in command lines, logs, or
  Telegram messages.
- Owner/Admin/Viewer allowlist, audit log, rate limits, OTP/captcha human flow.

See [Deployment](docs/DEPLOYMENT_2022.md), [Test plan](docs/TEST_PLAN.md), and
[Architecture](docs/DROP_ALERT_ARCHITECTURE.md).

---

**A lightweight, event-driven, plugin-based automation platform.**

Fiction monitors applications and sessions, detects when something needs
attention, and runs predefined deterministic workflows to recover or continue
work — without asking you to click through the same screens every day.

It is *not* a chatbot, a macro recorder, or a screenshot-clicking bot. The core
is deterministic; local AI is optional and never required for routine work.

## Status

This repository contains a real, testable foundation, not a finished product.

| Area | State |
| --- | --- |
| Deterministic async core (runtime, lifecycle, events, tasks, scheduler) | Implemented |
| Universal automation API + capability-gated driver contract | Implemented |
| Linux driver: environment, distro, app discovery, honest capabilities | Implemented |
| Session monitoring state machine + adaptive backoff | Implemented |
| Deterministic workflow engine + recovery policy | Implemented |
| SQLite storage with migrations, repositories | Implemented |
| Secret redaction, permission policy, audit log | Implemented |
| Notification transport, retry policy, SSH gateway hardening | Implemented |
| Accessibility automation (AT-SPI), Wayland input backends | Capability-gated; unavailable unless a backend is present |
| Browser plugin (Playwright) | Interface only — Phase 4 |
| Vision / OCR / local AI (Ollama) | Interface only — Phase 8 |
| GUI (PySide6) | Not started — Phase 9 |
| Windows / Android / macOS / iOS drivers | Not started — Phase 10 |

Honesty is a feature: a driver that cannot perform an operation advertises the
capability as unavailable and raises `UnsupportedCapability` instead of
pretending it worked.

## Install

```bash
python -m pip install -e .
# optional groups add no core dependency:
python -m pip install -e ".[dev]"
```

Fiction requires Python 3.11+; Drop-Alert requires Python 3.9+. The core has
**zero third-party runtime dependencies** apart from the optional
``cryptography`` package used for encrypted secrets.

## Use

```bash
fiction version          # version + interpreter
fiction doctor           # protocol, distro, accessibility availability
fiction config           # effective configuration as JSON
fiction apps --limit 10  # discover installed .desktop applications
fiction monitor --app demo --cycles 3
fiction workflow --app demo --demo
```

```python
import asyncio
from fiction.core.runtime import Runtime
from fiction.monitoring.session_monitor import SessionMonitor
from fiction.monitoring.state_detector import DetectionSignals

async def main() -> None:
    runtime = Runtime()
    await runtime.start()

    async def probe() -> DetectionSignals:
        return DetectionSignals(http_status=401)

    monitor = SessionMonitor(runtime.bus, "s1", "example", probe)
    await monitor.start()
    await monitor.check_once()
    print(monitor.state)  # SessionState.AUTHENTICATION_REQUIRED
    await monitor.stop()
    await runtime.stop()

asyncio.run(main())
```

## Safety

- No credential, OTP, or cookie storage. Authentication challenges are surfaced
  to the user, never solved by scraping codes.
- No arbitrary remote command execution. The SSH gateway only sends fixed,
  validated notifications with strict host-key verification.
- No root requirement. No `shell=True`. Processes are invoked with argument
  lists and explicit timeouts.
- Logs pass through a redaction layer.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Installation](docs/INSTALLATION.md)
- [Configuration](docs/CONFIGURATION.md)
- [Workflows](docs/WORKFLOWS.md)
- [Security](docs/SECURITY.md)
- [Performance](docs/PERFORMANCE.md)
- [Platform support](docs/PLATFORM_SUPPORT.md)

## Development

```bash
python scripts/development_check.py
python -m pytest -q
python -m ruff check src tests
python -m mypy src
```
