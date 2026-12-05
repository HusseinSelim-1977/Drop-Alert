# ruff: noqa: UP006, UP035, UP037, UP045
"""High-level deployment actions: preflight, install, status and lifecycle."""

from __future__ import annotations

import base64
import getpass
import os
import shlex
from typing import Callable, Optional

from ..preflight import PreflightChecker, PreflightReport
from . import bundle as bundle_mod
from .ssh import (
    DeployError,
    DeployProfile,
    bootstrap_public_key,
    ensure_host_key,
    require_tools,
    run_scp,
    run_ssh,
    sshpass_hint,
    which,
)

Echo = Callable[[str], None]
Confirm = Callable[[str], bool]


def make_remote_runner(
    profile: DeployProfile,
    *,
    timeout: int = 120,
) -> Callable[[str], tuple]:
    """Return a runner that executes each check inside one remote ``sh -lc``."""

    def runner(script: str) -> tuple:
        return run_ssh(
            profile,
            "sh -lc " + shlex.quote(script),
            timeout=timeout,
        )

    return runner


def root_command(profile: DeployProfile, script: str) -> str:
    inner = "sh -lc " + shlex.quote(script)
    if profile.user == "root":
        return inner
    return "sudo -n " + inner


def run_remote_root(profile: DeployProfile, script: str, *, timeout: int = 300) -> tuple:
    return run_ssh(profile, root_command(profile, script), timeout=timeout)


def run_preflight(runner: Callable[[str], tuple], echo: Echo = print) -> PreflightReport:
    """Run every check, print each line, and refuse on the first failure."""
    checker = PreflightChecker(runner)
    report = checker.run_all()
    for result in report.results:
        echo(result.sentence)
    report.require()
    return report


def generate_master_key() -> str:
    return base64.b64encode(os.urandom(32)).decode("ascii")


def _clean_env(name: str, value: str) -> str:
    text = str(value).strip()
    if not text:
        raise DeployError(f"{name} must not be empty.")
    if "\n" in text or "\r" in text:
        raise DeployError(f"{name} must not contain a newline.")
    return text


def secrets_env_content(values: dict) -> str:
    token = _clean_env("The Telegram bot token", values.get("token", ""))
    owner = _clean_env("The owner Telegram ID", values.get("owner_telegram_id", ""))
    master = _clean_env("The master key", values.get("master_key", ""))
    return (
        "# Drop-Alert secrets. Managed by drop-alert deploy; never commit this file.\n"
        f"DROP_ALERT_TELEGRAM_TOKEN={token}\n"
        f"DROP_ALERT_OWNER_TELEGRAM_ID={owner}\n"
        f"DROP_ALERT_MASTER_KEY={master}\n"
    )


def prompt_secrets(
    telegram_id: Optional[str] = None,
    *,
    reader: Callable[[str], str] = input,
    secret_reader: Callable[[str], str] = getpass.getpass,
    echo: Echo = print,
) -> dict:
    echo("Secrets are sent over SSH stdin and never stored in the local profile or argv.")
    token = secret_reader("Telegram bot token: ").strip()
    if not token:
        raise DeployError("The Telegram bot token must not be empty.")
    owner = str(telegram_id).strip() if telegram_id else reader("Owner Telegram ID: ").strip()
    if not owner.isdigit():
        raise DeployError("The owner Telegram ID must be numeric.")
    master = secret_reader("Master key (base64 32 bytes, blank to generate): ").strip()
    if not master:
        master = generate_master_key()
        echo("Generated a new 32-byte base64 master key.")
    return {"token": token, "owner_telegram_id": owner, "master_key": master}


