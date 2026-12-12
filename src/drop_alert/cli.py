"""Console entry point for the control service and local administration."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import json
import logging
import sys
from collections.abc import Sequence

from . import __version__
from .config import Settings
from .errors import DropAlertError, ErrorCode, message
from .logging_setup import configure_logging

LOG = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="drop-alert",
        description="Headless Redroid token delivery with Telegram control.",
    )
    parser.add_argument("--config", help="path to config/drop_alert.json")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command")

    run = sub.add_parser("run", help="run the event-driven control service")
    run.add_argument("--config", dest="run_config", help="config path")

    doctor = sub.add_parser("doctor", help="local VPS compatibility check")
    doctor.add_argument("--no-display-check", action="store_true", help=argparse.SUPPRESS)

    sub.add_parser("apps", help="list configured applications")

    tx = sub.add_parser("transactions", help="list recent transactions")
    tx.add_argument("--status")
    tx.add_argument("--app")
    tx.add_argument("--error", type=int)
    tx.add_argument("--order")
    tx.add_argument("--limit", type=int, default=20)

    owner = sub.add_parser("set-owner", help="bootstrap the owner Telegram ID")
    owner.add_argument("telegram_id", type=int)

    token = sub.add_parser("set-telegram-token", help="encrypt the Telegram bot token at rest")
    token.add_argument("--stdin", action="store_true")

    key = sub.add_parser("set-order-key", help="set an application ORDER_API_KEY")
    key.add_argument("app_id")

    creds = sub.add_parser("set-credentials", help="set seller credentials encrypted at rest")
    creds.add_argument("app_id")
    creds.add_argument("--username", required=True)

    sub.add_parser("session", help="show per-application session state").add_argument("app_id")

    auto = sub.add_parser("automation", help="UI automation utilities")
    auto_sub = auto.add_subparsers(dest="automation_command")
    auto_check = auto_sub.add_parser(
        "check", help="verify an app's install/version/login/screen without sending"
    )
    auto_check.add_argument("--app", required=True)

    try:
        from .deploy.cli import add_deploy_subcommands

        add_deploy_subcommands(sub)
    except Exception:  # noqa: BLE001 - deploy extras are optional at import time
        pass
    return parser


def _settings(args: argparse.Namespace) -> Settings:
    return Settings.load(getattr(args, "run_config", None) or getattr(args, "config", None))


def _open_store(settings: Settings, need_secret: bool = False):
    from .store import Store

    settings.ensure_directories()
    store = Store(settings.db_path)
    if not need_secret:
        return store, None
    from .secrets import SecretBox

    return store, SecretBox()


def command_doctor(args: argparse.Namespace) -> int:
    from .preflight import PreflightChecker

    report = PreflightChecker().run_all()
    for line in report.as_lines():
        print(("PASS " if line.endswith(": ok") else "FAIL ") + line)
    if not report.ok:
        failure = report.first_failure()
        print(f"REFUSED: {failure.sentence if failure else message(ErrorCode.PREFLIGHT_FAILED)}")
        return 2
    print("Compatible host. Redroid can be installed, subject to provider image checks.")
    return 0


def command_apps(args: argparse.Namespace) -> int:
    settings = _settings(args)
    for app in settings.applications:
        print(f"{app.app_id}: {app.name} package={app.package} automation={app.automation}")
    return 0


def command_transactions(args: argparse.Namespace) -> int:

    store, _ = _open_store(_settings(args))
    rows = store.orders(
        status=args.status, app_id=args.app, error_code=args.error, order_id=args.order, limit=args.limit
    )
    for row in rows:
        print(
            f"{row['order_id']} {row['application_id']} {row['status']} "
            f"error={row['error_code']} buyer={row['buyer_user_id']} amount={row['token_amount']}"
        )
    return 0


def command_set_owner(args: argparse.Namespace) -> int:
    store, _ = _open_store(_settings(args))
    from .models import Role

    store.add_user(args.telegram_id, Role.OWNER, "owner")
    print("Owner saved.")
    return 0


def command_set_token(args: argparse.Namespace) -> int:
    settings = _settings(args)
    store, box = _open_store(settings, True)
    token = sys.stdin.readline().strip() if args.stdin else getpass.getpass("Telegram bot token: ")
    if not token:
        print("No token entered.")
        return 2
    from .control import TOKEN_SETTING

    store.set_setting(TOKEN_SETTING, box.encrypt(token).hex())
    print("Telegram token encrypted at rest.")
    return 0


def command_set_order_key(args: argparse.Namespace) -> int:
    settings = _settings(args)
    if args.app_id not in settings.apps:
        print(f"Unknown application: {args.app_id}")
        return 2
    store, box = _open_store(settings, True)
    key = getpass.getpass("ORDER_API_KEY: ")
    if len(key) < 16:
        print("The order key must be at least 16 characters.")
        return 2
    store.save_order_key(args.app_id, box.encrypt(key))
    print("Order key encrypted at rest.")
    return 0


def command_set_credentials(args: argparse.Namespace) -> int:
    settings = _settings(args)
    if args.app_id not in settings.apps:
        print(f"Unknown application: {args.app_id}")
        return 2
    store, box = _open_store(settings, True)
    password = getpass.getpass("Seller password: ")
    payload = json.dumps({"username": args.username, "password": password})
    store.save_credential(args.app_id, box.encrypt(payload))
    print("Credentials encrypted at rest.")
    return 0


def command_session(args: argparse.Namespace) -> int:
    store, _ = _open_store(_settings(args))
    print(store.get_setting("session:" + args.app_id, "unknown"))
    return 0


def command_automation(args: argparse.Namespace) -> int:
    if getattr(args, "automation_command", None) != "check":
        print("Usage: drop-alert automation check --app <app_id>")
        return 2
    return command_automation_check(args)


def command_automation_check(args: argparse.Namespace) -> int:
    """Verify an app's automation readiness without sending any transfer."""
    from pathlib import Path

    from .automation.base import ADB, AutomationRegistry
    from .automation.install import AppInstaller, InstallError
    from .redroid.manager import RedroidManager

    settings = _settings(args)
    if args.app not in settings.apps:
        print(f"Unknown application: {args.app}")
        return 2
    app = settings.apps[args.app]
    store, _ = _open_store(settings, True)
    containers = RedroidManager(
        runtime=settings.redroid_runtime,
        image=settings.redroid_image,
        adb_host=settings.adb_host,
        adb_base_port=settings.adb_base_port,
        state_dir=settings.data_dir,
    )
    package_dir = Path(__file__).resolve().parent
    registry = AutomationRegistry(
        [str(package_dir / "automation" / "profiles"), str(Path(settings.data_dir) / "profiles")]
    )
    profile = registry.profile(app.automation)
    adb = ADB(containers.adb_serial(app))
    ok = True
    try:
        containers.start(app)
        if not containers.wait_booted(app, 60.0):
            print("FAIL: Android did not finish booting")
            return 1
        installer = AppInstaller(adb, profile, apk_dir=getattr(profile, "apk_dir", ""))
        try:
            install = installer.ensure_installed()
        except InstallError as exc:
            print(f"FAIL: {exc.plain_reason}")
            return 1
        version = install.version_name or "unknown"
        print(f"install: {install.source} version={version}")
        if profile.version_name:
            if version == profile.version_name:
                print(f"version pin: OK ({profile.version_name})")
            else:
                print(f"version pin: MISMATCH (expected {profile.version_name})")
                ok = False
        automation = registry.create(app, adb)
        automation._open_app()
        fingerprint = automation.screen_fingerprint()
        print(f"fingerprint: {fingerprint}")
        if fingerprint == "UNKNOWN":
            print("screen: FAIL (no known screen matched)")
            ok = False
        has_credentials = store.load_credential(app.app_id) is not None
        print(f"session: {store.get_setting('session:' + app.app_id, 'unknown')}")
        print(f"credentials: {'stored' if has_credentials else 'missing'}")
        if not has_credentials:
            print("login: WARN (no stored credentials; run set-credentials)")
        print("No transfer was sent.")
    finally:
        with contextlib.suppress(Exception):
            containers.stop(app)
    return 0 if ok else 1


