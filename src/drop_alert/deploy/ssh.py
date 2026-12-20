# ruff: noqa: UP006, UP035, UP037, UP045
"""SSH plumbing for the Drop-Alert deployment tool.

The module intentionally shells out to the OpenSSH client that ships with
Windows 10+, macOS and Linux.  Secrets are never placed in ``argv``: a password
is only ever handed to ``sshpass`` through the ``SSHPASS`` environment variable,
and only for the one-time public-key bootstrap.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional, TextIO, Tuple

from ..errors import ErrorCode

DEFAULT_PORT = 22
DEFAULT_USER = "root"
PLATFORM = os.name
DEFAULT_APP_DIR = "/opt/drop-alert"
DEFAULT_DATA_DIR = "/var/lib/drop-alert"
DEFAULT_LOG_DIR = "/var/log/drop-alert"
DEFAULT_ENV_FILE = "/etc/drop-alert/secrets.env"

PROFILE_DIR = Path.home() / ".drop-alert"
PROFILE_PATH = PROFILE_DIR / "deploy.json"
KNOWN_HOSTS_PATH = PROFILE_DIR / "known_hosts"

Runner = Callable[[str], Tuple[int, str, str]]
Reader = Callable[[str], str]


class DeployError(RuntimeError):
    """Base deployment failure with a stable error code."""

    code = ErrorCode.PREFLIGHT_FAILED


class HostKeyChangedError(DeployError):
    code = ErrorCode.SSH_HOST_KEY_CHANGED

    def __init__(self, host: str) -> None:
        self.host = host
        super().__init__(f"SSH host key changed for {host}; refusing to connect.")


class SshAuthError(DeployError):
    code = ErrorCode.SSH_AUTH_FAILED

    def __init__(self, host: str) -> None:
        self.host = host
        super().__init__(f"SSH authentication failed for {host}.")


class MissingToolError(DeployError):
    pass


class HostKeyRejected(DeployError):
    pass


def expand(path: str) -> str:
    """Expand ``~`` without touching the network or the filesystem."""
    return os.path.expanduser(str(path)) if path else ""


@dataclass
class DeployProfile:
    """Non-secret deployment profile stored in ``~/.drop-alert/deploy.json``.

    There is deliberately no field for a password, bot token or master key.
    """

    host: str
    port: int = DEFAULT_PORT
    user: str = DEFAULT_USER
    key_path: str = ""
    known_hosts: str = ""
    app_dir: str = DEFAULT_APP_DIR
    data_dir: str = DEFAULT_DATA_DIR
    log_dir: str = DEFAULT_LOG_DIR
    env_file: str = DEFAULT_ENV_FILE
    fingerprint: str = ""

    def __post_init__(self) -> None:
        self.key_path = expand(self.key_path)
        if not self.known_hosts:
            self.known_hosts = str(KNOWN_HOSTS_PATH)
        else:
            self.known_hosts = expand(self.known_hosts)
        if not self.fingerprint:
            self.fingerprint = ""

    @property
    def release_root(self) -> str:
        return self.app_dir.rstrip("/") + "/releases"

    @property
    def current_link(self) -> str:
        return self.app_dir.rstrip("/") + "/current"

    @property
    def previous_link(self) -> str:
        return self.app_dir.rstrip("/") + "/previous"

    def host_alias(self) -> str:
        return self.host if self.port == DEFAULT_PORT else f"[{self.host}]:{self.port}"

    def to_dict(self) -> dict:
        return {
            "host": self.host,
            "port": int(self.port),
            "user": self.user,
            "key_path": self.key_path,
            "known_hosts": self.known_hosts,
            "app_dir": self.app_dir,
            "data_dir": self.data_dir,
            "log_dir": self.log_dir,
            "env_file": self.env_file,
            "fingerprint": self.fingerprint,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "DeployProfile":
        allowed = {
            "host",
            "port",
            "user",
            "key_path",
            "known_hosts",
            "app_dir",
            "data_dir",
            "log_dir",
            "env_file",
            "fingerprint",
        }
        values = {key: value for key, value in data.items() if key in allowed}
        return cls(**values)

    def save(self, path: Optional[str] = None) -> Path:
        target = Path(path or PROFILE_PATH).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(target.parent, 0o700)
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_text(json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(temporary, 0o600)
        os.replace(temporary, target)
        with contextlib.suppress(OSError):
            os.chmod(target, 0o600)
        return target


def load_profile(host: str, path: Optional[str] = None) -> Optional[DeployProfile]:
    target = Path(path or PROFILE_PATH).expanduser()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if str(data.get("host", "")) != host:
        return None
    return DeployProfile.from_dict(data)


def which(name: str) -> Optional[str]:
    return shutil.which(name)


def require_tools(names: Iterable[str]) -> None:
    missing = [name for name in names if which(name) is None]
    if missing:
        raise MissingToolError(
            "The native OpenSSH client is required; install "
            + ", ".join(missing)
            + " and retry."
        )


def sshpass_hint() -> str:
    if PLATFORM == "nt":
        return (
            "Install sshpass for Windows, or add your public key to the server manually "
            "and retry without --password-stdin."
        )
    return (
        "Install sshpass (for example `apt install sshpass` or `brew install "
        "hudochenkov/sshpass/sshpass`), or add your public key to the server manually "
        "and retry without --password-stdin."
    )


def build_ssh_argv(
    profile: DeployProfile,
    command: Optional[str] = None,
    *,
    password: bool = False,
    batch_mode: Optional[bool] = None,
) -> list:
    """Return an argv list for ``ssh``.

    ``password`` only selects ``sshpass -e``; the secret itself is never an
    argument.  Host-key checking is always pinned to the project known_hosts
    file and can never be disabled through this helper.
    """
    if password and which("sshpass") is None:
        raise MissingToolError(sshpass_hint())

    argv = ["sshpass", "-e"] if password else []
    argv.extend(
        [
            "ssh",
            "-p",
            str(profile.port),
            "-l",
            profile.user,
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            f"UserKnownHostsFile={profile.known_hosts}",
            "-o",
            "ConnectTimeout=20",
            "-o",
            "ServerAliveInterval=15",
            "-o",
            "ServerAliveCountMax=3",
        ]
    )
    if batch_mode is None:
        batch_mode = not password
    if batch_mode and not password:
        argv.extend(["-o", "BatchMode=yes"])
    if profile.key_path:
        argv.extend(["-i", profile.key_path, "-o", "IdentitiesOnly=yes"])
    argv.extend(["--", profile.host])
    if command is not None:
        argv.append(command)
    return argv


def build_scp_argv(
    profile: DeployProfile,
    local_path: str,
    remote_path: str,
    *,
    password: bool = False,
) -> list:
    if password and which("sshpass") is None:
        raise MissingToolError(sshpass_hint())

    argv = ["sshpass", "-e"] if password else []
    argv.extend(
        [
            "scp",
            "-P",
            str(profile.port),
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            f"UserKnownHostsFile={profile.known_hosts}",
            "-o",
            "ConnectTimeout=20",
        ]
    )
    if not password:
        argv.extend(["-o", "BatchMode=yes"])
    if profile.key_path:
        argv.extend(["-i", profile.key_path, "-o", "IdentitiesOnly=yes"])
    scp_host = (
        f"[{profile.host}]"
        if ":" in profile.host and not profile.host.startswith("[")
        else profile.host
    )
    argv.extend(["--", expand(local_path), f"{profile.user}@{scp_host}:{remote_path}"])
    return argv


def _run(
    argv: list,
    *,
    env: Optional[dict] = None,
    timeout: int = 60,
    input_text: Optional[str] = None,
) -> Tuple[int, str, str]:
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            input=input_text,
            env=env,
            check=False,
        )
        return result.returncode, (result.stdout or "").strip(), (result.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "", "SSH command timed out."
    except OSError as exc:
        return 127, "", str(exc)


def _raise_for_transport(profile: DeployProfile, rc: int, err: str) -> None:
    lowered = (err or "").lower()
    if rc != 0 and (
        "remote host identification has changed" in lowered
        or "host key verification failed" in lowered
    ):
        raise HostKeyChangedError(profile.host)
    if rc != 0 and (
        "permission denied (publickey" in lowered
        or "no supported authentication methods" in lowered
    ):
        raise SshAuthError(profile.host)


def run_ssh(
    profile: DeployProfile,
    command: str,
    *,
    password: Optional[str] = None,
    timeout: int = 120,
    input_text: Optional[str] = None,
) -> Tuple[int, str, str]:
    """Run a remote command, returning ``(rc, stdout, stderr)``.

    A non-empty ``password`` is passed to ``sshpass`` only through ``SSHPASS``.
    It is never written to the profile, argv, logs or the repository.
    """
    argv = build_ssh_argv(profile, command, password=password is not None)
    env = os.environ.copy()
    if password is not None:
        if not password:
            raise DeployError("The supplied password was empty.")
        env["SSHPASS"] = password
    rc, out, err = _run(argv, env=env, timeout=timeout, input_text=input_text)
    _raise_for_transport(profile, rc, err)
    return rc, out, err


def run_scp(
    profile: DeployProfile,
    local_path: str,
    remote_path: str,
    *,
    password: Optional[str] = None,
    timeout: int = 300,
) -> Tuple[int, str, str]:
    argv = build_scp_argv(profile, local_path, remote_path, password=password is not None)
    env = os.environ.copy()
    if password is not None:
        if not password:
            raise DeployError("The supplied password was empty.")
        env["SSHPASS"] = password
    rc, out, err = _run(argv, env=env, timeout=timeout)
    _raise_for_transport(profile, rc, err)
    return rc, out, err


def scan_host_keys(host: str, port: int = DEFAULT_PORT, timeout: int = 20) -> str:
    require_tools(["ssh-keyscan"])
    argv = ["ssh-keyscan", "-T", str(timeout), "-p", str(port), host]
    rc, out, err = _run(argv, timeout=timeout + 5)
    lines = [line for line in out.splitlines() if line.strip() and not line.startswith("#")]
    if rc != 0 or not lines:
        raise DeployError(
            f"Could not read the SSH host key for {host}:{port}; check the host name and port."
        )
    alias = host if port == DEFAULT_PORT else f"[{host}]:{port}"
    normalised = []
    for line in lines:
        parts = line.split()
        if len(parts) >= 2 and not parts[0].startswith("|"):
            parts[0] = alias
            line = " ".join(parts)
        normalised.append(line)
    return "\n".join(normalised) + "\n"


def _key_fingerprint(line: str) -> Optional[str]:
    parts = line.split()
    if len(parts) < 3:
        return None
    try:
        blob = base64.b64decode(parts[2], validate=True)
    except (ValueError, TypeError):
        return None
    digest = base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")
    return "SHA256:" + digest


def fingerprints(keys_text: str) -> list:
    values = []
    for line in keys_text.splitlines():
        fingerprint = _key_fingerprint(line)
        if fingerprint:
            parts = line.split()
            key_type = parts[1] if len(parts) > 1 else "key"
            values.append(f"{key_type} {fingerprint}")
    return values


def known_hosts_has_host(path: str, host: str, port: int = DEFAULT_PORT) -> bool:
    target = Path(path).expanduser()
    alias = host if port == DEFAULT_PORT else f"[{host}]:{port}"
    try:
        lines = target.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        fields = stripped.split()
        if not fields:
            continue
        names = fields[0].split(",")
        if alias in names:
            return True
        if port == DEFAULT_PORT and host in names:
            return True
    return False


def save_known_hosts(keys_text: str, path: str) -> Path:
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(target.parent, 0o700)
    existing = ""
    if target.exists():
        existing = target.read_text(encoding="utf-8")
    existing_lines = set(existing.splitlines())
    additions = [
        line
        for line in keys_text.splitlines()
        if line.strip() and not line.startswith("#") and line not in existing_lines
    ]
    if additions:
        with target.open("a", encoding="utf-8") as handle:
            if existing and not existing.endswith("\n"):
                handle.write("\n")
            handle.write("\n".join(additions) + "\n")
    with contextlib.suppress(OSError):
        os.chmod(target, 0o600)
    return target


def ensure_host_key(
    profile: DeployProfile,
    *,
    accept: bool = False,
    reader: Reader = input,
    output: Callable[[str], None] = print,
) -> DeployProfile:
    """Pin the host key on first use; reuse it on every later command."""
    if known_hosts_has_host(profile.known_hosts, profile.host, profile.port):
        return profile

    keys_text = scan_host_keys(profile.host, profile.port)
    values = fingerprints(keys_text)
    if not values:
        raise DeployError(f"Could not calculate a fingerprint for {profile.host}.")
    for value in values:
        output(f"Host key: {value}")
    if not accept:
        answer = reader(f"Trust this host key for {profile.host}:{profile.port}? [y/N] ")
        if answer.strip().lower() not in {"y", "yes"}:
            raise HostKeyRejected("The host key was not accepted, so deployment was cancelled.")
    save_known_hosts(keys_text, profile.known_hosts)
    profile.fingerprint = values[0]
    return profile


def read_password_stdin(stream: Optional[TextIO] = None) -> str:
    source = stream or sys.stdin
    line = source.readline()
    if not line:
        raise DeployError("No password was provided on stdin.")
    password = line.rstrip("\r\n")
    if not password:
        raise DeployError("The password provided on stdin was empty.")
    return password


def public_key_for(private_key: str) -> str:
    key_path = Path(expand(private_key))
    public_path = Path(str(key_path) + ".pub")
    if public_path.is_file():
        return public_path.read_text(encoding="utf-8").strip()
    require_tools(["ssh-keygen"])
    rc, out, err = _run(["ssh-keygen", "-y", "-f", str(key_path)], timeout=30)
    if rc != 0 or not out.strip():
        raise DeployError("Could not derive the public key; pass a key with a matching .pub file.")
    return out.strip()


def bootstrap_public_key(
    profile: DeployProfile,
    private_key: str,
    password: str,
    *,
    timeout: int = 60,
) -> None:
    """Install ``private_key``'s public half, then forget the password."""
    if which("sshpass") is None:
        raise MissingToolError(sshpass_hint())
    public_key = public_key_for(private_key)
    if not public_key.startswith(("ssh-", "ecdsa-", "sk-")):
        raise DeployError("The public key file does not look like an OpenSSH public key.")
    quoted_key = shlex.quote(public_key)
    script = (
        "umask 077\n"
        'mkdir -p "$HOME/.ssh"\n'
        'touch "$HOME/.ssh/authorized_keys"\n'
        'chmod 700 "$HOME/.ssh"\n'
        'chmod 600 "$HOME/.ssh/authorized_keys"\n'
        f"grep -qxF -- {quoted_key} \"$HOME/.ssh/authorized_keys\" || "
        f"printf '%s\\n' {quoted_key} >> \"$HOME/.ssh/authorized_keys\"\n"
    )
    rc, _, err = run_ssh(
        profile,
        "sh -lc " + shlex.quote(script),
        password=password,
        timeout=timeout,
        input_text=None,
    )
    if rc != 0:
        if "permission denied" in err.lower():
            raise SshAuthError(profile.host)
        raise DeployError(f"Could not install the public key for {profile.host}.")
    # The caller must reconnect with the key only.  The password is now unused.


def error_number(error: DeployError) -> int:
    return int(error.code)


__all__ = [
    "DeployError",
    "DeployProfile",
    "HostKeyChangedError",
    "HostKeyRejected",
    "KNOWN_HOSTS_PATH",
    "MissingToolError",
    "PROFILE_PATH",
    "SshAuthError",
    "bootstrap_public_key",
    "build_scp_argv",
    "build_ssh_argv",
    "ensure_host_key",
    "error_number",
    "expand",
    "fingerprints",
    "known_hosts_has_host",
    "load_profile",
    "public_key_for",
    "read_password_stdin",
    "require_tools",
    "run_scp",
    "run_ssh",
    "save_known_hosts",
    "scan_host_keys",
    "sshpass_hint",
    "which",
]
