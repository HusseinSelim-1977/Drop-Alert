# Drop-Alert architecture

## Shape

```text
third-party order feed ──HTTPS GET/HMAC──┐
                                         ▼
Telegram ──outbound long poll──► ControlPlane / TelegramBot
                                         │
                              SQLite (orders, users, audit,
                              alerts, encrypted credentials)
                                         │
                                  DeliveryEngine
                                   │ 30-second bound
                                   ▼
                     RedroidManager (Docker/Podman)
                     one container per application
                     1.5 vCPU, 1.5 GB, CPU SwiftShader
                                   │ ADB loopback
                                   ▼
                     Deterministic UI Automator profile
```

No component listens on a network port. The service is a single asyncio process;
SQLite is embedded. Docker/Podman is used only to run Redroid. The control service
runs directly under systemd as a non-root user.

## Modules

| Module | Responsibility |
| --- | --- |
| `drop_alert.events` | bounded asyncio event bus + embedding SDK |
| `drop_alert.config` | JSON config + environment overrides |
| `drop_alert.models` | `Order`, `AppSpec`, `DeliveryResult`, roles, challenges |
| `drop_alert.store` | SQLite schema, idempotency, audit, encrypted blobs, alert queue |
| `drop_alert.secrets` | AES-256-GCM secrets with key from env/file |
| `drop_alert.preflight` | strict 2022-era VPS checks and VGA/GPU hard refusal |
| `drop_alert.orders` | outbound order polling and HMAC verification |
| `drop_alert.redroid` | Redroid lifecycle, resource limits, headless assertion |
| `drop_alert.automation` | ADB, UI dump parsing, versioned profiles |
| `drop_alert.delivery` | 30-second state machine and challenge continuation |
| `drop_alert.alerts` | transaction/system formatting, durable Telegram queue |
| `drop_alert.login` | encrypted seller credentials and session reuse |
| `drop_alert.telegram` | outbound long polling, menus, roles, secret flows |
| `drop_alert.deploy` | cross-platform SSH deploy/status/logs/restart/rollback/uninstall |
| `drop_alert.service` | asyncio loops and process lifecycle |
| `drop_alert.monitor` | real CPU/RAM/disk/container metrics |

## Delivery invariants

1. `orders.order_id` is the primary key and the idempotency key.
2. Only `PENDING` can be claimed. `PROCESSING` interrupted by a crash is moved to
   `NEEDS_REVIEW`, never retried.
3. One asyncio lock per application and one queue worker per application.
4. The confirmed-order path is wrapped in `asyncio.wait_for(..., 30)`.
5. `DELIVERED` and `FAILED` are terminal. `UNKNOWN` and timeout become
   `NEEDS_REVIEW`; `claim_order` cannot claim them again.
6. A UI selector mismatch pauses the app, alerts, and returns
   `APPLICATION_UI_CHANGED`.
7. `ChallengeRequired` persists only the challenge prompt, never the answer. The
   answer is consumed from Telegram, entered into Android once, and dropped from
   memory.

## No-display enforcement

- `preflight.check_no_display_device()` scans PCI class IDs `0x03xxxx`,
  `/sys/class/drm`, `/sys/class/graphics`, `/proc/fb`, `/dev/dri`, `/dev/fb*`,
  `/dev/nvidia*`, `/proc/driver/nvidia`, common mobile GPU nodes
  (`/dev/mali*`, `/dev/kgsl-3d0`, `/dev/vchiq`, `/dev/vcio`, `/dev/vcsm`), and
  `lspci` VGA/3D/display controllers. It also rejects a running X/Wayland
  desktop or display manager. Any hit is a hard refusal; there is no fallback.
- `RedroidManager.start()` calls the runtime display gate before every start, so
  a device that appears after preflight still blocks the container.
- `RedroidManager.build_run_command()` never emits `--gpus`, `--privileged`,
  `/dev/dri`, `/dev/fb`, or NVIDIA flags, and asserts this on the generated argv.
- Redroid is configured with `androidboot.redroid_gpu_mode=swiftshader`,
  `ro.hardware.egl=swiftshader`, and no display device. Only CPU software
  rendering is allowed.
- A detected device is `ErrorCode.VGA_GPU_DETECTED` (1015), a hard failure.

This deliberately rejects many KVM/cloud plans that expose an emulated VGA
adapter. That is required by the task; use a plan whose OS sees no display-class
PCI device, no framebuffer, and no GPU node.

## Resource and lifecycle limits

- One Redroid container per application, capped at 1.5 vCPU and 1536 MB
  (`--cpus`, `--memory`, `--memory-swap` are all set; values above the cap are
  clamped down in `build_run_command`).
- ADB is published only on loopback (`127.0.0.1:<port>:5555`); no other inbound
  port, web server, or tunnel exists.
- The container is stopped after ~5 minutes idle by the delivery engine, and
  `reset_nonpersistent()` recreates it while keeping the app-data volume.

## Secrets

- Key: `DROP_ALERT_MASTER_KEY` (base64 32 bytes) or `DROP_ALERT_KEY_FILE`.
- Ciphertexts live in SQLite. The key must not live beside the database; config
  validates this when `DROP_ALERT_KEY_FILE` is used.
- AES-GCM with a fresh 96-bit nonce for every encryption, plus a version prefix.
- Passwords, order keys, and the Telegram token are never returned by the control
  plane; only "stored/missing" is shown.
- The deployment tool writes the environment file over SSH stdin, never via
  command-line arguments.

## 2022 compatibility

The `drop_alert` package uses Python 3.9-compatible syntax. Debian 12 ships
Python 3.11 natively; Debian 11 and Ubuntu 22.04 use their Python 3.9/3.10 in a
venv (or a 2022-era 3.11 backport). The installer never mixes distribution
`python3-cryptography` with a venv. Kernel module availability is authoritative:
binder/ashmem/ION packages from 2022 are used, and a missing feature is a hard
stop, not a workaround.

Preflight verifies root/passwordless sudo, Debian 11/12 or Ubuntu 22.04,
x86_64/aarch64, a 5.4+ 2022-era kernel, 4 KB pages, IPv6, Binder/Binderfs,
ashmem or memfd, DMA-BUF heaps or ION, permission to load `binder_linux`, a
Docker/Podman runtime, and 2 vCPU / 4 GB / 25 GB with 5 GB free. Each failure is
reported as exactly one sentence naming the missing requirement, and the run is
refused.
