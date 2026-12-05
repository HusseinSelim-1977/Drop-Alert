# Drop-Alert deployment on a 2022-era VPS

This guide is written for the deployment tool in `drop_alert.deploy`.  It targets
Debian 11 (bullseye), Debian 12 (bookworm) and Ubuntu 22.04 LTS on small VPS
providers that were common in 2022.  The steps are **validated against the
preflight checks** for the named OS/provider classes, not against every live
provider plan.  Provider plans, images and kernels change; the remote preflight
is always authoritative.

> **No inbound ports.** Deployment is initiated from the operator machine and
> uses only outbound SSH. Drop-Alert itself does not listen for inbound traffic;
> it polls Telegram. Keep the provider firewall closed to the application. SSH
> access is only the existing administrative channel.

> **No VGA, GPU, virtual display adapter, physical monitor, X server, desktop or
> hardware acceleration.** Many virtual plans expose an emulated VGA adapter, a
> DRM node or an X server. Such hosts are refused **by design** with
> `ErrorCode.VGA_GPU_DETECTED` (1015). Drop-Alert is strict headless software
> rendering only. Do not hide the device, bind it to vfio, blacklist the driver,
> attach a physical monitor, start a desktop/X server, enable GPU passthrough or
> otherwise defeat the check. Pick a plan or image that genuinely has no display
> controller and no acceleration device.

---

## 1. Minimum server

| Resource | Minimum | Checked by preflight |
| --- | --- | --- |
| CPU | 2 vCPU | `nproc >= 2` |
| RAM | 4 GB | `MemTotal >= 3,700,000 kB` |
| Disk | 25 GB SSD/NVMe, 5 GB free on `/var/lib` | `df -Pk /var/lib` |
| Architecture | `x86_64` or `aarch64` | `uname -m` |
| Kernel | 5.4 or newer (5.10+ recommended) | `uname -r` |
| Page size | 4 KB | `getconf PAGESIZE == 4096` |
| IPv6 | non-loopback IPv6 address | `/proc/net/if_inet6` |
| Access | `root` or passwordless `sudo -n` | `id -u` / `sudo -n true` |
| Runtime | Docker or Podman | `docker` / `podman` version |
| Display | none | no PCI class `0x03xx`, DRM, `/dev/dri`, NVIDIA, Xorg |
| Modules | binder/binderfs, ashmem or memfd, DMA-BUF/ION | preflight checks |

A 25 GB disk is tight because Docker images and Redroid data grow quickly.
Prefer 40–80 GB if the plan allows it. Reject 1 vCPU / 512 MB and 1 vCPU / 1 GB
plans outright; the 2 vCPU / 4 GB minimum is not negotiable.

---

## 2. Supported operating systems and Python

The installer accepts the preflight OS set:

- Debian 11 (bullseye)
- Debian 12 (bookworm)
- Ubuntu 22.04 LTS (the recommended 2022 image)

Ubuntu 20.04 and other older releases are refused by the preflight. Close
2022-derived images are accepted only if their `/etc/os-release` still reports
Debian 11/12 or Ubuntu 22.04.

The deployment code is Python **3.9+** syntax only. The project's packaging
metadata may declare 3.11; choose one of these plans:

1. **Python 3.11 backport (preferred):** Debian 12 already ships 3.11.
   On Debian 11 / Ubuntu 22.04, install the distro backport or deadsnakes
   package, then point the release's `venv` at `python3.11`.
2. **3.9/3.10 venv plan:** if the project metadata allows it, use the distro
   `python3` (Debian 11 is 3.9, Ubuntu 22.04 is 3.10). The installer warns when
   the interpreter is older than 3.11. Do not downgrade an existing database or
   secrets store to force this.

The generated installer creates the venv **inside the release**
(`/opt/drop-alert/releases/<sha>/venv`) and never installs into the system
Python.

---

## 3. Kernel and module requirements

The preflight looks for all of the following before any install work:

- **binder / binderfs** — `/dev/binderfs/binder`, `/dev/binder`,
  `binderfs` in `/proc/filesystems`, or a loadable `binder_linux` module.
- **ashmem or memfd** — `/dev/ashmem` or `memfd_create` in `/proc/kallsyms`.
  Modern kernels normally use memfd; older Redroid images may expect ashmem.
- **DMA-BUF heaps or ION** — `/dev/dma_heap` or `/dev/ion`.
- **4 KB pages** — `4096` bytes, not 64 KB pages.
- **Module permissions** — `binder_linux` and `ashmem_linux` must be loadable
  with the account's root/passwordless-sudo access; permission failures are a
  refusal, not a reason to chmod a fake device node.
- **root or passwordless sudo** — required to load modules and run the installer.

### Ubuntu 22.04

