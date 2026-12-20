"""Fiction command line interface.

The CLI is a thin, dependency-free entry point. It never imports optional
integrations (Playwright, PySide6, Ollama) unless a subcommand needs them.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from typing import Any

from fiction import __version__

LOG = logging.getLogger("fiction.cli")


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, default=str, sort_keys=True))


def cmd_version(_: argparse.Namespace) -> int:
    print(f"fiction {__version__}")
    print(f"python {sys.version.split()[0]}")
    return 0


def cmd_config(args: argparse.Namespace) -> int:
    from fiction.core.config import FictionConfig

    config = FictionConfig.load(args.path)
    _print_json(config.as_dict())
    return 0


def cmd_doctor(_: argparse.Namespace) -> int:
    from fiction.core.exceptions import FictionError
    from fiction.platforms.linux.environment import (
        detect_accessibility,
        detect_distro,
        detect_environment,
    )

    try:
        report: dict[str, Any] = {
            "python": sys.version.split()[0],
            "environment": detect_environment().__dict__,
            "distro": detect_distro(),
            "accessibility": detect_accessibility(),
        }
    except FictionError as exc:  # pragma: no cover - defensive
        print(f"doctor failed: {exc}", file=sys.stderr)
        return 1

    warnings: list[str] = []
    env = report["environment"]
    if env.get("protocol") == "wayland" and not report["accessibility"].get("available"):
        warnings.append(
            "Wayland session without an accessibility bus: input/accessibility "
            "capabilities will be reported as unavailable rather than faked."
        )
    report["warnings"] = warnings
    _print_json(report)
    return 0


async def _apps_async(limit: int) -> list[dict[str, Any]]:
    from fiction.core.runtime import Runtime
    from fiction.platforms.linux.driver import LinuxDriver

    runtime = Runtime()
    await runtime.start()
    driver = LinuxDriver()
    try:
        await driver.connect()
        apps = await driver.discover_applications()
        return [
            {
                "id": app.id,
                "name": app.name,
                "executable": app.executable,
                "running": app.running,
            }
            for app in apps[:limit]
        ]
    finally:
        await driver.disconnect()
        await runtime.stop()


def cmd_apps(args: argparse.Namespace) -> int:
    apps = asyncio.run(_apps_async(args.limit))
    if args.app:
        apps = [app for app in apps if app.get("id") == args.app]
    _print_json({"count": len(apps), "applications": apps})
    return 0


async def _monitor_async(app_id: str, cycles: int, interval: float) -> dict[str, Any]:
    from fiction.core.events import Event  # noqa: F401  (contract check)
    from fiction.core.runtime import Runtime
    from fiction.models.sessions import SessionState
    from fiction.monitoring.session_monitor import SessionMonitor
    from fiction.monitoring.state_detector import DetectionSignals

    runtime = Runtime()
    await runtime.start()
    seen: list[dict[str, Any]] = []

    async def record(event: Any) -> None:
        seen.append({"name": event.name, "payload": dict(event.payload)})

    runtime.bus.subscribe("session.state_changed", record)
    script = [DetectionSignals(http_status=200)]
    if cycles > 1:
        script.append(DetectionSignals(http_status=401))
    if cycles > 2:
        script.append(DetectionSignals(network_error=True))

    index = 0

    async def probe() -> DetectionSignals:
        nonlocal index
        signal = script[min(index, len(script) - 1)]
        index += 1
        return signal

    monitor = SessionMonitor(
        runtime.bus,
        session_id="cli-session",
        application=app_id,
        probe=probe,
        poll_interval=interval,
    )
    await monitor.start()
    try:
        for _ in range(cycles):
            await monitor.check_once()
    finally:
        await monitor.stop()
        await asyncio.sleep(0)
        await runtime.stop()
    return {
        "application": app_id,
        "final_state": SessionState(monitor.state).value,
        "events": seen,
    }


def cmd_monitor(args: argparse.Namespace) -> int:
    result = asyncio.run(_monitor_async(args.app, args.cycles, args.interval))
    _print_json(result)
    return 0


async def _workflow_async(app_id: str, demo: bool) -> int:
    from fiction.core.runtime import Runtime
    from fiction.workflows.definitions import Step, session_recovery_workflow
    from fiction.workflows.engine import WorkflowEngine

    runtime = Runtime()
    await runtime.start()
    handlers: dict[str, Any] | None = None
    if demo:

        async def handler(step: Step, context: dict[str, Any]) -> bool:
            print(f"  step {step.name}: {step.action}")
            return True

        handlers = {
            action: handler
            for action in {
                "check_session",
                "continue_monitoring",
                "retry_check",
                "open_application",
                "detect_auth_challenge",
                "wait_for_authentication",
                "verify_session",
                "recover",
            }
        }

    engine = WorkflowEngine(runtime.bus, handlers=handlers)
    definition = session_recovery_workflow(app_id)
    try:
        result = await engine.run(definition, context={"application": app_id})
        payload = {
            "workflow": definition.id,
            "ok": result.ok,
            "final_state": result.final_state,
            "steps_run": result.steps_run,
            "error": result.error,
        }
    finally:
        await runtime.stop()
    _print_json(payload)
    return 0 if payload["ok"] else 1


def cmd_workflow(args: argparse.Namespace) -> int:
    return asyncio.run(_workflow_async(args.app, args.demo))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fiction", description=__doc__)
    parser.add_argument("--verbose", action="store_true", help="enable debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("version", help="print version information").set_defaults(func=cmd_version)

    config = sub.add_parser("config", help="print effective configuration")
    config.add_argument("--path", default=None, help="configuration file to load")
    config.set_defaults(func=cmd_config)

    sub.add_parser("doctor", help="inspect the local platform").set_defaults(func=cmd_doctor)

    apps = sub.add_parser("apps", help="discover installed applications")
    apps.add_argument("--limit", type=int, default=20)
    apps.add_argument("--app", default=None, help="filter to a specific application")
    apps.set_defaults(func=cmd_apps)

    monitor = sub.add_parser("monitor", help="run a short session monitoring demo")
    monitor.add_argument("--app", default="demo")
    monitor.add_argument("--cycles", type=int, default=3)
    monitor.add_argument("--interval", type=float, default=0.1)
    monitor.set_defaults(func=cmd_monitor)

    workflow = sub.add_parser("workflow", help="run a workflow definition")
    workflow.add_argument("--app", default="demo")
    workflow.add_argument(
        "--demo",
        action="store_true",
        help="use built-in demo handlers for every action",
    )
    workflow.set_defaults(func=cmd_workflow)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        return int(args.func(args))
    except KeyboardInterrupt:  # pragma: no cover
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        if args.verbose:
            LOG.exception("command failed")
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1


__all__ = ["main", "build_parser"]
