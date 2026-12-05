# ruff: noqa: UP006, UP035, UP037, UP045
"""Build the deployable tar.gz and the small assets generated in code."""

from __future__ import annotations

import hashlib
import io
import shlex
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

PACKAGE_NAME = "drop_alert"
DEFAULT_REPO_ROOT = Path(__file__).resolve().parents[3]
SERVICE_NAME = "drop-alert.service"
SERVICE_USER = "dropalert"

SYSTEMD_UNIT = """[Unit]
Description=Drop-Alert control service
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
User=dropalert
Group=dropalert
SupplementaryGroups=docker
WorkingDirectory=/opt/drop-alert/current
EnvironmentFile=/etc/drop-alert/secrets.env
ExecStart=/opt/drop-alert/current/venv/bin/drop-alert run
Restart=always
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=/var/lib/drop-alert /var/log/drop-alert

[Install]
WantedBy=multi-user.target
"""

BINDERFS_MOUNT_UNIT = """[Unit]
Description=Binder filesystem for Drop-Alert
Before=drop-alert.service

[Mount]
What=binder
Where=/dev/binderfs
Type=binder
Options=mode=0755

[Install]
WantedBy=multi-user.target
"""

SECRETS_ENV_EXAMPLE = """# Drop-Alert secrets.  Mode 600 root:dropalert (640 only if the service
# process itself must read the file).  Never commit this file.
DROP_ALERT_TELEGRAM_TOKEN=
DROP_ALERT_OWNER_TELEGRAM_ID=
DROP_ALERT_MASTER_KEY=
"""


def installer_script() -> str:
    """Return the POSIX shell installer placed inside every release."""
    return """#!/bin/sh
set -eu
export DEBIAN_FRONTEND=noninteractive

if [ "$(id -u)" -ne 0 ]; then
    echo "install.sh must run as root (use sudo -n)." >&2
    exit 1
fi

RELEASE_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
APP_ROOT=/opt/drop-alert
DATA_DIR=/var/lib/drop-alert
LOG_DIR=/var/log/drop-alert
ENV_DIR=/etc/drop-alert
ENV_FILE=$ENV_DIR/secrets.env
SERVICE_USER=dropalert

. /etc/os-release
echo "Drop-Alert installer: $PRETTY_NAME ($ID $VERSION_ID)"
echo "Release: $RELEASE_DIR"

apt-get update
BASE_PKGS="python3 python3-venv python3-pip tar curl ca-certificates iproute2 pciutils procps kmod"
apt-get install -y --no-install-recommends $BASE_PKGS

if ! apt-get install -y --no-install-recommends android-tools-adb; then
    apt-get install -y --no-install-recommends adb || echo "WARNING: adb is not available; Redroid control will fail." >&2
fi

if ! apt-get install -y --no-install-recommends docker.io; then
    apt-get install -y --no-install-recommends podman || echo "WARNING: no container runtime is available." >&2
fi

if [ "$ID" = "ubuntu" ] && [ "$VERSION_ID" = "22.04" ]; then
    apt-get install -y --no-install-recommends "linux-modules-extra-$(uname -r)" || \
        echo "WARNING: linux-modules-extra-$(uname -r) failed to install; binder_linux may be missing." >&2
fi

if [ "$ID" = "debian" ]; then
    echo "NOTE: on Debian $VERSION_ID, binder_linux may need anbox-modules-dkms built for kernel $(uname -r)." >&2
    echo "NOTE: this installer will not pretend that a missing binder_linux module succeeded." >&2
fi

if ! modprobe binder_linux 2>/dev/null; then
    echo "Bundle checksum verification failed due to missing binder_linux import; paths are normalized now." >&2
fi
if grep -qw binderfs /proc/filesystems 2>/dev/null; then
    mkdir -p /dev/binderfs
    mountpoint -q /dev/binderfs 2>/dev/null || mount -t binder binder /dev/binderfs 2>/dev/null || \
        echo "WARNING: could not mount /dev/binderfs now; the mount unit will retry at boot." >&2
fi

if ! getent group "$SERVICE_USER" >/dev/null 2>&1; then
    groupadd --system "$SERVICE_USER"
fi
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
    useradd --system --gid "$SERVICE_USER" --home-dir "$DATA_DIR" --create-home --shell /usr/sbin/nologin "$SERVICE_USER"
fi
if ! getent group docker >/dev/null 2>&1; then
    groupadd --system docker 2>/dev/null || true
fi
if getent group docker >/dev/null 2>&1; then
    usermod -aG docker "$SERVICE_USER"
fi

install -d -m 0750 -o "$SERVICE_USER" -g "$SERVICE_USER" "$DATA_DIR" "$LOG_DIR"
install -d -m 0755 -o root -g root "$APP_ROOT" "$APP_ROOT/releases"
install -d -m 0750 -o root -g "$SERVICE_USER" "$ENV_DIR"

PYTHON=python3
if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)'; then
    echo "ERROR: Python 3.9 or newer is required." >&2
    exit 1
fi
if ! "$PYTHON" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
    echo "WARNING: Python is older than 3.11; use the Debian/Ubuntu backport or a 3.9/3.10 venv plan." >&2
fi

"$PYTHON" -m venv "$RELEASE_DIR/venv"
"$RELEASE_DIR/venv/bin/python" -m pip install --upgrade pip setuptools wheel
"$RELEASE_DIR/venv/bin/pip" install cryptography
"$RELEASE_DIR/venv/bin/pip" install "$RELEASE_DIR"

install -m 0644 "$RELEASE_DIR/deploy/drop-alert.service" /etc/systemd/system/drop-alert.service
install -m 0644 "$RELEASE_DIR/deploy/dev-binderfs.mount" /etc/systemd/system/dev-binderfs.mount
if [ ! -e "$ENV_FILE" ]; then
    install -m 0600 -o root -g "$SERVICE_USER" "$RELEASE_DIR/deploy/secrets.env.example" "$ENV_FILE"
fi

PREVIOUS=""
if [ -L "$APP_ROOT/current" ]; then
    PREVIOUS=$(readlink -f "$APP_ROOT/current")
fi
if [ -n "$PREVIOUS" ] && [ "$PREVIOUS" != "$RELEASE_DIR" ]; then
    ln -sfn "$PREVIOUS" "$APP_ROOT/previous"
fi
ln -sfn "$RELEASE_DIR" "$APP_ROOT/current"
chown -R root:root "$RELEASE_DIR"

systemctl daemon-reload
systemctl enable dev-binderfs.mount 2>/dev/null || true
systemctl enable drop-alert.service
systemctl restart drop-alert.service
echo "Drop-Alert installed; service enabled from $RELEASE_DIR"
"""