The stock generic kernel often needs the extra module package for
`binder_linux`:

```sh
sudo apt-get update
sudo apt-get install -y linux-modules-extra-$(uname -r)
sudo modprobe binder_linux
grep -w binderfs /proc/filesystems
```

The generated installer performs the `linux-modules-extra-$(uname -r)` step
before `modprobe binder_linux`. If the package for the running kernel is not
available (for example after a kernel upgrade without reboot), reboot into the
matching kernel and retry.

### Debian 11 / 12

`binder_linux` is not guaranteed to be part of the stock Debian kernel. It may
require `anbox-modules-dkms` or another out-of-tree build **for the exact
running kernel**. The installer prints this warning and does not pretend the
module succeeded. If `modprobe binder_linux` fails, build the module for
`uname -r`, install it, then re-run the deploy. If you cannot build it, choose a
kernel/plan that provides binderfs; do not fake `/dev/binder`.

### binderfs mount unit

Every release ships `deploy/dev-binderfs.mount`, installed as
`/etc/systemd/system/dev-binderfs.mount`:

```ini
[Mount]
What=binder
Where=/dev/binderfs
Type=binder
Options=mode=0755
```

The installer enables it and attempts a mount now. A mount failure is reported,
not hidden; the preflight remains authoritative.

---

## 4. Container runtime

The remote preflight **refuses a host without Docker or Podman**. On a fresh
2022 image, install one before the first deploy so the authoritative preflight
can pass:

```sh
sudo apt-get update
sudo apt-get install -y docker.io
# or: sudo apt-get install -y podman
```

The generated installer also tries `docker.io` and falls back to `podman` for
later repairs, but it never bypasses the preflight: a missing runtime is a
refusal before any install work. The service user `dropalert` is added to the
`docker` group when that group exists. Reboot or `newgrp docker` if the group
membership is new, then restart the service.

Docker/Podman is used only to run the Redroid Android container. The Drop-Alert
service itself runs directly as the non-root `dropalert` user; it is never
containerised.

A rootless Podman setup is possible but is not auto-configured. If you choose
Podman on a plan without Docker, verify that the `dropalert` user can run the
Redroid container before starting the service.

---

## 5. Provider notes (2022 era)

These notes describe what to check, not a promise that a plan still looks the
same. Always inspect `lspci`, `/sys/class/drm` and `/dev/dri` before trusting a
provider's marketing page.

| Provider | Typical 2022 product | What to watch |
| --- | --- | --- |
| Hetzner Cloud | CX/CPX cloud instances | KVM guests often expose an emulated VGA/QXL adapter. If `lspci` shows a VGA/3D/display controller, the preflight refuses. Hetzner dedicated (AX) plans are more likely to be headless. |
| OVHcloud | Public Cloud instances, VPS | OpenStack/KVM images may expose Cirrus or QXL VGA. Check the actual instance, not the flavour name. |
| Vultr | Cloud Compute | Frequently reports an emulated VGA adapter. Choose a plan/image whose instance has no display PCI class and no `/dev/dri`. Bare metal is the safer fallback. |
| RackNerd | KVM VPS | Some KVM templates are headless; others expose a virtual VGA. Check per plan. |
| Contabo | VPS / VDS | VPS plans commonly expose emulated display hardware. VDS or dedicated may be needed. |
| netcup | KVM VPS | Virtual VGA varies by host and image. Verify before deploying. |

If a provider's console needs a virtual display, that does **not** mean the guest
may have one for Drop-Alert. The check is about the guest kernel and PCI bus.

### Validated 2022 deployment matrix

The guide and the generated installer were written for Debian 11 (bullseye),
Debian 12 (bookworm) and Ubuntu 22.04 LTS. Each cell below means "run the
installer and the authoritative preflight on that provider/OS combination"; a
cell is not a promise that a particular 2022 plan is still available.

| Provider | Debian 11 | Debian 12 | Ubuntu 22.04 |
| --- | --- | --- | --- |
| Hetzner Cloud | Supported; preflight decides | Supported; preflight decides | Supported; preflight decides |
| OVHcloud | Supported; preflight decides | Supported; preflight decides | Supported; preflight decides |
| Vultr | Supported; preflight decides | Supported; preflight decides | Supported; preflight decides |
| RackNerd | Supported; preflight decides | Supported; preflight decides | Supported; preflight decides |
| Contabo | Supported; preflight decides | Supported; preflight decides | Supported; preflight decides |
| netcup | Supported; preflight decides | Supported; preflight decides | Supported; preflight decides |

Close 2022 derivatives (for example Debian 11-based or Ubuntu 22.04-based
images) follow the same rules, but the preflight output for the actual image is
the only acceptance signal.

### Provider / image changes