def ensure_service_account(
    profile: DeployProfile,
    *,
    echo: Echo = print,
    timeout: int = 60,
) -> None:
    """Create the service group/user and env directory before secrets are written.

    The generated installer also creates these, but the real secrets file is
    written first so the very first service start already has its environment.
    This helper keeps that first write from depending on a group that does not
    exist yet.
    """
    script = (
        "set -eu\n"
        "if ! getent group dropalert >/dev/null 2>&1; then groupadd --system dropalert; fi\n"
        "if ! id -u dropalert >/dev/null 2>&1; then\n"
        "    useradd --system --gid dropalert --home-dir /var/lib/drop-alert "
        "--create-home --shell /usr/sbin/nologin dropalert\n"
        "fi\n"
        "install -d -m 0750 -o root -g dropalert /etc/drop-alert\n"
    )
    rc, _, err = run_remote_root(profile, script, timeout=timeout)
    if rc != 0:
        raise DeployError(f"Could not create the dropalert service account: {err or 'root command failed'}.")
    echo("Ensured the non-root dropalert service account exists.")


def write_secrets(
    profile: DeployProfile,
    values: dict,
    *,
    echo: Echo = print,
    timeout: int = 60,
) -> None:
    """Write the remote env file through stdin; never put secrets in argv."""
    content = secrets_env_content(values)
    script = (
        "set -eu\n"
        "umask 077\n"
        "install -d -m 0750 -o root -g dropalert /etc/drop-alert\n"
        "cat > /etc/drop-alert/secrets.env\n"
        "chown root:dropalert /etc/drop-alert/secrets.env\n"
        "chmod 600 /etc/drop-alert/secrets.env\n"
    )
    rc, _, err = run_ssh(
        profile,
        root_command(profile, script),
        timeout=timeout,
        input_text=content,
    )
    if rc != 0:
        raise DeployError("Could not write /etc/drop-alert/secrets.env on the server.")
    echo("Wrote /etc/drop-alert/secrets.env (root:dropalert, mode 600).")


def ensure_release(
    profile: DeployProfile,
    bundle: bundle_mod.BundleResult,
    runner: Callable[[str], tuple],
    *,
    echo: Echo = print,
) -> tuple:
    """Upload once, verify the checksum, extract, and never touch a live release."""
    release = bundle_mod.remote_release_dir(bundle.sha256)
    marker = shlex.quote(release.rstrip("/") + "/.drop-alert-complete")
    rc, out, _ = runner(f"test -f {marker} && echo yes || true")
    if rc == 0 and out.strip() == "yes":
        echo(f"Release {bundle.sha256[:12]} already exists; reusing it.")
        return release, False

    remote_archive = bundle_mod.remote_bundle_path(bundle.sha256)
    echo(f"Uploading {bundle.path.name} to {remote_archive}.")
    rc, _, err = run_scp(profile, str(bundle.path), remote_archive)
    if rc != 0:
        raise DeployError(f"Could not upload the release bundle: {err or 'scp failed'}.")

    rc, _, err = runner(bundle_mod.remote_verify_command(remote_archive, bundle.sha256))
    if rc != 0:
        raise DeployError("The uploaded bundle failed its remote sha256 verification.")
    echo("Remote checksum verified.")

    script = (
        "set -eu\n"
        f"install -d -m 0755 {shlex.quote(profile.release_root)}\n"
        f"rm -rf {shlex.quote(release)}\n"
        f"install -d -m 0755 {shlex.quote(release)}\n"
        f"tar -xzf {shlex.quote(remote_archive)} -C {shlex.quote(release)}\n"
        f": > {marker}\n"
        f"rm -f {shlex.quote(remote_archive)}\n"
    )
    rc, _, err = run_remote_root(profile, script, timeout=300)
    if rc != 0:
        raise DeployError(f"Could not extract the release on the server: {err or 'tar failed'}.")
    echo(f"Extracted release to {release}.")
    return release, True


def run_installer(profile: DeployProfile, release: str, *, echo: Echo = print) -> None:
    installer = release.rstrip("/") + "/deploy/install.sh"
    script = (
        "set -eu\n"
        f"test -f {shlex.quote(installer)}\n"
        f"bash {shlex.quote(installer)}\n"
    )
    rc, out, err = run_remote_root(profile, script, timeout=1800)
    if out:
        echo(out)
    if rc != 0:
        raise DeployError(f"The installer failed: {err or 'see the output above'}.")


