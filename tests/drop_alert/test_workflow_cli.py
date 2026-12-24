from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from drop_alert.cli import main
from drop_alert.models import Order
from drop_alert.store import Store
from drop_alert.workflow.workflow import Workflow


def _config(tmp_path: Path) -> Path:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "data_dir": str(tmp_path / "data"),
                "log_dir": str(tmp_path / "logs"),
                "applications": [
                    {
                        "app_id": "demo",
                        "name": "Demo",
                        "package": "com.demo.wallet",
                        "automation": "demo",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def test_workflow_cli_build_add_edit_view_role_only(tmp_path: Path, capsys) -> None:
    config = _config(tmp_path)
    root = ["--config", str(config), "workflow"]
    assert main(root + ["build", "--app", "demo"]) == 0
    assert main(root + ["add", "--app", "demo", "--role", "login_button", "--action", "click"]) == 0
    assert main(root + ["add", "--app", "demo", "--role", "otp_field", "--action", "otp"]) == 0
    assert main(root + ["edit", "--app", "demo", "--reorder", "0", "1"]) == 0
    assert main(root + ["view", "--app", "demo"]) == 0
    path = tmp_path / "data" / "workflows" / "demo.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["package"] == "com.demo.wallet"
    assert [step["type"] for step in payload["steps"]] == [
        "await_otp_via_telegram",
        "click",
    ]
    assert all(
        "resource_id" not in step and "selector" not in step and "bounds" not in step
        for step in payload["steps"]
    )
    output = capsys.readouterr().out
    assert "otp_field" in output
    assert "<html" not in output.lower()


def test_automation_correct_cli_persists_cross_app_cue(tmp_path: Path) -> None:
    config = _config(tmp_path)
    assert (
        main(
            [
                "--config",
                str(config),
                "automation",
                "correct",
                "--role",
                "confirm_button",
                "--token",
                "Continue",
            ]
        )
        == 0
    )
    stored = json.loads(
        (tmp_path / "data" / "profiles" / "role_corrections.json").read_text(encoding="utf-8")
    )
    assert stored["entries"]["continue"] == "confirm_button"


def _cli(argv: list[str]) -> int:
    try:
        return main(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2


@pytest.fixture
def workflow_run_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config = _config(tmp_path)
    store = Store(str(tmp_path / "data" / "drop_alert.sqlite3"))
    (tmp_path / "data" / "workflows").mkdir(parents=True, exist_ok=True)
    Workflow("demo", "com.demo.wallet", [{"type": "back"}]).save(
        str(tmp_path / "data" / "workflows" / "demo.json")
    )
    monkeypatch.setattr(
        "drop_alert.cli._open_store", lambda settings, need_secret=False: (store, None)
    )

    runs: list[dict] = []

    def fake_run(self, automation, resolver, otp_handler=None, order=None):
        runs.append({"workflow": self, "order": order})

    started: list = []

    class FakeContainers:
        def __init__(self, **kwargs):
            pass

        def start(self, app):
            started.append(app)

        def wait_booted(self, app, timeout):
            return True

        def adb_serial(self, app):
            return "emulator-5554"

        def stop(self, app):
            pass

    class FakeAutomation:
        def __init__(self, adb):
            self.adb = adb

        def _open_app(self):
            pass

    class FakeRegistry:
        def __init__(self, *args, **kwargs):
            pass

        def profile(self, name):
            return SimpleNamespace(apk_dir="")

        def create(self, app, adb):
            return FakeAutomation(adb)

    class FakeInstaller:
        def __init__(self, *args, **kwargs):
            pass

        def ensure_installed(self):
            return SimpleNamespace(source="stub", version_name="1")

        def prepare_device(self):
            pass

    class FakeADB:
        def __init__(self, *args, **kwargs):
            pass

    for module, attrs in {
        "drop_alert.cli": {
            "RedroidManager": FakeContainers,
            "AutomationRegistry": FakeRegistry,
            "ADB": FakeADB,
            "AppInstaller": FakeInstaller,
        },
        "drop_alert.redroid.manager": {"RedroidManager": FakeContainers},
        "drop_alert.automation.base": {
            "AutomationRegistry": FakeRegistry,
            "ADB": FakeADB,
        },
        "drop_alert.automation.install": {"AppInstaller": FakeInstaller},
    }.items():
        target = importlib.import_module(module)
        for name, value in attrs.items():
            monkeypatch.setattr(target, name, value, raising=False)
    monkeypatch.setattr(Workflow, "run", fake_run)
    return SimpleNamespace(
        config=config, store=store, runs=runs, started=started, argv=["--config", str(config), "workflow", "run", "--app", "demo"]
    )


def _seed(env, order: Order) -> None:
    assert env.store.enqueue_order(order) == "new"


def test_workflow_run_requires_order_id(workflow_run_env, capsys) -> None:
    env = workflow_run_env
    assert _cli(env.argv) == 2
    assert capsys.readouterr().err.strip()
    assert env.runs == []
    assert env.started == []


def test_workflow_run_rejects_unknown_order(workflow_run_env, capsys) -> None:
    env = workflow_run_env
    assert _cli(env.argv + ["--order", "missing"]) == 2
    assert capsys.readouterr().err.strip()
    assert env.runs == []
    assert env.started == []


def test_workflow_run_rejects_unconfirmed_order(workflow_run_env, capsys) -> None:
    env = workflow_run_env
    _seed(
        env,
        Order(
            order_id="o-unconfirmed",
            application_id="demo",
            buyer_user_id="42",
            token_amount=7,
            confirmed=False,
        ),
    )
    assert _cli(env.argv + ["--order", "o-unconfirmed"]) == 2
    assert capsys.readouterr().err.strip()
    assert env.runs == []
    assert env.started == []


def test_workflow_run_rejects_order_for_other_application(workflow_run_env, capsys) -> None:
    env = workflow_run_env
    _seed(
        env,
        Order(
            order_id="o-other-app",
            application_id="other",
            buyer_user_id="42",
            token_amount=7,
            confirmed=True,
        ),
    )
    assert _cli(env.argv + ["--order", "o-other-app"]) == 2
    assert capsys.readouterr().err.strip()
    assert env.runs == []
    assert env.started == []


def test_workflow_run_binds_confirmed_order(workflow_run_env) -> None:
    env = workflow_run_env
    _seed(
        env,
        Order(
            order_id="o-ok",
            application_id="demo",
            buyer_user_id="42",
            token_amount=7,
            confirmed=True,
        ),
    )
    assert _cli(env.argv + ["--order", "o-ok"]) == 0
    assert len(env.runs) == 1
    order = env.runs[0]["order"]
    assert isinstance(order, Order)
    assert order.order_id == "o-ok"
    assert order.application_id == "demo"
    assert order.buyer_user_id == "42"
    assert order.token_amount == 7
    assert order.confirmed is True