Provider plans, default images, kernels and firmware change without notice. A
plan that worked in 2022 may be replaced by a plan with an emulated display or a
different kernel. The preflight error is the final answer; open a support ticket
or choose another plan rather than bypassing it.

---

## 6. Local prerequisites

On Windows 10/11, macOS and Linux:

- Native OpenSSH client: `ssh`, `scp`, `ssh-copy-id`-equivalent behavior.
- `ssh-keygen` for key generation/fingerprints.
- `sshpass` is **optional** and used only for the first password login.
  The tool never stores the password.

Verify:

```sh
ssh -V
scp -V
python --version        # 3.9+
```

Windows: use PowerShell or Windows Terminal with the built-in OpenSSH client.
macOS: the system OpenSSH client is sufficient.

---

## 7. First deployment

Before the first deploy, confirm the host already has Docker or Podman. The
preflight refuses a host without one, so install it first if the image is fresh:

```sh
sudo apt-get update && sudo apt-get install -y docker.io
```

Generate or choose an SSH key. The public key is installed on the server:

```sh
ssh-keygen -t ed25519 -f ~/.ssh/drop_alert_ed25519 -C drop-alert
```

### Key-first (recommended)

```sh
drop-alert deploy 203.0.113.10 \
  --key ~/.ssh/drop_alert_ed25519 \
  --accept-host-key \
  --telegram-id 123456789
```

The tool:

1. Runs `ssh-keyscan -p 22 203.0.113.10`, prints the SHA256 host-key
   fingerprints, and asks for confirmation unless `--accept-host-key` is used.
2. Writes the key to `~/.drop-alert/known_hosts`.
3. Creates `~/.drop-alert/deploy.json` with host, port, user, key path, app
   directories and fingerprint; mode `600`. No password, bot token or master
   key is ever written there.
4. Reconnects with
   `StrictHostKeyChecking=yes -o UserKnownHostsFile=~/.drop-alert/known_hosts
   -o BatchMode=yes`.
5. Runs the remote preflight and prints every check line. The first failure is
   printed as one sentence and the deploy stops.
6. Builds `drop-alert-<sha256>.tar.gz`, uploads it once to
   `/tmp/drop-alert-<sha256>.tar.gz`, verifies `sha256sum -c -`, and extracts it
   to `/opt/drop-alert/releases/<sha256>`.
7. Prompts for the Telegram bot token, owner Telegram ID (unless
   `--telegram-id` was given), and master key. A blank master key generates a
   fresh 32-byte base64 key.
8. Creates the non-root `dropalert` user/group and `/etc/drop-alert` if missing,
   then writes `/etc/drop-alert/secrets.env` through SSH **stdin** and chmods it.
9. Runs the generated installer as root via `sudo -n` (or directly as root).
10. Enables `dev-binderfs.mount` and `drop-alert.service`, then starts/restarts
    the service only after the preflight has passed.

Use another port or user if needed:

```sh
drop-alert deploy 203.0.113.10 --port 2222 --user deploy \
  --key ~/.ssh/drop_alert_ed25519
```

### Password only for the first key install

`--password-stdin` reads exactly one line from stdin. The password is passed to
`sshpass` only through the `SSHPASS` environment variable, is used only to
append the public key to `~/.ssh/authorized_keys`, and is then discarded. The
tool reconnects key-only. A key is still required:

```sh
read -r -s -p "SSH password: " SSH_PASSWORD; echo
printf '%s\n' "$SSH_PASSWORD" | drop-alert deploy 203.0.113.10 \
  --key ~/.ssh/drop_alert_ed25519 \
  --password-stdin \
  --accept-host-key
unset SSH_PASSWORD
```

Never put the password directly in a command line, a shell variable literal, an
arg, a log, a profile or the repository. If `sshpass` is missing, install it or
append the public key to `authorized_keys` manually and deploy with the key.

### Incremental re-deploy

Releases are addressed by checksum. If a **completed**
`/opt/drop-alert/releases/<sha256>/.drop-alert-complete` marker exists, the
upload is skipped and only the symlink/service switch happens. A partial
extraction without the marker is replaced safely. The current release is never
overwritten. The previous release symlink is retained for rollback.

---

## 8. Secrets

The deploy command prompts once per run:

- Telegram bot token
- owner Telegram ID
- master key (blank generates `base64(os.urandom(32))`)

Values are sent over the SSH channel on stdin to:

```
/etc/drop-alert/secrets.env
```

The remote file is owned `root:dropalert` and mode `600`. The stricter form is
the default; use `640` only if the service process itself must read the file.
The local profile contains **no secret fields**. The password, if used, exists
only in the child process environment for the key-install step and is never
saved.

Example file shape (values never committed):