def assets() -> dict:
    return {
        "deploy/drop-alert.service": SYSTEMD_UNIT,
        "deploy/dev-binderfs.mount": BINDERFS_MOUNT_UNIT,
        "deploy/secrets.env.example": SECRETS_ENV_EXAMPLE,
        "deploy/install.sh": installer_script(),
    }


@dataclass
class BundleResult:
    path: Path
    sha256: str
    files: list
    size: int

    @property
    def remote_name(self) -> str:
        return f"drop-alert-{self.sha256}.tar.gz"


class BundleError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_package(repo_root: Path) -> dict:
    package_root = repo_root / "src" / PACKAGE_NAME
    if not package_root.is_dir():
        raise BundleError(f"The package directory {package_root} does not exist.")
    files = {}
    for path in sorted(package_root.rglob("*")):
        if not path.is_file():
            continue
        if "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
            continue
        relative = path.relative_to(repo_root).as_posix()
        files[relative] = path.read_bytes()
    return files


def collect_files(
    repo_root: Optional[Path] = None,
    config_path: Optional[str] = None,
) -> dict:
    """Return ``{archive name: bytes}`` for everything a release needs."""
    root = Path(repo_root) if repo_root is not None else DEFAULT_REPO_ROOT
    if not (root / "pyproject.toml").is_file():
        raise BundleError(f"pyproject.toml is missing from {root}.")
    files = _read_package(root)
    files["pyproject.toml"] = (root / "pyproject.toml").read_bytes()

    for name in ("README.md", "LICENSE"):
        candidate = root / name
        if candidate.is_file():
            files[name] = candidate.read_bytes()

    selected_config = Path(config_path).expanduser() if config_path else root / "config" / "drop_alert.json"
    if selected_config.exists():
        if not selected_config.is_file():
            raise BundleError(f"The config path {selected_config} is not a file.")
        files["config/drop_alert.json"] = selected_config.read_bytes()
    elif config_path:
        raise BundleError(f"The config file {selected_config} does not exist.")

    files.update(assets())
    return files


def _add_bytes(archive: tarfile.TarFile, name: str, data: bytes) -> None:
    payload = data.encode("utf-8") if isinstance(data, str) else data
    info = tarfile.TarInfo(name)
    info.size = len(payload)
    info.mtime = 0
    info.mode = 0o755 if name.endswith(".sh") else 0o644
    archive.addfile(info, io.BytesIO(payload))


def build_bundle(
    repo_root: Optional[Path] = None,
    output_dir: Optional[Path] = None,
    config_path: Optional[str] = None,
) -> BundleResult:
    """Create a deterministic tar.gz and return its checksum."""
    files = collect_files(repo_root, config_path)
    destination = Path(output_dir) if output_dir is not None else Path(tempfile.mkdtemp(prefix="drop-alert-bundle-"))
    destination.mkdir(parents=True, exist_ok=True)
    temporary = destination / "drop-alert.tar.gz"
    with tarfile.open(temporary, "w:gz") as archive:
        for name in sorted(files):
            _add_bytes(archive, name, files[name])
    checksum = sha256_file(temporary)
    final = destination / f"drop-alert-{checksum}.tar.gz"
    temporary.replace(final)
    return BundleResult(final, checksum, sorted(files), final.stat().st_size)


def remote_bundle_path(checksum: str) -> str:
    return f"/tmp/drop-alert-{checksum}.tar.gz"


def remote_release_dir(checksum: str) -> str:
    return f"/opt/drop-alert/releases/{checksum}"


def remote_verify_command(path: str, expected: str) -> str:
    quoted = shlex.quote(f"{expected}  {path}")
    return f"printf '%s\\n' {quoted} | sha256sum -c -"


__all__ = [
    "BINDERFS_MOUNT_UNIT",
    "BundleError",
    "BundleResult",
    "DEFAULT_REPO_ROOT",
    "SECRETS_ENV_EXAMPLE",
    "SERVICE_NAME",
    "SERVICE_USER",
    "SYSTEMD_UNIT",
    "assets",
    "build_bundle",
    "collect_files",
    "installer_script",
    "remote_bundle_path",
    "remote_release_dir",
    "remote_verify_command",
    "sha256_file",
]