def deploy(
    profile: DeployProfile,
    *,
    accept_host_key: bool = False,
    password: Optional[str] = None,
    telegram_id: Optional[str] = None,
    config_path: Optional[str] = None,
    assume_yes: bool = False,
    echo: Echo = print,
) -> int:
    require_tools(["ssh", "scp"])
    if password is not None:
        if not profile.key_path:
            raise DeployError("--password-stdin requires --key so key-only access can be installed.")
        if which("sshpass") is None:
            raise DeployError(sshpass_hint())

    ensure_host_key(profile, accept=accept_host_key, output=echo)
    profile.save()
    echo(f"Host key pinned for {profile.host}:{profile.port}.")

    if password is not None:
        bootstrap_public_key(profile, profile.key_path, password)
        password = None
        echo("Installed the public key; reconnecting with key-only authentication.")

    runner = make_remote_runner(profile)
    rc, _, err = runner("true")
    if rc != 0:
        raise DeployError(f"Key-only SSH authentication failed: {err or 'ssh failed'}.")

    echo("Running compatibility preflight (authoritative).")
    run_preflight(runner, echo)

    bundle = bundle_mod.build_bundle(config_path=config_path)
    echo(f"Built {bundle.path.name} ({bundle.size} bytes, sha256 {bundle.sha256}).")
    ensure_release(profile, bundle, runner, echo=echo)

    values = prompt_secrets(telegram_id, echo=echo)
    ensure_service_account(profile, echo=echo)
    write_secrets(profile, values, echo=echo)

    release = bundle_mod.remote_release_dir(bundle.sha256)
    run_installer(profile, release, echo=echo)
    profile.save()
    echo(f"Deployment complete on {profile.host}: {profile.current_link} -> {release}")
    if not assume_yes:
        echo("The service was enabled and started after the preflight passed.")
    return 0


def status_script() -> str:
    return (
        "set -u\n"
        'echo "== service =="\n'
        "systemctl is-active drop-alert.service 2>/dev/null || true\n"
        "systemctl --no-pager --lines=8 status drop-alert.service 2>/dev/null || true\n"
        'echo "== resources =="\n'
        "free -h 2>/dev/null || true\n"
        "df -h / /var/lib/drop-alert 2>/dev/null || true\n"
        "nproc 2>/dev/null || true\n"
        'echo "== application =="\n'
        "APP=/opt/drop-alert/current/venv/bin/drop-alert\n"
        'if [ -x "$APP" ]; then\n'
        '    "$APP" doctor 2>/dev/null || true\n'
        '    "$APP" status 2>/dev/null || true\n'
        "fi\n"
    )


def status(profile: DeployProfile, *, echo: Echo = print, timeout: int = 120) -> int:
    rc, out, err = run_remote_root(profile, status_script(), timeout=timeout)
    if out:
        echo(out)
    if err and rc != 0:
        echo(err)
    return 0 if rc == 0 else 1


def logs(profile: DeployProfile, *, echo: Echo = print, timeout: int = 120) -> int:
    script = "journalctl -u drop-alert.service -n 200 --no-pager"
    rc, out, err = run_remote_root(profile, script, timeout=timeout)
    if out:
        echo(out)
    if err:
        echo(err)
    return 0 if rc == 0 else 1


def _confirm(prompt: str, confirm: Optional[Confirm]) -> bool:
    if confirm is not None:
        return bool(confirm(prompt))
    try:
        answer = input(prompt)
    except EOFError:
        return False
    return answer.strip().lower() in {"y", "yes"}


def restart(
    profile: DeployProfile,
    *,
    assume_yes: bool = False,
    confirm: Optional[Confirm] = None,
    echo: Echo = print,
) -> int:
    if not assume_yes and not _confirm(
        f"Restart drop-alert.service on {profile.host}? [y/N] ", confirm
    ):
        echo("Cancelled.")
        return 1
    rc, out, err = run_remote_root(
        profile,
        "systemctl restart drop-alert.service && systemctl is-active drop-alert.service",
        timeout=120,
    )
    if out:
        echo(out)
    if rc != 0:
        echo(err or "Restart failed.")
        return 1
    echo("drop-alert.service restarted.")
    return 0