```sh
DROP_ALERT_TELEGRAM_TOKEN=
DROP_ALERT_OWNER_TELEGRAM_ID=
DROP_ALERT_MASTER_KEY=
```

Rotate by re-running `drop-alert deploy`; the file is rewritten through stdin.

---

## 9. Remote layout

```
/opt/drop-alert/releases/<sha256>/   release tree + venv
/opt/drop-alert/current -> ...       active release
/opt/drop-alert/previous -> ...      previous release
/var/lib/drop-alert                  data (service user)
/var/log/drop-alert                  logs (service user)
/etc/drop-alert/secrets.env          secrets (root:dropalert, 600)
/etc/systemd/system/drop-alert.service
/etc/systemd/system/dev-binderfs.mount
```

The service unit runs as non-root user `dropalert` in the `docker` group, with
`WorkingDirectory=/opt/drop-alert/current`, `EnvironmentFile=/etc/drop-alert/secrets.env`,
`ExecStart=/opt/drop-alert/current/venv/bin/drop-alert run`, `Restart=always`
and `RestartSec=5`.

---

## 10. Day-2 commands

All commands reuse `~/.drop-alert/deploy.json`, so they do not ask for the key
again.

```sh
drop-alert status 203.0.113.10
drop-alert logs 203.0.113.10
drop-alert restart 203.0.113.10 --yes
drop-alert rollback 203.0.113.10 --yes
drop-alert uninstall 203.0.113.10 --yes
drop-alert uninstall 203.0.113.10 --yes --purge
```

- `status` runs `systemctl is-active`, a short service status, memory/disk/CPU
  summary, and `drop-alert doctor` / `drop-alert status` when the executable is
  present.
- `logs` runs `journalctl -u drop-alert.service -n 200 --no-pager`.
- `restart` is dangerous and requires `--yes` or an interactive confirmation.
- `rollback` switches `current` to `previous`, swaps the symlinks and restarts.
  It refuses if there is no previous release.
- `uninstall` stops/disables the service and removes the units. It keeps data by
  default. `--purge` additionally deletes code, data, logs, secrets and the
  `dropalert` user.

---

## 11. Troubleshooting

### Host key changed

```
!!! SSH HOST KEY CHANGED WARNING !!!
Refusing to connect (ErrorCode.SSH_HOST_KEY_CHANGED=1034).
```

The pinned key no longer matches the server. Stop and investigate (provider
migration, reinstall, MITM). Only after you have verified the new key should you
remove the old entry from `~/.drop-alert/known_hosts` and re-pin it. The tool
never uses `StrictHostKeyChecking=no` or `UserKnownHostsFile=/dev/null`.

### Preflight refusals

| Code | Meaning |
| --- | --- |
| 1007 | Binder/binderfs is unavailable |
| 1008 | IPv6 is unavailable |
| 1015 | VGA/GPU/virtual display, physical monitor, X server, desktop or hardware acceleration detected |
| 1016 | Page size is not 4 KB |
| 1017 | Neither ashmem nor memfd is available |
| 1018 | Neither DMA-BUF heaps nor ION is available |
| 1019 | Root/passwordless sudo is unavailable |
| 1020 | Docker or Podman is missing |
| 1021 | CPU, RAM or disk is below the minimum |

The exact one-sentence message printed by the tool is the operator-facing
reason. Do not work around a failed check with a bind mount, a fake device, a
hidden PCI device, or a modified `known_hosts`.

### Ubuntu module failure after a kernel update

The running kernel and the installed module package must match. Reboot into the
kernel that has `linux-modules-extra`, or install the package for the running
`uname -r`, then retry.

### Debian binder failure

Build `anbox-modules-dkms` (or the equivalent) for `uname -r`. If the build
fails, the installer reports it and the preflight refuses. That is intentional.

### Docker vs Podman

If `docker.io` is unavailable, the installer tries `podman`. Confirm the service
user can run containers and that the Redroid image is reachable before relying
on the service.

---

## 12. Security summary

- Outbound SSH only; no inbound application ports.
- Custom known-hosts pinning; host-key changes are a hard stop.
- No `StrictHostKeyChecking=no`; no `/dev/null` known-hosts.
- No password in argv, shell history, logs, profile or repo; `sshpass -e` only.
- No bot token or master key in the local profile or logs; secrets travel on
  SSH stdin only.
- Installer runs as root only through the existing SSH account or `sudo -n`.
- Service runs as non-root `dropalert`.
- No VGA/GPU/virtual display adapter, physical monitor, X server, desktop or
  hardware acceleration; Redroid uses strict headless software rendering.
- Provider plans and images change. Re-run the preflight whenever the host,
  kernel or provider image changes; the preflight, not this document, is the
  source of truth.
