"""Console entry point for the control service and local administration."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import json
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, overload

from . import __version__
from .config import Settings
from .errors import DropAlertError, ErrorCode, message
from .logging_setup import configure_logging

if TYPE_CHECKING:
    from .secrets import SecretBox
    from .store import Store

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
    auto_discover = auto_sub.add_parser(
        "discover", help="dump visible UI elements (ids/bounds) for profile authoring"
    )
    auto_discover.add_argument("--app", required=True)
    auto_discover.add_argument("--out", help="write JSON to this file (default: <data_dir>/profiles/<app_id>.elements.json)")
    auto_discover.add_argument("--write-profile", help="also write a profile skeleton JSON to this path")
    auto_correct = auto_sub.add_parser(
        "correct", help="record an operator role correction across apps"
    )
    auto_correct.add_argument("--role", required=True)
    auto_correct.add_argument("--token", required=True)
    auto_correct.add_argument(
        "--out", help="correction JSON path (default: <data_dir>/profiles/role_corrections.json)"
    )

    wf = sub.add_parser("workflow", help="role-based workflow authoring and execution")
    wf_sub = wf.add_subparsers(dest="workflow_command")

    wf_build = wf_sub.add_parser("build", help="create or replace a per-app workflow")
    wf_build.add_argument("--app", required=True)
    wf_build.add_argument(
        "--package", help="Play Store application id; must match the configured package"
    )
    wf_build.add_argument(
        "--from-discovery", help="seed role-only steps from an automation discover JSON"
    )
    wf_build.add_argument(
        "--path", help="workflow JSON path (default: <data_dir>/workflows/<app>.json)"
    )

    wf_view = wf_sub.add_parser("view", help="print a workflow in the terminal")
    wf_view.add_argument("--app", required=True)
    wf_view.add_argument("--path", help="workflow JSON path")

    wf_add = wf_sub.add_parser("add", help="append one role-based step")
    wf_add.add_argument("--app", required=True)
    wf_add.add_argument("--role", default="")
    wf_add.add_argument(
        "--action",
        required=True,
        choices=(
            "click",
            "tap",
            "type",
            "swipe",
            "back",
            "wait",
            "otp",
            "await_otp_via_telegram",
        ),
    )
    wf_add.add_argument("--index", type=int)
    wf_add.add_argument("--value")
    wf_add.add_argument("--secret", action="store_true")
    wf_add.add_argument("--path", help="workflow JSON path")

    wf_edit = wf_sub.add_parser(
        "edit", help="view, reorder, replace, insert, delete, or update credentials"
    )
    wf_edit.add_argument("--app", required=True)
    wf_edit.add_argument("--path", help="workflow JSON path")
    wf_edit.add_argument("--insert", type=int, metavar="POS")
    wf_edit.add_argument("--replace", type=int, metavar="POS")
    wf_edit.add_argument("--delete", type=int, metavar="POS")
    wf_edit.add_argument("--reorder", type=int, nargs=2, metavar=("SRC", "DST"))
    wf_edit.add_argument("--role", default="")
    wf_edit.add_argument("--action", default="click")
    wf_edit.add_argument("--index", type=int)
    wf_edit.add_argument("--value")
    wf_edit.add_argument("--secret", action="store_true")
    wf_edit.add_argument("--username", help="set encrypted username; prompts for password")

    wf_run = wf_sub.add_parser("run", help="install, open, and run a saved workflow")
    wf_run.add_argument("--app", required=True)
    wf_run.add_argument("--order", required=True, help="confirmed order ID")
    wf_run.add_argument("--path", help="workflow JSON path")
    wf_run.add_argument(
        "--screenshot-dir", help="challenge evidence dir (default: <data_dir>/challenges/<app>)"
    )

    try:
        from .deploy.cli import add_deploy_subcommands

        add_deploy_subcommands(sub)
    except Exception:  # noqa: BLE001 - deploy extras are optional at import time
        pass
    return parser


def _settings(args: argparse.Namespace) -> Settings:
    return Settings.load(getattr(args, "run_config", None) or getattr(args, "config", None))


@overload
def _open_store(settings: Settings, need_secret: Literal[False] = False) -> tuple[Store, None]: ...


@overload
def _open_store(settings: Settings, need_secret: Literal[True]) -> tuple[Store, SecretBox]: ...


def _open_store(settings: Settings, need_secret: bool = False) -> tuple[Store, SecretBox | None]:
    from .store import Store

    settings.ensure_directories()
    store = Store(settings.db_path)
    if not need_secret:
        return store, None
    from .secrets import SecretBox

    return store, SecretBox()


def _workflow_path(settings: Settings, app_id: str, explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    return Path(settings.data_dir) / "workflows" / f"{app_id}.json"


def _corrections_path(settings: Settings, explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    return Path(settings.data_dir) / "profiles" / "role_corrections.json"


def _workflow_package(settings: Settings, args: argparse.Namespace) -> str:
    app = settings.app(args.app)
    configured = str(app.package or "").strip()
    supplied = str(getattr(args, "package", "") or "").strip()
    if supplied and supplied != configured:
        print("ERROR: --package does not match the configured application package", file=sys.stderr)
        return ""
    package = supplied or configured
    if not package:
        print("ERROR: application package (Play Store application id) is required", file=sys.stderr)
    return package


def _load_workflow(
    settings: Settings,
    args: argparse.Namespace,
    store: Store | None = None,
    secretbox: SecretBox | None = None,
):
    from .workflow import Workflow

    path = _workflow_path(settings, args.app, getattr(args, "path", None))
    if not path.is_file():
        print(f"Workflow not found: {path}", file=sys.stderr)
        return None, path
    try:
        return Workflow.load(str(path), store=store, secretbox=secretbox), path
    except (OSError, ValueError) as exc:
        print(f"Invalid workflow: {exc}", file=sys.stderr)
        return None, path


def _save_workflow(workflow, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    workflow.save(str(path))
    print(f"workflow: {path}")


def _step_from_args(workflow, args: argparse.Namespace):
    return workflow.build_step_from_command(
        getattr(args, "role", "") or "",
        getattr(args, "action", "click") or "click",
        getattr(args, "index", None),
        getattr(args, "value", None),
        bool(getattr(args, "secret", False)),
    )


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
    with contextlib.closing(store):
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

    with contextlib.closing(store):
        store.add_user(args.telegram_id, Role.OWNER, "owner")
    print("Owner saved.")
    return 0


def command_set_token(args: argparse.Namespace) -> int:
    settings = _settings(args)
    store, box = _open_store(settings, True)
    with contextlib.closing(store):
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
    with contextlib.closing(store):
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
    with contextlib.closing(store):
        password = getpass.getpass("Seller password: ")
        payload = json.dumps({"username": args.username, "password": password})
        store.save_credential(args.app_id, box.encrypt(payload))
    print("Credentials encrypted at rest.")
    return 0


def command_session(args: argparse.Namespace) -> int:
    store, _ = _open_store(_settings(args))
    with contextlib.closing(store):
        print(store.get_setting("session:" + args.app_id, "unknown"))
    return 0


def command_automation(args: argparse.Namespace) -> int:
    cmd = getattr(args, "automation_command", None)
    if cmd == "check":
        return command_automation_check(args)
    if cmd == "discover":
        return command_automation_discover(args)
    if cmd == "correct":
        return command_automation_correct(args)
    print("Usage: drop-alert automation <check|discover|correct>")
    return 2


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
    store, _ = _open_store(settings)
    with contextlib.closing(store):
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


def command_automation_discover(args: argparse.Namespace) -> int:
    """Dump visible UI elements for profile authoring (no transfer, no credentials typed)."""
    from pathlib import Path

    from .automation.base import ADB, AutomationRegistry

    settings = _settings(args)
    if args.app not in settings.apps:
        print(f"Unknown application: {args.app}")
        return 2
    app = settings.apps[args.app]
    store, _ = _open_store(settings)
    with contextlib.closing(store):
        from .redroid.manager import RedroidManager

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
        out = Path(args.out) if getattr(args, "out", None) else Path(settings.data_dir) / "profiles" / f"{app.app_id}.elements.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        try:
            containers.start(app)
            if not containers.wait_booted(app, 60.0):
                print("FAIL: Android did not finish booting")
                return 1
            adb = ADB(containers.adb_serial(app))
            # Open app so the user sees the relevant screen (login tab etc).
            try:
                profile = registry.profile(app.automation)
                automation = registry.create(app, adb)
                automation._open_app()
                package = profile.package
            except Exception:
                package = app.package
            dump = adb.dump()
            from .automation.base import classify_elements
            from .automation.role import (
                THRESHOLD,
                RoleClassifier,
                RoleCorrections,
                suggest_role_steps,
            )

            field_map = classify_elements(dump)
            legacy_roles = field_map.get("roles", {})
            corrections = RoleCorrections.load(str(_corrections_path(settings)))
            classifier = RoleClassifier(corrections)
            classified: list[dict[str, Any]] = []
            for index, node in enumerate(dump.nodes):
                if not node.visible:
                    continue
                result = classifier.classify(node, dump)
                classified.append(
                    {
                        "index": index,
                        "role": result.role,
                        "confidence": result.confidence,
                        "signals": result.signals,
                        "bounds": list(node.bounds),
                        "center": list(node.center),
                    }
                )
            roles: dict[str, dict[str, Any]] = {}
            for item in classified:
                if item["role"] != "unknown" and item["role"] not in roles:
                    roles[item["role"]] = item
            review_queue: list[dict[str, Any]] = [
                item
                for item in classified
                if item["role"] == "unknown" or item["confidence"] < THRESHOLD
            ]
            role_steps = suggest_role_steps(dump, classifier)
            suggested: dict[str, Any] = {
                "workflow": role_steps,
                "login_flow": [],
                "send_flow": [],
                "notes": (
                    "Workflow steps are role-only. Review review_queue for low-confidence elements."
                ),
            }
            if "username_field" in legacy_roles:
                suggested["login_flow"].append(
                    {
                        "action": "type",
                        "selector": legacy_roles["username_field"]["selector"],
                        "value": "{{username}}",
                    }
                )
            if "password_field" in legacy_roles:
                suggested["login_flow"].append(
                    {
                        "action": "type",
                        "selector": legacy_roles["password_field"]["selector"],
                        "value": "{{password}}",
                        "secret": True,
                    }
                )
            if "login_button" in legacy_roles:
                suggested["login_flow"].append(
                    {
                        "action": "tap",
                        "selector": legacy_roles["login_button"]["selector"],
                    }
                )
            if "recipient_field" in legacy_roles:
                suggested["send_flow"].append(
                    {
                        "action": "type",
                        "selector": legacy_roles["recipient_field"]["selector"],
                        "value": "{{recipient_id}}",
                    }
                )
            if "amount_field" in legacy_roles:
                suggested["send_flow"].append(
                    {
                        "action": "type",
                        "selector": legacy_roles["amount_field"]["selector"],
                        "value": "{{amount}}",
                    }
                )
            if "confirm_button" in legacy_roles:
                suggested["send_flow"].append(
                    {
                        "action": "tap",
                        "selector": legacy_roles["confirm_button"]["selector"],
                        "point_of_no_return": True,
                    }
                )
            elements = dump.elements()
            payload = {
                "app_id": app.app_id,
                "package": package,
                "element_count": len(elements),
                "elements": elements,
                "field_map": field_map,
                "roles": roles,
                "review_queue": review_queue,
                "workflow": role_steps,
                "suggested_profile": suggested,
            }
            out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"saved: {out}")
            print(f"elements: {len(elements)}")
            for role, item in roles.items():
                print(
                    f"role: {role} confidence={item['confidence']:.2f} "
                    f"index={item['index']} center={item['center']}"
                )
            if not roles:
                print("roles: none detected (review elements list)")
            if review_queue:
                print(f"review_queue: {len(review_queue)} low-confidence elements")
            if role_steps:
                print(f"workflow_steps: {len(role_steps)} role-only steps")
            profile_out = getattr(args, "write_profile", None)
            if profile_out:
                p = Path(profile_out)
                p.parent.mkdir(parents=True, exist_ok=True)
                skeleton = {
                    "profile_id": app.app_id,
                    "version": "1",
                    "package": package,
                    "app_id": app.app_id,
                    "tos_acknowledged": True,
                    "min_version": "REPLACE_ME",
                    "login_flow": suggested["login_flow"],
                    "logged_in_check": {},
                    "send_flow": suggested["send_flow"],
                    "success_texts": ["success", "sent", "completed"],
                    "challenge_keywords": ["otp", "captcha", "verification"],
                    "otp_field": (
                        [legacy_roles["otp_field"]["selector"]]
                        if "otp_field" in legacy_roles
                        else []
                    ),
                    "captcha_field": [],
                    "challenge_submit": (
                        [legacy_roles["confirm_button"]["selector"]]
                        if "confirm_button" in legacy_roles
                        else []
                    ),
                }
                p.write_text(json.dumps(skeleton, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                print(f"profile_skeleton: {p}")
            return 0
        finally:
            with contextlib.suppress(Exception):
                containers.stop(app)

def command_workflow(args: argparse.Namespace) -> int:
    handlers = {
        "build": command_workflow_build,
        "view": command_workflow_view,
        "add": command_workflow_add,
        "edit": command_workflow_edit,
        "run": command_workflow_run,
    }
    command = getattr(args, "workflow_command", None)
    if not isinstance(command, str):
        print("Usage: drop-alert workflow <build|view|add|edit|run> --app <app_id>")
        return 2
    handler = handlers.get(command)
    if handler is not None:
        return handler(args)
    print(
        "Usage: drop-alert workflow <build|view|add|edit|run> --app <app_id>"
    )
    return 2


def command_workflow_build(args: argparse.Namespace) -> int:
    from .workflow import Workflow

    settings = _settings(args)
    package = _workflow_package(settings, args)
    if not package:
        return 2
    steps: list = []
    source = getattr(args, "from_discovery", None)
    if source:
        try:
            payload = json.loads(Path(source).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"Invalid discovery JSON: {exc}", file=sys.stderr)
            return 2
        discovered = payload.get("workflow") if isinstance(payload, dict) else None
        if not isinstance(discovered, list):
            print("Discovery JSON has no role-only workflow steps", file=sys.stderr)
            return 2
        try:
            steps = Workflow(args.app, package, discovered).steps
        except ValueError as exc:
            print(f"Invalid discovered workflow: {exc}", file=sys.stderr)
            return 2
    workflow = Workflow(args.app, package, steps)
    path = _workflow_path(settings, args.app, getattr(args, "path", None))
    _save_workflow(workflow, path)
    print(workflow.view())
    return 0


def command_workflow_view(args: argparse.Namespace) -> int:
    settings = _settings(args)
    store, _ = _open_store(settings)
    with contextlib.closing(store):
        workflow, _ = _load_workflow(settings, args, store=store)
        if workflow is None:
            return 2
        print(workflow.view())
    return 0


def command_workflow_add(args: argparse.Namespace) -> int:
    settings = _settings(args)
    box: SecretBox | None
    if bool(getattr(args, "secret", False)):
        store, box = _open_store(settings, True)
    else:
        store, box = _open_store(settings)
    with contextlib.closing(store):
        workflow, path = _load_workflow(settings, args, store=store, secretbox=box)
        if workflow is None:
            return 2
        try:
            workflow.steps.append(_step_from_args(workflow, args))
            workflow.validate()
        except (ValueError, TypeError) as exc:
            print(f"Invalid step: {exc}", file=sys.stderr)
            return 2
        _save_workflow(workflow, path)
        print(workflow.view())
    return 0


def command_workflow_edit(args: argparse.Namespace) -> int:
    settings = _settings(args)
    need_secret = bool(getattr(args, "username", None) or getattr(args, "secret", False))
    box: SecretBox | None
    if need_secret:
        store, box = _open_store(settings, True)
    else:
        store, box = _open_store(settings)
    with contextlib.closing(store):
        workflow, path = _load_workflow(settings, args, store=store, secretbox=box)
        if workflow is None:
            return 2
        edits = (
            getattr(args, "insert", None) is not None,
            getattr(args, "replace", None) is not None,
            getattr(args, "delete", None) is not None,
            getattr(args, "reorder", None) is not None,
        )
        if sum(edits) > 1:
            print("Choose only one of --insert, --replace, --delete, --reorder", file=sys.stderr)
            return 2
        try:
            if getattr(args, "username", None):
                workflow.set_credentials(args.username, getpass.getpass("Seller password: "))
                print("Credentials encrypted at rest.")
            if edits[0]:
                print(workflow.insert(args.insert, _step_from_args(workflow, args)))
            elif edits[1]:
                print(workflow.replace(args.replace, _step_from_args(workflow, args)))
            elif edits[2]:
                print(workflow.delete(args.delete))
            elif edits[3]:
                print(workflow.reorder(args.reorder[0], args.reorder[1]))
            else:
                print(workflow.view())
            if any(edits):
                _save_workflow(workflow, path)
        except (ValueError, IndexError, TypeError) as exc:
            print(f"Edit failed: {exc}", file=sys.stderr)
            return 2
    return 0


def command_workflow_run(args: argparse.Namespace) -> int:
    from .automation.base import ADB, AutomationRegistry
    from .automation.install import AppInstaller
    from .automation.role import RoleClassifier, RoleCorrections, resolve_role
    from .models import Order
    from .redroid.manager import RedroidManager

    settings = _settings(args)
    settings.ensure_directories()
    app = settings.app(args.app)
    store, box = _open_store(settings, True)
    with contextlib.closing(store):
        workflow, _ = _load_workflow(settings, args, store=store, secretbox=box)
        if workflow is None:
            return 2
        if workflow.package != app.package or workflow.app_id != app.app_id:
            print("Workflow app_id/package does not match the configured application", file=sys.stderr)
            return 2
        row = store.get_order(args.order)
        if row is None:
            print(f"Order not found: {args.order}", file=sys.stderr)
            return 2
        try:
            order = Order.from_mapping(row)
        except ValueError as exc:
            print(f"Invalid order: {exc}", file=sys.stderr)
            return 2
        if order.application_id != app.app_id:
            print(f"Order {args.order} does not match the configured application", file=sys.stderr)
            return 2
        package_dir = Path(__file__).resolve().parent
        registry = AutomationRegistry(
            [str(package_dir / "automation" / "profiles"), str(Path(settings.data_dir) / "profiles")]
        )
        containers = RedroidManager(
            runtime=settings.redroid_runtime,
            image=app.image,
            adb_host=settings.adb_host,
            adb_base_port=settings.adb_base_port,
            state_dir=settings.data_dir,
        )
        screenshot_dir = (
            Path(args.screenshot_dir)
            if getattr(args, "screenshot_dir", None)
            else Path(settings.data_dir) / "challenges" / app.app_id
        )
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        bridge = None
        try:
            containers.start(app)
            if not containers.wait_booted(app, 60.0):
                print("FAIL: Android did not finish booting")
                return 1
            adb = ADB(containers.adb_serial(app))
            profile = registry.profile(app.automation)
            installer = AppInstaller(adb, profile, apk_dir=getattr(profile, "apk_dir", ""))
            install = installer.ensure_installed()
            print(f"install: {install.source} version={install.version_name or 'unknown'}")
            installer.prepare_device()
            automation = registry.create(app, adb)
            automation._open_app()
            classifier = RoleClassifier(RoleCorrections.load(str(_corrections_path(settings))))
            def resolver(dump, role, index=None):
                return resolve_role(dump, role, index, classifier)
            otp_handler = None
            if any(step.type == "await_otp_via_telegram" for step in workflow.steps):
                from .telegram.client import TelegramClient
                from .telegram.otp import OtpChallengeHandler
                from .telegram.sync import TelegramOtpBridge

                raw = store.get_setting("telegram_token", "")
                token = (
                    box.decrypt(bytes.fromhex(raw))
                    if raw
                    else os.environ.get(settings.telegram_token_env, "")
                )
                owner = int(settings.owner_telegram_id or 0)
                if not token or not owner:
                    print(
                        "OTP workflows require an owner Telegram ID and a configured token",
                        file=sys.stderr,
                    )
                    return 2
                client = TelegramClient(
                    token,
                    owner_chat_id=owner,
                    timeout=settings.telegram_poll_timeout,
                )
                bridge = TelegramOtpBridge(
                    client, poll_timeout=settings.telegram_poll_timeout
                )
                otp_handler = OtpChallengeHandler(
                    adb,
                    bridge,
                    owner,
                    app.app_id,
                    workflow_step="workflow",
                    screenshot_dir=str(screenshot_dir),
                )
                bridge.attach(otp_handler)
                bridge.start()
            workflow.run(automation, resolver, otp_handler, order=order)
            print("workflow: completed")
            return 0
        finally:
            if bridge is not None:
                bridge.stop()
            with contextlib.suppress(Exception):
                containers.stop(app)


def command_automation_correct(args: argparse.Namespace) -> int:
    from .automation.role import RoleCorrections

    settings = _settings(args)
    path = _corrections_path(settings, getattr(args, "out", None))
    corrections = RoleCorrections.load(str(path))
    try:
        corrections.add_token(args.token, args.role)
    except ValueError as exc:
        print(f"Invalid correction: {exc}", file=sys.stderr)
        return 2
    corrections.save(str(path))
    print(f"correction: role={args.role} token={args.token}")
    print(f"saved: {path}")
    return 0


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
        "workflow": command_workflow,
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
