# ruff: noqa: E402
"""Offline tests for the SSH deployment tool.  No network and no real SSH."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import stat
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from drop_alert.deploy import commands
from drop_alert.deploy.bundle import (
    build_bundle,
    remote_release_dir,
    remote_verify_command,
)
from drop_alert.deploy.cli import add_deploy_subcommands
from drop_alert.deploy.ssh import (
    DeployError,
    DeployProfile,
    HostKeyChangedError,
    build_scp_argv,
    build_ssh_argv,
    ensure_host_key,
    known_hosts_has_host,
    load_profile,
    read_password_stdin,
)
from drop_alert.errors import ErrorCode, message
from drop_alert.preflight import PreflightError


def make_profile(tmp_path: Path) -> DeployProfile:
    return DeployProfile(
        host="203.0.113.10",
        port=2222,
        user="deploy",
        key_path=str(tmp_path / "id_ed25519"),
        known_hosts=str(tmp_path / "known_hosts"),
    )


def test_ssh_argv_pins_host_key_and_batches(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    argv = build_ssh_argv(profile, "id -u")
    joined = " ".join(argv)

    assert argv[0] == "ssh"
    assert "StrictHostKeyChecking=yes" in joined
    assert f"UserKnownHostsFile={profile.known_hosts}" in joined
    assert "BatchMode=yes" in joined
    assert "-i" in argv and profile.key_path in argv
    assert argv[-2:] == [profile.host, "id -u"]
    assert "StrictHostKeyChecking=no" not in joined
    assert "/dev/null" not in joined


def test_scp_argv_pins_host_key(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    argv = build_scp_argv(profile, "/tmp/a.tar.gz", "/tmp/b.tar.gz")
    joined = " ".join(argv)

    assert argv[0] == "scp"
    assert "-P" in argv and str(profile.port) in argv
    assert "StrictHostKeyChecking=yes" in joined
    assert f"UserKnownHostsFile={profile.known_hosts}" in joined
    assert "BatchMode=yes" in joined
    assert f"{profile.user}@{profile.host}:/tmp/b.tar.gz" in argv
    assert "StrictHostKeyChecking=no" not in joined


def test_password_argv_uses_sshpass_env_only(tmp_path: Path, monkeypatch) -> None:
    profile = make_profile(tmp_path)
    monkeypatch.setattr("drop_alert.deploy.ssh.which", lambda name: "/usr/bin/sshpass" if name == "sshpass" else None)

    argv = build_ssh_argv(profile, "true", password=True)
    joined = " ".join(argv)

    assert argv[:2] == ["sshpass", "-e"]
    assert "BatchMode=yes" not in joined
    assert "hunter2" not in joined
    assert "StrictHostKeyChecking=yes" in joined


def test_profile_stores_no_secrets_and_is_mode_600(tmp_path: Path) -> None:
    profile = make_profile(tmp_path)
    target = tmp_path / "deploy.json"
    profile.save(str(target))

    data = json.loads(target.read_text(encoding="utf-8"))
    for key in data:
        assert key not in {"password", "token", "bot_token", "telegram_token", "master_key", "secret"}
    assert "password" not in json.dumps(data).lower()
    assert "master_key" not in data

    reloaded = load_profile(profile.host, str(target))
    assert reloaded is not None
    assert reloaded.to_dict() == profile.to_dict()
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_bundle_has_checksum_and_only_required_files(tmp_path: Path) -> None:
    result = build_bundle(output_dir=tmp_path)

    assert len(result.sha256) == 64
    assert hashlib.sha256(result.path.read_bytes()).hexdigest() == result.sha256
    assert result.path.name == f"drop-alert-{result.sha256}.tar.gz"

    with tarfile.open(result.path, "r:gz") as archive:
        names = set(archive.getnames())

    assert "pyproject.toml" in names
    assert "README.md" in names
    assert "LICENSE" in names
    assert "src/drop_alert/deploy/ssh.py" in names
    assert "src/drop_alert/deploy/commands.py" in names
    assert "deploy/drop-alert.service" in names
    assert "deploy/dev-binderfs.mount" in names
    assert "deploy/secrets.env.example" in names
    assert "deploy/install.sh" in names
    assert not any(name.startswith("tests/") for name in names)
    assert not any(name.startswith("src/fiction/") for name in names)
    assert not any(name.startswith(".git/") for name in names)


def test_remote_bundle_verification_command() -> None:
    checksum = "a" * 64
    path = f"/tmp/drop-alert-{checksum}.tar.gz"
    command = remote_verify_command(path, checksum)

    assert checksum in command
    assert path in command
    assert "sha256sum -c -" in command


def test_release_directory_is_checksum_addressed() -> None:
    assert remote_release_dir("b" * 64) == "/opt/drop-alert/releases/" + "b" * 64


def test_rollback_switches_symlinks_and_restarts() -> None:
    script = commands.build_rollback_script()

    assert "ln -sfn" in script
    assert "/opt/drop-alert/current" in script
    assert "/opt/drop-alert/previous" in script
    assert "/opt/drop-alert/releases/" in script
    assert "systemctl restart drop-alert.service" in script


def test_preflight_rejection_is_one_sentence() -> None:
    def fake_runner(command: str) -> tuple:
        if "printf 'DRM" in command:
            return 0, "DRM\n0x030000\n", ""
        return 0, "", ""

    lines: list[str] = []
    with pytest.raises(PreflightError) as caught:
        commands.run_preflight(fake_runner, echo=lines.append)

    assert str(caught.value) == message(ErrorCode.VGA_GPU_DETECTED)
    assert caught.value.failure.code is ErrorCode.VGA_GPU_DETECTED
    assert lines


def test_secrets_env_content_rejects_newlines() -> None:
    with pytest.raises(DeployError):
        commands.secrets_env_content(
            {"token": "bad\nvalue", "owner_telegram_id": "1", "master_key": "a" * 44}
        )


def test_host_key_pinning_first_use_saves_and_reuses(tmp_path: Path, monkeypatch) -> None:
    profile = make_profile(tmp_path)
    key_line = (
        f"[{profile.host}]:{profile.port} ssh-ed25519 "
        "AAAAC3NzaC1lZDI1NTE5AAAAIB3testkey"
    )
    calls = {"scan": 0}

    def fake_scan(host: str, port: int = 22, timeout: int = 20) -> str:
        calls["scan"] += 1
        return key_line + "\n"

    monkeypatch.setattr("drop_alert.deploy.ssh.scan_host_keys", fake_scan)
    monkeypatch.setattr(
        "drop_alert.deploy.ssh.fingerprints",
        lambda text: ["ssh-ed25519 SHA256:abcdefghijklmnopqrstuvwxzy0123456789ABCDEFG"],
    )
    out: list[str] = []
    result = ensure_host_key(
        profile,
        accept=False,
        reader=lambda _: "yes\n",
        output=out.append,
    )

    assert calls["scan"] == 1
    assert result.fingerprint.startswith("ssh-ed25519 SHA256:")
    assert known_hosts_has_host(profile.known_hosts, profile.host, profile.port)
    assert any("Host key:" in line for line in out)

    result2 = ensure_host_key(profile, accept=False, reader=lambda _: "no\n", output=lambda _: None)
    assert calls["scan"] == 1
    assert result2.fingerprint == result.fingerprint


def test_host_key_change_is_reported_loudly(tmp_path: Path, monkeypatch) -> None:
    profile = make_profile(tmp_path)
    monkeypatch.setattr(
        "drop_alert.deploy.ssh._run",
        lambda *a, **k: (255, "", "WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!"),
    )
    from drop_alert.deploy.ssh import run_ssh

    with pytest.raises(HostKeyChangedError) as caught:
        run_ssh(profile, "true")
    assert caught.value.host == profile.host

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    add_deploy_subcommands(sub)
    args = parser.parse_args(["status", profile.host])
    monkeypatch.setattr(
        "drop_alert.deploy.cli.load_profile",
        lambda host, path=None: profile,
    )
    monkeypatch.setattr(
        "drop_alert.deploy.commands.status",
        lambda *a, **k: (_ for _ in ()).throw(HostKeyChangedError(profile.host)),
    )
    err = io.StringIO()
    old = sys.stderr
    try:
        sys.stderr = err
        rc = args.func(args)
    finally:
        sys.stderr = old
    assert rc == 2
    text = err.getvalue()
    assert "HOST KEY CHANGED WARNING" in text
    assert "ErrorCode.SSH_HOST_KEY_CHANGED=1034" in text


def test_password_stdin_and_first_use_bootstrap_do_not_leak(tmp_path: Path, monkeypatch) -> None:
    password = read_password_stdin(io.StringIO("s3cret\n"))
    assert password == "s3cret"
    with pytest.raises(DeployError):
        read_password_stdin(io.StringIO(""))

    profile = make_profile(tmp_path)
    calls = {}

    monkeypatch.setattr("drop_alert.deploy.ssh.which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(
        "drop_alert.deploy.ssh.public_key_for",
        lambda key: "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAItest drop@test",
    )

    def fake_run_ssh(prof, command, *, password=None, timeout=60, input_text=None):
        calls["password"] = password
        calls["command"] = command
        calls["argv_password"] = None
        return 0, "", ""

    monkeypatch.setattr("drop_alert.deploy.ssh.run_ssh", fake_run_ssh)
    from drop_alert.deploy.ssh import bootstrap_public_key

    bootstrap_public_key(profile, profile.key_path, "s3cret")
    assert calls["password"] == "s3cret"
    assert "s3cret" not in calls["command"]
    assert "authorized_keys" in calls["command"]

    monkeypatch.setattr("drop_alert.deploy.ssh.which", lambda name: "/usr/bin/sshpass" if name == "sshpass" else None)
    argv = build_ssh_argv(profile, "true", password=True)
    assert argv[:2] == ["sshpass", "-e"]
    assert "s3cret" not in " ".join(argv)


def test_write_secrets_uses_stdin_and_no_secret_args(tmp_path: Path, monkeypatch) -> None:
    profile = make_profile(tmp_path)
    captured = {}

    def fake_run_ssh(prof, command, *, password=None, timeout=60, input_text=None):
        captured["command"] = command
        captured["input_text"] = input_text
        captured["password"] = password
        return 0, "", ""

    monkeypatch.setattr(commands, "run_ssh", fake_run_ssh)
    values = {"token": "bot-token", "owner_telegram_id": "123", "master_key": "m" * 44}
    commands.write_secrets(profile, values, echo=lambda _: None)

    assert captured["password"] is None
    assert "bot-token" not in captured["command"]
    assert "123" not in captured["command"]
    assert "m" * 44 not in captured["command"]
    assert "DROP_ALERT_TELEGRAM_TOKEN=bot-token" in captured["input_text"]
    assert "DROP_ALERT_OWNER_TELEGRAM_ID=123" in captured["input_text"]
    assert "DROP_ALERT_MASTER_KEY=" in captured["input_text"]
    assert "chmod 600" in captured["command"]


def test_ensure_release_verifies_checksum_and_reuses_existing(tmp_path: Path, monkeypatch) -> None:
    profile = make_profile(tmp_path)
    bundle = build_bundle(output_dir=tmp_path)
    calls = []

    def runner(script: str):
        calls.append(script)
        if script.startswith("test -f "):
            return 0, "yes", ""
        return 0, "", ""

    release, uploaded = commands.ensure_release(profile, bundle, runner, echo=lambda _: None)
    assert uploaded is False
    assert release == remote_release_dir(bundle.sha256)
    assert any("test -f " in c and ".drop-alert-complete" in c for c in calls)

    calls.clear()

    def runner_upload(script: str):
        calls.append(script)
        if script.startswith("test -f "):
            return 0, "", ""
        if "sha256sum -c -" in script:
            return 0, "ok", ""
        return 0, "", ""

    root_calls = []

    def fake_root(prof, script, *, timeout=300):
        root_calls.append(script)
        return 0, "", ""

    monkeypatch.setattr(commands, "run_scp", lambda *a, **k: (0, "", ""))
    monkeypatch.setattr(commands, "run_remote_root", fake_root)
    release2, uploaded2 = commands.ensure_release(profile, bundle, runner_upload, echo=lambda _: None)
    assert uploaded2 is True
    assert release2 == release
    assert any("sha256sum -c -" in c for c in calls)
    assert any(".drop-alert-complete" in script for script in root_calls)


def test_ensure_release_rejects_bad_checksum(tmp_path: Path, monkeypatch) -> None:
    profile = make_profile(tmp_path)
    bundle = build_bundle(output_dir=tmp_path)

    def runner(script: str):
        if script.startswith("test -f "):
            return 0, "", ""
        if "sha256sum -c -" in script:
            return 1, "", "FAILED"
        return 0, "", ""

    monkeypatch.setattr(commands, "run_scp", lambda *a, **k: (0, "", ""))
    monkeypatch.setattr(commands, "run_remote_root", lambda *a, **k: (0, "", ""))
    with pytest.raises(DeployError, match="sha256 verification"):
        commands.ensure_release(profile, bundle, runner, echo=lambda _: None)


def test_rollback_retention_and_uninstall_modes(tmp_path: Path) -> None:
    from drop_alert.deploy.bundle import installer_script

    script = installer_script()
    assert 'groupadd --system "$SERVICE_USER"' in script
    assert 'useradd --system --gid "$SERVICE_USER"' in script
    assert 'ln -sfn "$PREVIOUS" "$APP_ROOT/previous"' in script
    assert 'ln -sfn "$RELEASE_DIR" "$APP_ROOT/current"' in script

    rollback = commands.build_rollback_script()
    assert "readlink -f /opt/drop-alert/current 2>/dev/null || true" in rollback
    assert "readlink -f /opt/drop-alert/previous 2>/dev/null || true" in rollback
    assert "No previous release is available." in rollback
    assert 'ln -sfn "$prev" /opt/drop-alert/current' in rollback
    assert 'ln -sfn "$cur" /opt/drop-alert/previous' in rollback
    assert "systemctl restart drop-alert.service" in rollback

    uninstall = commands.build_uninstall_script(purge=False)
    assert "systemctl disable --now drop-alert.service" in uninstall
    assert "systemctl disable --now dev-binderfs.mount" in uninstall
    assert "rm -rf /opt/drop-alert /var/lib/drop-alert" not in uninstall
    assert "kept" in uninstall

    purge = commands.build_uninstall_script(purge=True)
    assert "rm -rf /opt/drop-alert /var/lib/drop-alert /var/log/drop-alert /etc/drop-alert" in purge
    assert "userdel dropalert" in purge


def test_first_deploy_creates_service_account_before_secrets(tmp_path: Path, monkeypatch) -> None:
    profile = make_profile(tmp_path)
    captured = {}

    def fake_root(prof, script, *, timeout=300):
        captured["script"] = script
        return 0, "", ""

    monkeypatch.setattr(commands, "run_remote_root", fake_root)
    commands.ensure_service_account(profile, echo=lambda _: None)

    script = captured["script"]
    assert "getent group dropalert" in script
    assert "groupadd --system dropalert" in script
    assert "useradd --system --gid dropalert" in script
    assert "install -d -m 0750 -o root -g dropalert /etc/drop-alert" in script
    assert "password" not in script.lower()


def test_deploy_order_clears_password_and_writes_secrets_after_account(
    tmp_path: Path, monkeypatch
) -> None:
    profile = make_profile(tmp_path)
    events = []

    class FakeBundle:
        path = tmp_path / "drop-alert.tar.gz"
        sha256 = "a" * 64
        size = 1
        name = "drop-alert.tar.gz"

    monkeypatch.setattr(commands, "require_tools", lambda names: None)
    monkeypatch.setattr(commands, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(commands, "ensure_host_key", lambda prof, **kwargs: prof)
    monkeypatch.setattr(
        commands.DeployProfile,
        "save",
        lambda self, path=None: Path(path or tmp_path / "deploy.json"),
    )
    monkeypatch.setattr(
        commands,
        "bootstrap_public_key",
        lambda prof, key, password: events.append(("bootstrap", password)),
    )
    monkeypatch.setattr(
        commands,
        "make_remote_runner",
        lambda prof, timeout=120: (lambda script: (0, "", "")),
    )
    monkeypatch.setattr(
        commands, "run_preflight", lambda runner, echo: events.append(("preflight", None))
    )
    monkeypatch.setattr(commands.bundle_mod, "build_bundle", lambda **kwargs: FakeBundle())
    def fake_ensure_release(prof, bundle, runner, echo):
        events.append(("release", None))
        return ("release", True)

    monkeypatch.setattr(commands, "ensure_release", fake_ensure_release)
    monkeypatch.setattr(
        commands,
        "prompt_secrets",
        lambda telegram_id, echo: {"token": "t", "owner_telegram_id": "1", "master_key": "m"},
    )
    monkeypatch.setattr(
        commands,
        "ensure_service_account",
        lambda prof, echo: events.append(("account", None)),
    )
    monkeypatch.setattr(
        commands, "write_secrets", lambda prof, values, echo: events.append(("secrets", None))
    )
    monkeypatch.setattr(
        commands, "run_installer", lambda prof, release, echo: events.append(("installer", None))
    )

    assert commands.deploy(profile, password="pw", telegram_id="1", echo=lambda _: None) == 0
    names = [event[0] for event in events]
    assert names == ["bootstrap", "preflight", "release", "account", "secrets", "installer"]
    assert events[0][1] == "pw"
    assert all(event[1] is None for event in events[1:])


def test_documented_commands_are_registered_and_callable(tmp_path: Path, monkeypatch) -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    add_deploy_subcommands(sub)

    names = sub.choices.keys()
    for name in ("deploy", "status", "logs", "restart", "rollback", "uninstall"):
        assert name in names

    profile = make_profile(tmp_path)
    monkeypatch.setattr("drop_alert.deploy.cli.load_profile", lambda host, path=None: profile)
    monkeypatch.setattr(commands, "run_remote_root", lambda *a, **k: (0, "ok", ""))

    for argv, expected in [
        (["status", profile.host], 0),
        (["logs", profile.host], 0),
        (["restart", profile.host, "--yes"], 0),
        (["rollback", profile.host, "--yes"], 0),
        (["uninstall", profile.host, "--yes"], 0),
    ]:
        args = parser.parse_args(argv)
        assert args.func(args) == expected

    deploy_parser = sub.choices["deploy"]
    help_text = deploy_parser.format_help()
    for token in ["--port", "--user", "--key", "--password-stdin", "--accept-host-key", "--yes", "--telegram-id", "--config"]:
        assert token in help_text