def command_run(args: argparse.Namespace) -> int:
    settings = _settings(args)
    configure_logging(
        settings.log_dir,
        max_bytes=settings.log_max_bytes,
        backup_count=settings.log_backup_count,
    )
    from .service import DropAlertService

    service = DropAlertService(settings)
    try:
        asyncio.run(service.start())
    except KeyboardInterrupt:
        return 0
    except DropAlertError as exc:
        print(f"ERROR [{exc.code_number}] {exc.plain_reason}", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    handlers = {
        "doctor": command_doctor,
        "apps": command_apps,
        "transactions": command_transactions,
        "set-owner": command_set_owner,
        "set-telegram-token": command_set_token,
        "set-order-key": command_set_order_key,
        "set-credentials": command_set_credentials,
        "session": command_session,
        "automation": command_automation,
        "run": command_run,
    }
    handler = handlers.get(args.command)
    if handler is not None:
        try:
            return handler(args)
        except DropAlertError as exc:
            print(f"ERROR [{exc.code_number}] {exc.plain_reason}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            return 130
    # Deploy commands register their own func.
    func = getattr(args, "func", None)
    if func is not None:
        try:
            result = func(args)
            return int(result) if isinstance(result, int) else 0
        except DropAlertError as exc:
            print(f"ERROR [{exc.code_number}] {exc.plain_reason}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            return 130
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
