# ruff: noqa: UP006, UP035, UP037, UP045
"""``drop-alert deploy`` style subcommands.

The package entry point (``drop_alert.cli:main``) owns the top-level parser and
calls :func:`add_deploy_subcommands` once.  This module never writes secrets to
the local profile or to ``argv``.
"""

from __future__ import annotations

import sys
from typing import Callable

from ..errors import ErrorCode
from ..preflight import PreflightError
from . import commands
from .ssh import (
    DEFAULT_PORT,
    DEFAULT_USER,
    KNOWN_HOSTS_PATH,
    DeployError,
    DeployProfile,
    HostKeyChangedError,
    MissingToolError,
    expand,
    load_profile,
    read_password_stdin,
)


def _dispatch(handler: Callable, args) -> int:
    try:
        return int(handler(args) or 0)
    except HostKeyChangedError as exc:
        _print_host_key_warning(exc)
        return 2
    except PreflightError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except MissingToolError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except DeployError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except EOFError:
        print("No input was available, so the command was cancelled.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130


def _print_host_key_warning(error: HostKeyChangedError) -> None:
    number = int(ErrorCode.SSH_HOST_KEY_CHANGED)
    print("!!! SSH HOST KEY CHANGED WARNING !!!", file=sys.stderr)
    print(f"The pinned key for {error.host} does not match the key presented now.", file=sys.stderr)
    print(f"Refusing to connect (ErrorCode.SSH_HOST_KEY_CHANGED={number}).", file=sys.stderr)
    print(
        "Investigate the server before removing the entry from "
        f"{KNOWN_HOSTS_PATH}.",
        file=sys.stderr,
    )


def _profile_for(args) -> DeployProfile:
    profile = load_profile(args.host)
    if profile is None:
        raise DeployError(
            f"No deployment profile exists for {args.host}; run "
            f"`drop-alert deploy {args.host} --key PATH` first."
        )
    return profile


def _deploy(args) -> int:
    existing = load_profile(args.host)
    port = args.port
    user = args.user
    key = expand(args.key) if args.key else ""
    known_hosts = str(KNOWN_HOSTS_PATH)
    if existing is not None:
        if port == DEFAULT_PORT and existing.port != DEFAULT_PORT:
            port = existing.port
        if user == DEFAULT_USER and existing.user != DEFAULT_USER:
            user = existing.user
        if not key:
            key = existing.key_path
        known_hosts = existing.known_hosts

    profile = DeployProfile(
        host=args.host,
        port=port,
        user=user,
        key_path=key,
        known_hosts=known_hosts,
        app_dir=existing.app_dir if existing is not None else DeployProfile.app_dir,
        data_dir=existing.data_dir if existing is not None else DeployProfile.data_dir,
        log_dir=existing.log_dir if existing is not None else DeployProfile.log_dir,
        env_file=existing.env_file if existing is not None else DeployProfile.env_file,
        fingerprint=existing.fingerprint if existing is not None else "",
    )
    password = read_password_stdin() if args.password_stdin else None
    return commands.deploy(
        profile,
        accept_host_key=args.accept_host_key,
        password=password,
        telegram_id=args.telegram_id,
        config_path=args.config,
        assume_yes=args.yes,
    )


def cmd_deploy(args) -> int:
    return _dispatch(_deploy, args)


def _status(args) -> int:
    return commands.status(_profile_for(args))


def cmd_status(args) -> int:
    return _dispatch(_status, args)


def _logs(args) -> int:
    return commands.logs(_profile_for(args))


def cmd_logs(args) -> int:
    return _dispatch(_logs, args)


def _restart(args) -> int:
    return commands.restart(_profile_for(args), assume_yes=args.yes)


def cmd_restart(args) -> int:
    return _dispatch(_restart, args)


def _rollback(args) -> int:
    return commands.rollback(_profile_for(args), assume_yes=args.yes)


def cmd_rollback(args) -> int:
    return _dispatch(_rollback, args)


def _uninstall(args) -> int:
    return commands.uninstall(
        _profile_for(args),
        purge=args.purge,
        assume_yes=args.yes,
    )


def cmd_uninstall(args) -> int:
    return _dispatch(_uninstall, args)


def add_deploy_subcommands(subparsers) -> None:
    """Register ``deploy``, ``status``, ``logs``, ``restart``, ``rollback``, ``uninstall``."""
    deploy = subparsers.add_parser("deploy", help="Install or update Drop-Alert on a VPS over SSH.")
    deploy.add_argument("host", help="Server hostname or IP address.")
    deploy.add_argument("--port", type=int, default=22, help="SSH port (default: 22).")
    deploy.add_argument("--user", default="root", help="SSH user (default: root).")
    deploy.add_argument("--key", metavar="PATH", help="Private key path; ~ is expanded.")
    deploy.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read one password line from stdin for the first key install only.",
    )
    deploy.add_argument(
        "--accept-host-key",
        action="store_true",
        help="Accept the first host key without an interactive prompt.",
    )
    deploy.add_argument("--yes", action="store_true", help="Assume yes for non-destructive prompts.")
    deploy.add_argument("--telegram-id", help="Owner Telegram ID.")
    deploy.add_argument("--config", metavar="PATH", help="Config file to bundle as config/drop_alert.json.")
    deploy.set_defaults(func=cmd_deploy)

    for name, handler, help_text in (
        ("status", cmd_status, "Show service state and resources over SSH."),
        ("logs", cmd_logs, "Show the last 200 journal lines for drop-alert.service."),
        ("restart", cmd_restart, "Restart drop-alert.service (dangerous)."),
        ("rollback", cmd_rollback, "Switch to the previous release and restart."),
        ("uninstall", cmd_uninstall, "Stop, disable and remove the service."),
    ):
        parser = subparsers.add_parser(name, help=help_text)
        parser.add_argument("host", help="Server hostname or IP address.")
        if name in {"restart", "rollback", "uninstall"}:
            parser.add_argument("--yes", action="store_true", help="Do not ask for confirmation.")
        if name == "uninstall":
            parser.add_argument(
                "--purge",
                action="store_true",
                help="Also delete code, data, logs, secrets and the service user.",
            )
        parser.set_defaults(func=handler)


__all__ = ["add_deploy_subcommands", "cmd_deploy"]
