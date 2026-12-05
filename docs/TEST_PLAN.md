# Drop-Alert test plan

All tests except the live VPS matrix run with `python -m pytest -q`. Live tests
must use a disposable compatible VPS and a test seller account. Never use real
buyer funds or real OTPs.

## Required scenarios

| # | Scenario | Setup | Expected result |
| --- | --- | --- | --- |
| 1 | Successful delivery | Confirmed order, fake UI profile reaches "Transfer successful" | Status `DELIVERED`; Telegram success with time/app/order/buyer/amount; one token send; one container start |
| 2 | Failed delivery | Profile shows "Insufficient balance" | Status `FAILED`, error 1005, one-sentence Telegram failure, no retry |
| 3 | Duplicate order | Same `order_id` delivered twice / webhook retried / restart | Second attempt ignored; container start count stays 1; status remains terminal |
| 4 | Unknown result | Confirmation tapped, no success/failure screen | `NEEDS_REVIEW`, no automatic retry, alert with error 1028 |
| 5 | 30-second timeout | Automation sleeps or UI stalls | `NEEDS_REVIEW`, error 1027, cancellation flag, no retry |
| 6 | Redroid startup failure | Fake container never boots | `FAILED`, error 1006, no automation invoked, alert |
| 7 | Missing kernel feature | Preflight on host without Binder/ashmem/DMA-BUF/IPv6/4 KB pages | Deploy refuses with exactly one sentence naming the missing feature; nothing installed |
| 8 | Application UI change | Remove a required selector | App marked unhealthy and paused, error 1003, alert, no token send |
| 9 | OTP/captcha flow | UI shows code field after confirm | `NEEDS_HUMAN`; challenge listed; admin submits through Telegram; message deleted; answer not in DB/log/Telegram; delivery resumes |
| 10 | Unauthorized Telegram user | Unknown ID sends `/start`, commands, callbacks | Ignored (no reply), audit entry `unauthorized/denied`, no state change |
| 11 | Telegram outage | Block api.telegram.org | Transaction finishes; alert queued in SQLite; on recovery queue flushes; no duplicate |
| 12 | First deploy | Fresh compatible host | Preflight passes, release uploaded/verified, venv, systemd enabled, service starts |
| 13 | Redeploy | Same release checksum | Upload skipped or safely repeated; current symlink switched; old release retained |
| 14 | Rollback | `drop-alert rollback HOST` | `current` points to previous release, service restarts, health check passes |
| 15 | VPS reboot recovery | Reboot host | systemd restarts service; interrupted `PROCESSING` becomes `NEEDS_REVIEW`; Telegram comes back; no duplicate delivery |
| 16 | VGA/GPU hard failure | Host exposes bochs/cirrus/VGA, `/dev/dri`, or NVIDIA | Preflight refuses with 1015; runtime start gate also refuses; no container created |
| 17 | 1 vCPU / 512 MB or 1 GB plan | Small host | Preflight refuses with resource message; no deploy |
| 18 | Disk full | Fill disk or fake `df` | Preflight refuses; runtime alert before limits; logs compressed; no data corruption |
| 19 | Idle shutdown | Wait idle period after success | Container stopped; next order starts it again; one delivery per app |
| 20 | Alert setting | Owner sets failures-only | Successful transaction not sent to Telegram; failures still sent |
| 21 | Roles and audit | Viewer tries pause; admin pauses; owner adds user | Viewer denied; admin allowed; owner allowed; every action audited |
| 22 | Rate limit/lockout | 21 commands in a minute / 5 invalid commands | Rate-limit reply; temporary lockout; no privileged action |
| 23 | Host key changed | Pin a key, then replace the host key | Loud warning, `SSH_HOST_KEY_CHANGED` (1034), connection refused |
| 24 | First-use password | Fresh host, one password on stdin | Public key installed, key-only reconnect, password never stored or logged |
| 25 | Uninstall | `drop-alert uninstall HOST` and `--purge` | Service stopped/removed; data kept by default, purged only with `--purge` |

## Unit coverage map

- `tests/drop_alert/test_delivery.py` — 1, 2, 3, 4, 5, 6, 8, 9
- `tests/drop_alert/test_store.py` — idempotency, restart recovery, encrypted at rest, alert queue
- `tests/drop_alert/test_preflight.py` — 7, 16, 17, 18
- `tests/drop_alert/test_automation.py` — deterministic selectors, UI drift, package verification
- `tests/drop_alert/test_redroid.py` — resource limits, loopback ADB, no display flags
- `tests/drop_alert/test_telegram.py` — 10, 20, 21, 22, secret/OTP deletion
- `tests/drop_alert/test_deploy.py` — host-key pinning/change warning, first-use password, no secret argv/stdin leak, bundle checksum, rollback retention, uninstall modes, every documented command
- `tests/drop_alert/test_core.py` — order validation/HMAC, event bus, config

## Live acceptance checklist

1. Run `drop-alert doctor` on the target and record every line.
2. Confirm the host exposes no display device. A host with emulated VGA is a
   fail, not something to "work around".
3. Deploy with `drop-alert deploy HOST --user root --key ... --accept-host-key`.
4. Confirm `drop-alert status HOST` is active and Telegram `/status` responds.
5. Inject a test order from the third-party staging feed with a test buyer ID.
6. Verify one Redroid container, one token send, and one Telegram success.
7. Replay the exact webhook/poll response. Confirm no second send.
8. Kill the service during a delivery; restart; confirm `NEEDS_REVIEW`.
9. Reboot the VPS; confirm automatic recovery and no duplicate.
10. Roll back; confirm the previous release runs.

## Evidence to keep

- Preflight output with timestamps.
- `journalctl -u drop-alert` around each scenario.
- Telegram screenshots with order IDs but no credentials/OTP.
- Container `docker stats --no-stream` while a container is warm.
- Confirm no `/dev/dri`, `/sys/class/drm`, `--gpus`, virtual display adapter,
  physical monitor, X/desktop session or hardware-acceleration device appears in
  `lspci`, `docker inspect` or the preflight output.