def build_rollback_script() -> str:
    return (
        "set -eu\n"
        "cur=$(readlink -f /opt/drop-alert/current 2>/dev/null || true)\n"
        "prev=$(readlink -f /opt/drop-alert/previous 2>/dev/null || true)\n"
        'if [ -z "$cur" ] || [ ! -d "$cur" ]; then\n'
        '    echo "No current release is available." >&2\n'
        "    exit 1\n"
        "fi\n"
        'if [ -z "$prev" ] || [ ! -d "$prev" ]; then\n'
        '    echo "No previous release is available." >&2\n'
        "    exit 1\n"
        "fi\n"
        'case "$prev" in\n'
        "    /opt/drop-alert/releases/*) ;;\n"
        '    *) echo "Refusing to switch to an unexpected release path." >&2; exit 1 ;;\n'
        "esac\n"
        'ln -sfn "$prev" /opt/drop-alert/current\n'
        'ln -sfn "$cur" /opt/drop-alert/previous\n'
        "systemctl restart drop-alert.service\n"
        'echo "Rolled back to $prev"\n'
    )


def rollback(
    profile: DeployProfile,
    *,
    assume_yes: bool = False,
    confirm: Optional[Confirm] = None,
    echo: Echo = print,
) -> int:
    if not assume_yes and not _confirm(
        f"Roll back drop-alert.service on {profile.host} to the previous release? [y/N] ",
        confirm,
    ):
        echo("Cancelled.")
        return 1
    rc, out, err = run_remote_root(profile, build_rollback_script(), timeout=120)
    if out:
        echo(out)
    if rc != 0:
        echo(err or "Rollback failed.")
        return 1
    echo("Rollback complete.")
    return 0


def build_uninstall_script(purge: bool = False) -> str:
    lines = [
        "set -eu",
        "systemctl disable --now drop-alert.service 2>/dev/null || true",
        "systemctl disable --now dev-binderfs.mount 2>/dev/null || true",
        "rm -f /etc/systemd/system/drop-alert.service",
        "rm -f /etc/systemd/system/dev-binderfs.mount",
        "systemctl daemon-reload",
        "systemctl reset-failed drop-alert.service 2>/dev/null || true",
    ]
    if purge:
        lines.extend(
            [
                "rm -rf /opt/drop-alert /var/lib/drop-alert /var/log/drop-alert /etc/drop-alert",
                "if id -u dropalert >/dev/null 2>&1; then userdel dropalert 2>/dev/null || true; fi",
                'echo "Removed code, data, logs, secrets and the service user."',
            ]
        )
    else:
        lines.append('echo "Service removed; code, data, logs and secrets were kept."')
    return "\n".join(lines) + "\n"


def uninstall(
    profile: DeployProfile,
    *,
    purge: bool = False,
    assume_yes: bool = False,
    confirm: Optional[Confirm] = None,
    echo: Echo = print,
) -> int:
    action = "remove code, data, logs and secrets" if purge else "remove the service only"
    if not assume_yes and not _confirm(
        f"Uninstall Drop-Alert from {profile.host} and {action}? [y/N] ", confirm
    ):
        echo("Cancelled.")
        return 1
    rc, out, err = run_remote_root(profile, build_uninstall_script(purge), timeout=180)
    if out:
        echo(out)
    if rc != 0:
        echo(err or "Uninstall failed.")
        return 1
    echo("Uninstall complete.")
    return 0


__all__ = [
    "build_rollback_script",
    "build_uninstall_script",
    "deploy",
    "ensure_release",
    "ensure_service_account",
    "generate_master_key",
    "logs",
    "make_remote_runner",
    "prompt_secrets",
    "restart",
    "rollback",
    "root_command",
    "run_installer",
    "run_preflight",
    "run_remote_root",
    "secrets_env_content",
    "status",
    "status_script",
    "uninstall",
    "write_secrets",
]
